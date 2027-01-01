"""Builds the self-contained desktop installer: localforge, then the app with localforge inside.

Usage: python scripts/build_desktop.py [--target TRIPLE] [--keep-server]
Run it with the Python that has the project's dev dependencies (.venv). It needs Node and Rust.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "desktop-ui"
EXE = ".exe" if os.name == "nt" else ""


def run(*command: str, cwd: Path = ROOT) -> None:
    print("==", *command, flush=True)
    subprocess.run([shutil.which(command[0]) or command[0], *command[1:]], cwd=cwd, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", help="Rust target, default: this computer")
    parser.add_argument("--keep-server", action="store_true", help="use the build/server/localforge that is already there")
    args = parser.parse_args()

    # Not dist/: a LocalForge that is running from there cannot be replaced.
    folder = ROOT / "build" / "server"
    server = folder / f"localforge{EXE}"
    if not args.keep_server:
        options = ("--clean", "--noconfirm", "--log-level", "WARN", "--distpath", str(folder))
        run(sys.executable, "-m", "PyInstaller", *options, "localforge.spec")
    run(str(server), "--version")
    run(str(server), "test-all")

    version = subprocess.run(["rustc", "-vV"], capture_output=True, text=True, check=True).stdout
    host = next(line.split()[1] for line in version.splitlines() if line.startswith("host:"))
    target = args.target or host
    binaries = UI / "src-tauri" / "binaries"
    binaries.mkdir(exist_ok=True)
    shutil.copy2(server, binaries / f"localforge-{target}{EXE}")

    extra = ["--target", args.target] if args.target else []
    run("npm", "run", "tauri", "--", "build", "--config", "src-tauri/tauri.bundle.json", *extra, cwd=UI)
    return 0


if __name__ == "__main__":
    sys.exit(main())
