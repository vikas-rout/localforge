"""Installs the engines that suit this computer, each with everything it needs to run.

Every file has a pinned version and checksum and comes from the project's own GitHub releases. The
engines go into ``~/.localforge/engines``. Programs the user already has are found and left alone.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from . import hub
from .config import Config
from .hardware import HardwareProfile, run_tool
from .paths import child_env, engines_dir, find_binary, managed_binary

GITHUB = "https://github.com"
# Unpacked files are about this many times bigger than the downloads.
UNPACKED = 2.5
MIN_DRIVER = 580  # NVIDIA driver for CUDA 13
RUNTIME_DLLS = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")

Progress = Callable[[dict[str, Any]], None]


class SetupError(Exception):
    """The message is safe to show to users."""


@dataclass(frozen=True)
class Asset:
    repo: str
    tag: str
    name: str
    size: int
    sha256: str

    @property
    def url(self) -> str:
        return f"{GITHUB}/{self.repo}/releases/download/{self.tag}/{self.name}"


BASALT_TAG = "v0.12.0"
LLAMA_TAG = "b13865"  # the build behind llama.cpp v1.3.0
UV_TAG = "0.14.0"


def _llama(name: str, size: int, sha256: str) -> Asset:
    return Asset("ggml-org/llama.cpp", LLAMA_TAG, name, size, sha256)


_CUDA13_LIBS = _llama(
    "cudart-llama-bin-win-cuda-13.5-x64.zip",
    426314199,
    "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba",
)
_CUDA13_LIBS_LINUX = _llama(
    "cudart-llama-b13865-bin-ubuntu-cuda-13.5-x64.tar.gz",
    444079985,
    "3af93e8af17937b3a15ebef73b111495e950554cd1504dc43487bb7634b5f532",
)
LLAMA_BUILDS: dict[str, tuple[Asset, ...]] = {
    "windows-x64-cuda13": (
        _llama("llama-b13865-bin-win-cuda-13.5-x64.zip", 231362432,
               "e20b229cb1dd8e68ad430b9405bda5dc6135025c86cd5b8f77eed545f4580f3c"),
        _CUDA13_LIBS,
    ),
    "windows-x64-cuda12": (
        _llama("llama-b13865-bin-win-cuda-12.4-x64.zip", 393864472,
               "3aafce6a54b226d1d18394cd64364290f9bfc57cc403dfb3ba39723dd3e45630"),
        _llama("cudart-llama-bin-win-cuda-12.4-x64.zip", 391443627,
               "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6"),
    ),
    "windows-x64-vulkan": (
        _llama("llama-b13865-bin-win-vulkan-x64.zip", 31264196,
               "de6308c8e95f087e4cd9189b1e26eb731738677f6e312f9fbd008eed10121305"),
    ),
    "windows-arm64-vulkan": (
        _llama("llama-b13865-bin-win-vulkan-arm64.zip", 20450491,
               "68309c2e2f554da1bc5f2d2e72498c0f6dbd1bcd5f631ff13a8976e59c9eb5b3"),
    ),
    "macos-arm64": (
        _llama("llama-b13865-bin-macos-arm64.tar.gz", 17997488,
               "3c66f81d553a1727965b95798ad859924db0d38866ffb41ff2f146b4b2aee408"),
    ),
    "linux-x64-cuda13": (
        _llama("llama-b13865-bin-ubuntu-cuda-13.5-x64.tar.gz", 229243408,
               "29170410eabd25af096e079289ad7e86a812a31ba7e827f55e3d24a3b616e340"),
        _CUDA13_LIBS_LINUX,
    ),
    "linux-x64-vulkan": (
        _llama("llama-b13865-bin-ubuntu-vulkan-x64.tar.gz", 33135057,
               "f7a269cdb5ebce4780ca1aa2476ed32c47b20f2d360201d2f47cdd076cc4e19f"),
    ),
    "linux-arm64-vulkan": (
        _llama("llama-b13865-bin-ubuntu-vulkan-arm64.tar.gz", 28553050,
               "4456c362bcd773455b42221666d55332c771a2713e88fa906dc969b3552c334b"),
    ),
}  # fmt: skip
# Basalt needs its own build, the CUDA 13 libraries, and uv, which gives it a private Python.
BASALT_BUILDS: dict[str, tuple[Asset, ...]] = {
    "windows-x64": (
        Asset("jesdga95/basalt", BASALT_TAG, "basalt-v0.12.0-windows-x64.zip", 83197970,
              "80cb6ca543be672c2c8e9bbd63cfaf6680dfaf6cd9686bf8a2d43c2adaf626a8"),
        _CUDA13_LIBS,
        Asset("astral-sh/uv", UV_TAG, "uv-x86_64-pc-windows-msvc.zip", 15809813,
              "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"),
    ),
    "linux-x64": (
        Asset("jesdga95/basalt", BASALT_TAG, "basalt-v0.12.0-linux-x64.tar.gz", 88526560,
              "c8366c300cf896b3bf5221b9a15a52dae27735c1429af51ae7b4712e5f948244"),
        _CUDA13_LIBS_LINUX,
        Asset("astral-sh/uv", UV_TAG, "uv-x86_64-unknown-linux-gnu.tar.gz", 17300110,
              "5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9"),
    ),
}  # fmt: skip


def current_platform() -> str:
    system = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}.get(platform.system(), "other")
    arm = platform.machine().lower() in ("arm64", "aarch64")
    return f"{system}-{'arm64' if arm else 'x64'}"


def nvidia_driver() -> int:
    """Major version of the NVIDIA driver, or 0 without one."""
    text = (run_tool(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"]) or "").strip()
    head = text.split(".")[0]
    return int(head) if head.isdigit() else 0


def choose_llama(target: str, hw: HardwareProfile, driver: int) -> tuple[Asset, ...] | None:
    if hw.vendor == "nvidia":
        # CUDA 13 left out the cards before compute capability 7.5.
        if hw.compute_cap >= 7.5 and driver >= MIN_DRIVER and f"{target}-cuda13" in LLAMA_BUILDS:
            return LLAMA_BUILDS[f"{target}-cuda13"]
        if hw.compute_cap >= 5.0 and driver >= 551 and f"{target}-cuda12" in LLAMA_BUILDS:
            return LLAMA_BUILDS[f"{target}-cuda12"]
    # The Vulkan build runs on every other card, and on the processor when there is none.
    return LLAMA_BUILDS.get(f"{target}-vulkan") or LLAMA_BUILDS.get(target)


def engine_status(
    cfg: Config, hw: HardwareProfile, *, target: str | None = None, driver: int | None = None
) -> list[dict[str, Any]]:
    """What this computer needs, where it was found, and how much there is to download."""
    target = target or current_platform()
    if driver is None:
        driver = nvidia_driver() if hw.vendor == "nvidia" else 0
    llama = choose_llama(target, hw, driver)
    basalt = BASALT_BUILDS.get(target) if hw.is_blackwell and driver >= MIN_DRIVER else None
    note = None
    if hw.vendor == "nvidia" and driver < MIN_DRIVER:
        note = f"Update your NVIDIA driver to version {MIN_DRIVER} or newer to get the fastest engine."
    rows: list[dict[str, Any]] = []
    counted: set[str] = set()  # files that two missing engines share are downloaded once
    for engine, title, job, binary, assets in (
        ("llama-server", "llama.cpp", "Runs .gguf models on every computer", cfg.llama_server.binary, llama),
        ("basalt", "Basalt", "Runs .basalt models, the fastest on this card", cfg.basalt.binary, basalt),
    ):
        path = find_binary(binary)
        if not assets and not path:
            continue
        managed = managed_binary(engine)
        size = sum(asset.size for asset in assets or () if asset.sha256 not in counted)
        if not path:
            counted |= {asset.sha256 for asset in assets or ()}
        rows.append({
            "id": engine,
            "title": title,
            "job": job,
            "path": Path(path).as_posix() if path else None,
            "managed": bool(path and managed and Path(path) == managed),
            "version": (assets[0].tag if assets else None),
            "size": size,
            "can_install": bool(assets),
            "note": note,
        })  # fmt: skip
    return rows


def install(
    engines: list[str],
    hw: HardwareProfile,
    progress: Progress,
    *,
    target: str | None = None,
    driver: int | None = None,
) -> list[Path]:
    """Download, check and unpack ``engines``. Shared files are downloaded once."""
    target = target or current_platform()
    if driver is None:
        driver = nvidia_driver() if hw.vendor == "nvidia" else 0
    builds = {"llama-server": choose_llama(target, hw, driver), "basalt": BASALT_BUILDS.get(target)}
    wanted: dict[str, tuple[Asset, ...]] = {}
    for engine in engines:
        assets = builds.get(engine)
        if not assets:
            raise SetupError(f"There is no ready-made {engine} for this computer.")
        wanted[engine] = assets

    files = {asset.sha256: asset for assets in wanted.values() for asset in assets}
    total = sum(asset.size for asset in files.values())
    root = engines_dir()
    downloads = root / "downloads"
    try:
        downloads.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(root).free
    except OSError as exc:
        raise SetupError(f"The folder {root} cannot be used: {exc.strerror or exc}") from exc
    needed = int(total * (1 + UNPACKED))
    if free < needed:
        raise SetupError(f"Not enough space in {root}: {needed / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free.")

    done = 0
    try:
        for asset in files.values():
            path = downloads / f"{asset.sha256[:12]}-{asset.name}"
            if not path.is_file():  # it gets this name only after its checksum was right
                hub.fetch(asset.url, path, asset.size, asset.sha256, lambda d, s, b=done: progress(
                    {"state": s, "done": b + d, "total": total}))  # fmt: skip
            done += asset.size
        placed = []
        for engine, assets in wanted.items():
            progress({"state": "installing", "done": total, "total": total, "what": engine})
            placed.append(_place(engine, [downloads / f"{a.sha256[:12]}-{a.name}" for a in assets], assets[0].tag))
    except hub.HubError as exc:
        raise SetupError(str(exc)) from exc
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        raise SetupError(f"The engines could not be unpacked: {exc}") from exc
    shutil.rmtree(downloads, ignore_errors=True)
    progress({"state": "done", "done": total, "total": total})
    return placed


def _place(engine: str, archives: list[Path], tag: str) -> Path:
    """Unpack into a new folder. Only its marker file, written last, makes it count as installed."""
    folder = engines_dir() / f"{engine}-{tag}"
    if folder.exists():
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            raise SetupError(f"{engine} is in use. Stop LocalForge, then try again.") from exc
    unpack(archives[0], folder)
    program = engine + (".exe" if os.name == "nt" else "")
    binary = next((path for path in folder.rglob(program) if path.is_file()), None)
    if binary is None:
        raise SetupError(f"{engine} is not in the downloaded file.")
    if len(archives) > 1:  # the CUDA libraries
        unpack(archives[1], binary.parent, flat=True)
    if engine == "basalt":
        # Basalt looks for its Python beside the bin folder.
        _private_python(binary.parent.parent, archives[2], folder)
    elif os.name == "nt":
        _add_runtime(binary.parent)
    marker = folder / "ready.txt"
    marker.write_text(binary.relative_to(folder).as_posix(), encoding="utf-8")
    for old in engines_dir().glob(f"{engine}-*"):
        if old != folder:
            shutil.rmtree(old, ignore_errors=True)
    return binary


def unpack(archive: Path, folder: Path, *, flat: bool = False) -> None:
    """Unpack inside ``folder`` only. With ``flat``, all files go directly into it."""
    folder.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as source:
            for item in source.infolist():
                name = PurePosixPath(item.filename.replace("\\", "/"))
                if item.is_dir():
                    continue
                if name.is_absolute() or ".." in name.parts or ":" in item.filename:
                    raise SetupError("The downloaded file has an unsafe content and was not used.")
                target = folder / (name.name if flat else name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(item) as data, target.open("wb") as sink:
                    shutil.copyfileobj(data, sink, 1024 * 1024)
        return
    with tarfile.open(archive) as source:
        for member in source:
            if flat:
                if member.isdir():
                    continue
                member.name = PurePosixPath(member.name).name
            source.extract(member, folder, filter="data")


def _add_runtime(folder: Path) -> None:
    """The Visual C++ runtime beside the engine, for computers that do not have it."""
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    bundled = Path(getattr(sys, "_MEIPASS", folder)) / "runtime"
    for name in RUNTIME_DLLS:
        if not (system / name).is_file() and (bundled / name).is_file():
            shutil.copy2(bundled / name, folder / name)


def _private_python(project: Path, archive: Path, folder: Path) -> None:
    tools = folder / "uv"
    unpack(archive, tools)
    program = next((path for path in tools.rglob("uv*") if path.stem == "uv" and path.is_file()), None)
    if program is None:
        raise SetupError("The Python installer is not in the downloaded file.")
    env = child_env(UV_PYTHON_INSTALL_DIR=str(folder / "python"), UV_CACHE_DIR=str(folder / "uv-cache"))
    for name in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "UV_PROJECT_ENVIRONMENT"):
        env.pop(name, None)
    command = [str(program), "sync", "--frozen", "--managed-python", "--no-dev", "--link-mode", "copy", "--no-progress"]
    try:
        done = subprocess.run(
            command,
            cwd=project,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=900,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise SetupError("Installing the Python parts of Basalt took too long. Try again.") from exc
    if done.returncode:
        lines = done.stdout.decode("utf-8", "replace").strip().splitlines()
        reason = lines[-1] if lines else f"code {done.returncode}"
        raise SetupError(f"The Python parts of Basalt could not be installed: {reason}")
    shutil.rmtree(folder / "uv-cache", ignore_errors=True)
    shutil.rmtree(tools, ignore_errors=True)
