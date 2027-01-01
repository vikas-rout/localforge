"""Model names, one engine for two roles, and Hugging Face downloads (against a local stand-in)."""

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from localforge import cli, hub
from localforge.config import Config, model_name
from localforge.engines import EngineSupervisor, build_plan, slow_start_warning
from localforge.hardware import HardwareProfile

CARD = HardwareProfile("nvidia", "Test", True, 0, 16311, 2000, 14311, 12.0, ram_mib=28565)
MAC = HardwareProfile("apple", "Apple", True, 0, 6144, 0, 6144, unified_memory=True, ram_mib=8192)


@pytest.mark.parametrize(
    ("file", "name"),
    [
        ("C:/AI/models/Qwen4-35B-A3B-NVFP4.basalt", "Qwen4 35B A3B"),
        ("C:\\m\\Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt", "Muse Glimmer 1.5 30B"),
        ("x/Devstral-Small-2-24B-Instruct-2512-UD-Q3_K_XL.gguf", "Devstral Small 2 24B"),
        ("Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", "Qwen4 35B A3B"),
        ("Q4_K_M.gguf", "Q4_K_M"),
        (None, None),
    ],
)
def test_names_come_from_the_file(file, name):
    assert model_name(file) == name


def test_disk_reads_are_reported():
    log = "[server] warning: 5710 experts on SSD (9.4 GiB) - free 9.4 GiB RAM"
    assert "9.4 GB" in slow_start_warning("Qwen4", log)
    assert slow_start_warning("Qwen4", "loaded") is None


# -- one model for both roles ----------------------------------------------------------------------


def both(tmp_path, **builder):
    file = tmp_path / "Same-Model-9B-Q4_K_M.gguf"
    file.write_bytes(b"x")
    binary = tmp_path / "llama-server.exe"
    binary.write_bytes(b"x")
    shared = {"engine": "llama-server", "path": str(file)}
    models = {"planner": {**shared, "max_context": 8192, "temperature": 0.3}, "builder": {**shared, **builder}}
    return Config.model_validate({"models": models, "llama_server": {"binary": str(binary)}})


def test_shared_model_gets_the_larger_context_and_thinking_limits(tmp_path):
    cfg = both(tmp_path, max_context=32768)
    assert cfg.roles_sharing("planner") == ["planner", "builder"]
    argv = build_plan(cfg, "planner", CARD).argv
    assert argv[argv.index("-c") + 1] == "32768"
    cfg = both(tmp_path, reasoning_effort="high", thinking_budget=4096)
    assert cfg.roles_sharing("planner") == ["planner"]
    argv = build_plan(cfg, "builder", CARD).argv
    assert argv[argv.index("--reasoning-effort") + 1] == "high" and argv[argv.index("--reasoning-budget") + 1] == "4096"


async def test_no_reload_between_roles_that_share_a_model(tmp_path, monkeypatch):
    class Handle:
        def poll(self):
            return None

        def stop(self):
            pass

        def log_tail(self):
            return ""

    async def healthy(*_):
        return None

    monkeypatch.setattr(EngineSupervisor, "_wait_healthy", healthy)
    engines = EngineSupervisor(both(tmp_path), launcher=lambda plan: Handle(), prober=lambda: CARD)
    for role in ("planner", "builder", "planner"):
        async with engines.lease(role) as plan:
            assert plan.role == "planner"  # the name the engine was started with
    assert engines.swaps == 1
    assert engines.status()["active_model"] == "Same Model 9B"


# -- OpenCode names ---------------------------------------------------------------------------------


def write_config(home, builder="C:/m/Muse-Glimmer-1.5-30B-NVFP4.basalt"):
    path = home / "localforge.yaml"
    path.write_text(
        f"models:\n  planner:\n    path: C:/m/Ornith-1.5-9B-Q4_K_M.gguf\n    max_context: 131072\n"
        f"  builder:\n    path: {builder}\n    max_context: 65536\n    temperature: 1.0\n",
        encoding="utf-8",
    )
    return ["--config", str(path)]


