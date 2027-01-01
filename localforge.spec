# PyInstaller build definition: pyinstaller --clean --noconfirm localforge.spec
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

datas = [("templates", "templates"), ("presets", "presets"), *copy_metadata("mcp")]
binaries = []
hiddenimports = ["yaml", "psutil"]
# llama.cpp needs the Visual C++ runtime. ``localforge setup`` adds it where Windows does not have it.
system = Path(os.environ.get("SystemRoot", "")) / "System32"
if os.name == "nt":
    datas += [(str(system / name), "runtime") for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")]
for package in ("localforge", "uvicorn", "fastapi", "mcp"):
    hiddenimports += collect_submodules(package, filter=lambda name: not name.startswith("mcp.cli"))
for package in ("tree_sitter", "tree_sitter_language_pack"):
    try:
        extra_datas, extra_binaries, extra_imports = collect_all(package)
        datas += extra_datas
        binaries += extra_binaries
        hiddenimports += extra_imports
    except Exception as error:  # optional: ast_map has a built-in parser
        print(f"localforge.spec: {package} is not bundled ({error})")

analysis = Analysis(
    ["src/localforge/cli.py"],
    pathex=["src"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "tkinter", "PyInstaller", "ruff"],
)
exe = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    name="localforge",
    console=True,
    upx=False,
)
