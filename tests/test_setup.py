"""Setup without the app: engines, model choice, settings, and a running OpenCode."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from types import SimpleNamespace

import pytest
import yaml

from localforge import hub, installer, manage
from localforge.cli import main, parse_jsonc
from localforge.config import Config, load_config
from localforge.hardware import HardwareProfile
from localforge.paths import engines_dir, find_binary, opencode_config_path, user_config_path

BLACKWELL = HardwareProfile("nvidia", "Test GPU", True, 0, 16311, 0, 16311, 12.0, ram_mib=32000)
OLD = HardwareProfile("nvidia", "Old GPU", True, 0, 8192, 0, 8192, 6.1, ram_mib=16000)
AMD = HardwareProfile("amd", "Test GPU", True, 0, 16384, 0, 16384, ram_mib=32000)


@pytest.mark.parametrize(
    ("target", "hw", "driver", "expected"),
    [
        ("windows-x64", BLACKWELL, 621, "win-cuda-13.5"),
        ("windows-x64", BLACKWELL, 560, "win-cuda-12.4"),
        ("windows-x64", OLD, 621, "win-cuda-12.4"),
        ("windows-x64", OLD, 470, "win-vulkan"),
        ("windows-x64", AMD, 0, "win-vulkan"),
        ("windows-x64", HardwareProfile(ram_mib=16000), 0, "win-vulkan"),
        ("macos-arm64", HardwareProfile("apple", "Apple", True, unified_memory=True), 0, "macos-arm64"),
        ("linux-x64", BLACKWELL, 590, "ubuntu-cuda-13.5"),
        ("linux-arm64", AMD, 0, "ubuntu-vulkan-arm64"),
    ],
)
def test_every_computer_gets_its_own_engine(target, hw, driver, expected):
    assert expected in installer.choose_llama(target, hw, driver)[0].name


def test_basalt_is_only_offered_where_it_runs(isolated_home, monkeypatch):
    monkeypatch.setattr("localforge.paths.shutil.which", lambda _: None)
    ids = lambda hw, driver: [  # noqa: E731
        row["id"] for row in installer.engine_status(Config(), hw, target="windows-x64", driver=driver)
    ]
    assert ids(BLACKWELL, 621) == ["llama-server", "basalt"]
    assert ids(BLACKWELL, 560) == ["llama-server"] and ids(AMD, 0) == ["llama-server"]
    row = installer.engine_status(Config(), BLACKWELL, target="windows-x64", driver=560)[0]
    assert "driver" in row["note"]


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as sink:
        for name, data in files.items():
            sink.writestr(name, data)


def test_install_places_the_engine_and_cleans_up(isolated_home, monkeypatch, tmp_path):
    def fetch(url, path, size, sha256, report, retries=8):
        report(size, "downloading")
        name = installer.os.name == "nt" and "llama-server.exe" or "llama-server"
        _zip(path, {"cublas64_13.dll": b"lib"} if "cudart" in url else {f"build/{name}": b"program"})

    monkeypatch.setattr(hub, "fetch", fetch)
    monkeypatch.setattr(installer.shutil, "disk_usage", lambda _: SimpleNamespace(free=10**12))
    (engines_dir() / "llama-server-b1").mkdir(parents=True)
    steps = []
    [path] = installer.install(["llama-server"], BLACKWELL, steps.append, target="windows-x64", driver=621)
    assert path.read_bytes() == b"program" and (path.parent / "cublas64_13.dll").is_file()
    assert find_binary("llama-server") == str(path), "found without PATH"
    assert [folder.name for folder in engines_dir().iterdir()] == ["llama-server-b13865"]
    assert steps[-1]["state"] == "done" and steps[-1]["done"] == steps[-1]["total"] == 231362432 + 426314199

    (path.parents[1] / "ready.txt").unlink()
    assert str(path) != find_binary("llama-server"), "a half-finished install does not count"
    monkeypatch.setattr(installer.shutil, "disk_usage", lambda _: SimpleNamespace(free=10))
    with pytest.raises(installer.SetupError, match="Not enough space"):
        installer.install(["llama-server"], BLACKWELL, steps.append, target="windows-x64", driver=621)
    with pytest.raises(installer.SetupError, match="no ready-made basalt"):
        installer.install(["basalt"], AMD, steps.append, target="macos-arm64", driver=0)


def test_archives_cannot_write_outside(tmp_path):
    _zip(tmp_path / "bad.zip", {"../evil.txt": b"x"})
    with pytest.raises(installer.SetupError):
        installer.unpack(tmp_path / "bad.zip", tmp_path / "out")
    with tarfile.open(tmp_path / "bad.tar.gz", "w:gz") as sink:
        entry = tarfile.TarInfo("../evil.txt")
        entry.size = 1
        sink.addfile(entry, io.BytesIO(b"x"))
    with pytest.raises(tarfile.TarError):
        installer.unpack(tmp_path / "bad.tar.gz", tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_config_command(isolated_home, capsys):
    assert main(["config", "set", "models.builder.name", "My coder"]) == 0
    assert main(["config", "set", "server.port", "9001"]) == 0
    cfg = load_config()
    assert cfg.models.builder.name == "My coder" and cfg.server.port == 9001
    capsys.readouterr()
    assert main(["config", "get", "server.port"]) == 0 and capsys.readouterr().out == "9001\n"
    assert main(["config", "set", "server.port", "banana"]) == 1, "a wrong value is not saved"
    assert main(["config", "set", "nonsense", "1"]) == 1
    assert load_config().server.port == 9001
    assert main(["config", "unset", "server.port"]) == 0 and load_config().server.port == 8080
    assert main(["config", "get", "server.nothing"]) == 1


def test_use_and_names_in_opencode(isolated_home, tmp_path, capsys):
    model = tmp_path / "Ornith-1.5-9B-Q4_K_M.gguf"
    model.write_bytes(b"x")
    assert main(["use", str(model)]) == 0
    saved = yaml.safe_load(user_config_path().read_text(encoding="utf-8"))
    assert {role["path"] for role in saved["models"].values()} == {model.as_posix()}
    assert main(["use", "no-such-model"]) == 1
    assert main(["init-opencode"]) == 0

    names = lambda: [  # noqa: E731
        model["name"]
        for model in parse_jsonc(opencode_config_path().read_text(encoding="utf-8"))["providers"]["localforge"][
            "models"
        ].values()
    ]
    assert names() == ["Ornith 1.5 9B (planner)", "Ornith 1.5 9B (builder)"]
    assert main(["config", "set", "models.builder.name", "My coder"]) == 0
    assert names() == ["Ornith 1.5 9B (planner)", "My coder"], "a rename reaches OpenCode at once"
    assert main(["config", "set", "models.planner.name", "My coder"]) == 0
    assert names() == ["My coder (planner)", "My coder (builder)"], "two equal names stay apart"


def test_refresh_moves_the_tools_to_the_current_program(isolated_home):
    assert main(["init-opencode", "--exe-path", "old/localforge.exe"]) == 0
    assert main(["init-opencode", "--refresh"]) == 0
    command = parse_jsonc(opencode_config_path().read_text(encoding="utf-8"))["mcp"]["servers"]["localforge"]["command"]
    assert "old" not in command[0]


def test_setup_without_questions(isolated_home, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(manage, "probe", lambda **_: AMD)
    monkeypatch.setattr(installer, "nvidia_driver", lambda: 0)
    monkeypatch.setattr("localforge.paths.shutil.which", lambda name: f"/bin/{name}")
    folder = isolated_home / "models"
    folder.mkdir()

    def download(repo, file, target, progress):
        progress({"state": "done", "done": 1, "total": 1})
        (target / file).write_bytes(b"x")
        return target / file

    monkeypatch.setattr(hub, "download", download)
    assert main(["setup", "--model", "none", "--no-opencode"]) == 0 and not user_config_path().exists()
    assert main(["setup"]) == 0, "nobody is there to answer, so nothing big is downloaded"
    assert not list(folder.iterdir())
    assert main(["setup", "--yes"]) == 0
    cfg = load_config()
    assert cfg.models.builder.path and cfg.models.builder.path == cfg.models.planner.path
    capsys.readouterr()
    assert main(["setup", "--check", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == "llama-server"


def test_opencode_reload(monkeypatch, tmp_path):
    monkeypatch.undo()
    calls = []
    answers = {"--version": "opencode v2.7.0", "service": "http://127.0.0.1:1", "reload": "ok"}
    monkeypatch.setattr(manage, "_opencode_programs", lambda: [tmp_path / "opencode"])
    monkeypatch.setattr(manage, "_run_opencode", lambda _, *words: calls.append(words[0]) or answers[words[0]])
    assert "has loaded" in manage.reload_opencode()
    answers["service"] = "stopped"
    calls.clear()
    assert "not open" in manage.reload_opencode() and "reload" not in calls
    answers["--version"] = "1.14.2"
    calls.clear()
    assert "close it" in manage.reload_opencode() and calls == ["--version"], "an old one is never started"