def test_opencode_shows_real_names_and_refresh_keeps_user_rules(isolated_home, capsys):
    target = isolated_home / ".config" / "opencode" / "opencode.jsonc"
    config = write_config(isolated_home)
    assert cli.main(["init-opencode", "--refresh", *config]) == 0
    assert not target.exists(), "a refresh never connects OpenCode by itself"

    assert cli.main(["init-opencode", *config]) == 0
    made = cli.parse_jsonc(target.read_text(encoding="utf-8"))
    models = made["providers"]["localforge"]["models"]
    assert models["planner"]["name"] == "Ornith 1.5 9B (planner)"
    assert models["planner"]["limit"]["context"] == 131072, "swapped limits must not be mixed up"
    assert models["builder"]["name"] == "Muse Glimmer 1.5 30B (builder)"
    assert models["builder"]["limit"]["context"] == 65536
    assert made["agents"]["build"]["request"]["body"]["temperature"] == 1.0

    made["agents"]["plan"]["permissions"].append({"action": "browse_*", "resource": "*", "effect": "deny"})
    made["providers"]["other"] = {"name": "Other"}
    target.write_text(json.dumps(made), encoding="utf-8")
    config = write_config(isolated_home, "C:/m/Qwen4-35B-A3B-NVFP4.basalt")
    assert cli.main(["init-opencode", "--refresh", *config]) == 0
    fresh = json.loads(target.read_text(encoding="utf-8"))
    assert fresh["providers"]["localforge"]["models"]["builder"]["name"] == "Qwen4 35B A3B (builder)"
    assert fresh["agents"]["plan"]["permissions"][-1]["action"] == "browse_*"
    assert fresh["providers"]["other"] == {"name": "Other"}

    backups = len(list(target.parent.glob("*.bak")))
    assert cli.main(["init-opencode", "--refresh", *config]) == 0
    assert "up to date" in capsys.readouterr().out
    assert len(list(target.parent.glob("*.bak"))) == backups, "no change, no new backup"


# -- Hugging Face -----------------------------------------------------------------------------------


