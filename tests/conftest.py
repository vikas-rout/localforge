"""Fake engines, a fake ComfyUI and simulated hardware. Nothing here needs a GPU or the network."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from localforge.cli import FakeBackend, FakeLauncher, fake_setup
from localforge.config import Config
from localforge.hardware import HardwareProfile, probe

MIB = 1024 * 1024


@pytest.fixture(autouse=True)
def _no_real_opencode(monkeypatch):
    monkeypatch.setattr("localforge.manage.reload_opencode", lambda: "OpenCode was not touched.")


def nvidia(total: int, used: int, cap: float) -> dict[str, str]:
    return {"nvidia-smi": f"Test GPU, {total}, {used}, {total - used}, {cap}\n"}


def amd(total: int, used: int) -> dict[str, str]:
    card = {
        "VRAM Total Memory (B)": str(total * MIB),
        "VRAM Total Used Memory (B)": str(used * MIB),
        "Card Series": "Test AMD GPU",
    }
    return {"rocm-smi": "WARNING: low power state\n" + json.dumps({"card0": card})}


VULKAN_INTEL = """
Devices:
========
GPU0:
\tvendorID           = 0x10005
\tdeviceType         = PHYSICAL_DEVICE_TYPE_CPU
\tdeviceName         = llvmpipe
GPU1:
\tvendorID           = 0x8086
\tdeviceType         = PHYSICAL_DEVICE_TYPE_DISCRETE_GPU
\tdeviceName         = Test Intel GPU
"""


def profile(tools: dict[str, str], system: str = "Linux", machine: str = "x86_64", **extra: int) -> HardwareProfile:
    """Run the real probe against canned tool output. Tools that are not listed count as missing."""
    return probe(lambda argv: tools.get(argv[0]), system=system, machine=machine, ram_mib=32768, **extra)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No test may read or write the real home folder or the real settings."""
    home = tmp_path_factory.mktemp("home")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    for name in ("XDG_CONFIG_HOME", "LOCALFORGE_CONFIG", "LOCALFORGE_ROOT", "LOCALFORGE_FETCH_GRAMMARS",
                 "LOCALFORGE_HOST", "LOCALFORGE_PORT", "LOCALFORGE_LLAMA_SERVER", "LOCALFORGE_BASALT",
                 "LOCALFORGE_COMFYUI_URL"):  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(home)  # ./localforge.yaml of the checkout counts as real settings
    return home


@pytest.fixture
def blackwell() -> HardwareProfile:
    return profile(nvidia(16384, 1024, 12.0))


@pytest.fixture
def older_nvidia() -> HardwareProfile:
    return profile(nvidia(16384, 1024, 8.9))


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return fake_setup(tmp_path / "models")


@pytest.fixture
def launcher() -> FakeLauncher:
    return FakeLauncher()


@pytest.fixture
def fake_comfy(launcher: FakeLauncher, cfg: Config):
    backend = FakeBackend(events=launcher.events, name="comfy")
    cfg.studio.comfyui_url = backend.url
    yield backend
    backend.close()


@pytest.fixture
def project(tmp_path: Path) -> Callable[..., Path]:
    """Creates a project folder from ``path=text`` pairs."""
    root = tmp_path / "project"
    root.mkdir()

    def create(files: dict[str, str]) -> Path:
        for name, text in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
        return root

    return create
