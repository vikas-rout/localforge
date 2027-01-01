"""Resource and user paths that work from source, from a wheel and from a frozen executable."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_root() -> Path:
    """Directory that holds ``templates/`` and ``presets/``."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    packaged = Path(__file__).resolve().parent / "_resources"
    return packaged if packaged.is_dir() else Path(__file__).resolve().parents[2]


def templates_dir() -> Path:
    return resource_root() / "templates"


def presets_dir() -> Path:
    return resource_root() / "presets"


def config_home() -> Path:
    """XDG config home on every OS (OpenCode uses ~/.config on Windows too, never %APPDATA%)."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return Path(xdg).expanduser() if xdg else Path.home() / ".config"


def opencode_config_path() -> Path:
    return config_home() / "opencode" / "opencode.jsonc"


def user_config_path() -> Path:
    return config_home() / "localforge" / "localforge.yaml"


def state_dir() -> Path:
    """Per-user runtime files: engine logs and generated engine configs."""
    return Path.home() / ".localforge"


def engines_dir() -> Path:
    """Engines that LocalForge installed itself."""
    return state_dir() / "engines"


def managed_binary(name: str) -> Path | None:
    """The program of an engine that ``localforge setup`` finished installing."""
    for marker in sorted(engines_dir().glob(f"{name}-*/ready.txt"), reverse=True):
        path = marker.parent / marker.read_text(encoding="utf-8").strip()
        if path.is_file():
            return path
    return None


def find_binary(name: str) -> str | None:
    """A full path, else the engine that LocalForge installed, else the one in PATH."""
    if os.path.isfile(name):
        return str(Path(name).resolve())
    managed = managed_binary(name) if name in ("basalt", "llama-server") else None
    return str(managed) if managed else shutil.which(name)


def self_command(*args: str) -> list[str]:
    """Command line that starts this same LocalForge again."""
    if is_frozen():
        return [sys.executable, *args]
    return [sys.executable, "-m", "localforge.cli", *args]


def child_env(**extra: str) -> dict[str, str]:
    """Environment for child processes, without the frozen bundle's private library paths."""
    env = dict(os.environ)
    if is_frozen():
        bundle = str(getattr(sys, "_MEIPASS", ""))
        for key in [k for k in env if k.startswith("_PYI_") or k == "_MEIPASS2"]:
            env.pop(key)
        for key in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            original = env.pop(f"{key}_ORIG", None)
            if original is not None:
                env[key] = original
            elif bundle and bundle in env.get(key, ""):
                env.pop(key)
        if bundle:
            parts = env.get("PATH", "").split(os.pathsep)
            env["PATH"] = os.pathsep.join(p for p in parts if not p.startswith(bundle))
    env.update(extra)
    return env
