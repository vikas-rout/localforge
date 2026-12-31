# PyInstaller build definition: pyinstaller --clean --noconfirm localforge.spec
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

datas = [("templates", "templates"), ("presets", "presets"), *copy_metadata("mcp")]
binaries = []
hiddenimports = ["yaml", "psutil"]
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