@pytest.fixture
def fake_hub(monkeypatch):
    parts = {"S-00001-of-00002.gguf": b"b" * 10, "S-00002-of-00002.gguf": b"c" * 20}
    content = {"Tiny-1B-Q4_K_M.gguf": b"a" * 3_000_000, **parts}
    state = {"cut": 0, "ranges": [], "content": content, "bad_sum": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path.startswith("/api/models/a/b"):
                files = []
                for name, data in content.items():
                    checksum = "0" * 64 if state["bad_sum"] else hashlib.sha256(data).hexdigest()
                    files.append({"rfilename": name, "size": len(data), "lfs": {"sha256": checksum}})
                files.append({"rfilename": "mmproj-F16.gguf", "size": 5})
                return self.answer(json.dumps({"id": "a/b", "sha": "abc", "siblings": files}).encode())
            if self.path.startswith("/api/models/gated"):
                return self.answer(b"{}", 401)
            data = content[self.path.rsplit("/", 1)[-1]]
            start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
            state["ranges"].append(start)
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            if state["cut"]:
                state["cut"] -= 1
                self.wfile.write(data[start : start + 1_200_000])
                self.close_connection = True
                return None
            return self.wfile.write(data[start:])

        def answer(self, body, status=200):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    monkeypatch.setattr(hub, "HUB", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(hub.time, "sleep", lambda _: None)
    yield state
    server.shutdown()


def test_download_survives_a_cut_and_resumes(fake_hub, tmp_path):
    fake_hub["cut"] = 2
    steps = []
    path = hub.download("a/b", "Tiny-1B-Q4_K_M.gguf", tmp_path / "new", steps.append)
    assert path.read_bytes() == fake_hub["content"]["Tiny-1B-Q4_K_M.gguf"]
    assert fake_hub["ranges"] == [0, 1024**2, 2 * 1024**2], "goes on at the last whole block"
    assert steps[-1] == {"state": "done", "done": 3_000_000, "total": 3_000_000}
    assert [s["done"] for s in steps] == sorted(s["done"] for s in steps)
    assert not list(path.parent.glob("*.part"))

    # A download that was stopped goes on where it was.
    path.rename(path.with_name(path.name + ".part"))
    part = path.with_name(path.name + ".part")
    part.write_bytes(part.read_bytes()[:1000])
    hub.download("a/b", "Tiny-1B-Q4_K_M.gguf", tmp_path / "new", steps.append)
    assert fake_hub["ranges"][-1] == 1000 and path.stat().st_size == 3_000_000


def test_split_models_damage_and_errors(fake_hub, tmp_path, monkeypatch):
    path = hub.download("a/b", "S-00001-of-00002.gguf", tmp_path, lambda _: None)
    assert path.name == "S-00001-of-00002.gguf" and (tmp_path / "S-00002-of-00002.gguf").stat().st_size == 20
    assert [m["size"] for m in hub.local_models(tmp_path)] == [30], "the parts count as one model"
    (tmp_path / "S-00002-of-00002.gguf").unlink()
    assert hub.local_models(tmp_path) == [], "an incomplete model cannot be chosen"

    fake_hub["bad_sum"] = True
    with pytest.raises(hub.HubError, match="damaged"):
        hub.download("a/b", "Tiny-1B-Q4_K_M.gguf", tmp_path, lambda _: None)
    assert not list(tmp_path.glob("Tiny*"))
    with pytest.raises(hub.HubError, match="not a model file"):
        hub.download("a/b", "../evil.exe", tmp_path, lambda _: None)
    with pytest.raises(hub.HubError, match="private"):
        hub.files("gated/x", CARD)
    with pytest.raises(hub.HubError, match="owner/name"):
        hub.files("nonsense", CARD)
    monkeypatch.setattr(hub, "_free_disk", lambda _: 1000)
    with pytest.raises(hub.HubError, match="Not enough space"):
        hub.download("a/b", "Tiny-1B-Q4_K_M.gguf", tmp_path, lambda _: None)


def test_a_file_that_is_already_there_is_verified(fake_hub, tmp_path):
    name = "Tiny-1B-Q4_K_M.gguf"
    path = hub.download("a/b", name, tmp_path, lambda _: None)
    requests = len(fake_hub["ranges"])
    assert hub.download("a/b", name, tmp_path, lambda _: None) == path
    assert len(fake_hub["ranges"]) == requests, "a good file is not fetched again"

    other = b"z" * path.stat().st_size
    path.write_bytes(other)
    with pytest.raises(hub.HubError, match="different or damaged"):
        hub.download("a/b", name, tmp_path, lambda _: None)
    assert path.read_bytes() == other, "the user's file is never touched"
    path.unlink()
    entry = {"rfilename": name, "size": 3_000_000}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(hub, "_get", lambda *_, **__: {"siblings": [entry]})
        with pytest.raises(hub.HubError, match="no checksum"):
            hub.download("a/b", name, tmp_path, lambda _: None)


def test_file_list_and_fit(fake_hub):
    listed = hub.files("https://huggingface.co/a/b/tree/main", CARD)
    assert [f["file"] for f in listed] == ["S-00001-of-00002.gguf", "Tiny-1B-Q4_K_M.gguf"]
    assert hub.judge(13.5, "m.basalt", CARD) == "good"
    assert hub.judge(13.5, "m.basalt", MAC) == "unsupported"
    assert hub.judge(13.5, "m-STQDrafter.basalt", CARD) == "unsupported"
    assert hub.judge(20, "m.gguf", CARD) == "slow" and hub.judge(60, "m.gguf", CARD) == "too-big"
    assert hub.judge(3.9, "m.gguf", MAC) == "good" and hub.judge(7.5, "m.gguf", MAC) == "too-big"


def test_recommendations_fit_the_computer(tmp_path):
    cfg = Config(models_dir=str(tmp_path))
    first = lambda hw: hub.overview(cfg, hw)["recommended"][0]["name"]  # noqa: E731
    assert first(CARD) == "Muse Glimmer 1.5 30B"
    assert first(MAC) == "Qwen3.5 4B"
    mini = HardwareProfile("apple", "Apple", True, 0, 12288, 0, 12288, unified_memory=True, ram_mib=16384)
    assert first(mini) == "Ornith 1.5 9B"
