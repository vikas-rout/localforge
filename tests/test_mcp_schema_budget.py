"""Anti-bloat guarantee, the MCP protocol itself, and the OpenCode config."""

import json
import os
import sys

import pytest

from localforge import cli, paths
from localforge.config import Config
from localforge.mcp_server import create_mcp, tool_schemas

TOOLS = ["ast_map", "hashline_edit", "verify_build", "generate_asset"]


async def test_exactly_four_tools_within_the_budget(tmp_path):
    tools = await tool_schemas(create_mcp(Config(), tmp_path))
    assert [t["name"] for t in tools] == TOOLS
    size = len(json.dumps(tools))
    assert size < 2200, f"the schema grew to {size} characters"


async def test_signatures(tmp_path):
    schemas = {t["name"]: t["inputSchema"] for t in await tool_schemas(create_mcp(Config(), tmp_path))}
    defaults = {
        name: {key: value.get("default", "required") for key, value in schema["properties"].items()}
        for name, schema in schemas.items()
    }
    assert defaults == {
        "ast_map": {"path": ".", "max_lines": 120},
        "hashline_edit": {"path": "required", "mode": "required", "start_line": 1, "end_line": 120, "edits": None},
        "verify_build": {"command": None, "timeout_sec": 60},
        "generate_asset": {
            "prompt": "required", "kind": "image", "filename": "asset.png", "width": 1024, "height": 1024,
        },
    }


async def test_stdio_session(project):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    root = project({"a.py": "def hello(): pass\n"})
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "localforge.cli", "mcp"], env=paths.child_env(LOCALFORGE_ROOT=str(root))
    )

    async def call(session, name, **arguments):
        return (await session.call_tool(name, arguments)).content[0].text

    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        assert [t.name for t in (await session.list_tools()).tools] == TOOLS
        assert "1: def hello()" in await call(session, "ast_map")
        window = await call(session, "hashline_edit", path="a.py", mode="read")
        anchor = window.splitlines()[1].split("|")[0]
        edit = {"at": anchor, "text": "def bye(): pass"}
        assert "edited a.py" in await call(session, "hashline_edit", path="a.py", mode="edit", edits=[edit])
        assert "hash mismatch" in await call(session, "hashline_edit", path="a.py", mode="edit", edits=[edit])
        assert "outside the project" in await call(session, "ast_map", path="..")
        assert "status: PASS" in await call(session, "verify_build", command="echo ok")
        assert (await call(session, "generate_asset", prompt=" ")).startswith("error:")
    assert (root / "a.py").read_text() == "def bye(): pass\n"


def opencode_file(home):
    return home / ".config" / "opencode" / "opencode.jsonc"


def test_init_opencode_dry_run_writes_nothing(isolated_home, capsys):
    assert cli.main(["init-opencode", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert str(opencode_file(isolated_home)) in out and '"localforge"' in out
    assert not (isolated_home / ".config").exists()


def test_opencode_config_content(isolated_home):
    assert cli.main(["init-opencode"]) == 0
    config = cli.parse_jsonc(opencode_file(isolated_home).read_text(encoding="utf-8"))
    provider = config["providers"]["localforge"]
    assert config["$schema"] == "https://opencode.ai/config.json"
    assert provider["package"] == "@opencode/ai/providers/openai-compatible"
    assert provider["compatibility"]["reasoningField"] == "reasoning_content"
    assert provider["models"]["planner"]["limit"] == {"context": 65536, "output": 16384}
    assert provider["models"]["builder"]["limit"] == {"context": 131072, "output": 16384}
    assert config["tool_output"] == {"max_lines": 400, "max_bytes": 20480}
    server = config["mcp"]["servers"]["localforge"]
    assert (server["type"], server["codemode"]) == ("local", False)
    assert server["command"] == [sys.executable, "-m", "localforge.cli", "mcp"]
    for name, temperature in (("plan", 0.3), ("build", 0.6)):
        agent = config["agents"][name]
        assert agent["mode"] == "primary" and len(agent["system"].split()) < 120
        assert agent["request"]["body"]["temperature"] == temperature
    rules = [(r["action"], r["resource"], r["effect"]) for r in config["agents"]["plan"]["permissions"]]
    assert rules[:2] == [("edit", "*", "deny"), ("edit", "BLUEPRINT.md", "allow")]
    assert ("localforge_hashline_edit", "*", "deny") in rules


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such file modes")
def test_opencode_config_stays_private(isolated_home):
    target = opencode_file(isolated_home)
    assert cli.main(["init-opencode"]) == 0
    assert target.stat().st_mode & 0o777 == 0o600
    target.chmod(0o640)
    assert cli.main(["init-opencode"]) == 0
    assert target.stat().st_mode & 0o777 == 0o640


def test_existing_config_is_backed_up_and_merged(isolated_home):
    target = opencode_file(isolated_home)
    target.parent.mkdir(parents=True)
    original = '{\n  // mine\n  "theme": "x", "tool_output": {"max_lines": 9},\n  "mcp": {"servers": {"other": {"url": "http://a//b"}}},\n}'
    target.write_text(original, encoding="utf-8")
    assert cli.main(["init-opencode"]) == 0
    merged = json.loads(target.read_text(encoding="utf-8"))
    assert (merged["theme"], merged["tool_output"]) == ("x", {"max_lines": 9})
    assert merged["mcp"]["servers"]["other"] == {"url": "http://a//b"}
    assert "localforge" in merged["mcp"]["servers"] and "localforge" in merged["providers"]
    backups = list(target.parent.glob("*.bak"))
    assert [b.read_text(encoding="utf-8") for b in backups] == [original]


def test_unreadable_config_is_left_alone(isolated_home, capsys):
    target = opencode_file(isolated_home)
    target.parent.mkdir(parents=True)
    target.write_text("{ broken", encoding="utf-8")
    assert cli.main(["init-opencode"]) == 1
    assert target.read_text(encoding="utf-8") == "{ broken"


def test_xdg_and_exe_path(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    exe = tmp_path / "my tools" / "localforge.exe"
    assert cli.main(["init-opencode", "--exe-path", str(exe)]) == 0
    config = cli.parse_jsonc((tmp_path / "xdg" / "opencode" / "opencode.jsonc").read_text(encoding="utf-8"))
    assert config["mcp"]["servers"]["localforge"]["command"] == [str(exe), "mcp"]


def test_frozen_executable_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "localforge.exe"))
    assert paths.templates_dir() == tmp_path / "templates"
    assert paths.presets_dir() == tmp_path / "presets"
    assert paths.self_command("mcp") == [str(tmp_path / "localforge.exe"), "mcp"]


@pytest.mark.parametrize("title,check", cli.SELF_TESTS, ids=[t for t, _ in cli.SELF_TESTS])
def test_embedded_self_tests_are_listed(title, check):
    assert title and callable(check)


def test_no_gpu_product_names_in_the_repository():
    import re

    root = paths.resource_root()
    name = re.compile(r"\b(?:RTX|GTX|GeForce|Radeon|Instinct|Tesla|RX)\s?-?\d{3,4}\b", re.IGNORECASE)
    folders = ("src", "tests", "templates", "presets", "scripts")
    files = [p for f in folders for p in (root / f).rglob("*") if p.is_file() and p.suffix != ".pyc"]
    files += [root / "README.md", root / "localforge.example.yaml", root / "pyproject.toml"]
    assert len(files) > 25
    assert [str(p) for p in files if name.search(p.read_text(encoding="utf-8"))] == []
