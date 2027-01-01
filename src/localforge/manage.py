"""Everything the desktop app can set up, for the command line: ``setup``, ``use`` and ``config``."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from localforge import hub, installer
from localforge.config import ROLES, Config, ConfigError, find_config, load_config
from localforge.hardware import HardwareProfile, probe, recommend_preset
from localforge.paths import child_env, presets_dir, user_config_path

# -- the config file ----------------------------------------------------------------------------


def read_values(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: the top level must be a mapping")
    return data


def save_values(path: Path, data: dict[str, Any]) -> None:
    """Check and save. The comment at the top stays, and the old file is kept as a backup."""
    try:
        Config.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ConfigError(f"not saved: {details}") from exc
    header = ""
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if not line.startswith("#"):
                break
            header += line + "\n"
        shutil.copy2(path, path.with_name(f"{path.name}.{int(time.time())}.bak"))
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    part.replace(path)


def config_target(explicit: str | None) -> Path:
    return find_config(explicit) or user_config_path()


def set_value(data: dict[str, Any], key: str, value: Any) -> None:
    """Set ``models.builder.name`` and the like. None removes the setting."""
    *parents, last = key.split(".")
    block = data
    for name in parents:
        if value is None and name not in block:
            return
        if not isinstance(block.get(name), dict):
            block[name] = {}
        block = block[name]
    if value is None:
        block.pop(last, None)
    else:
        block[last] = value


def refresh_opencode(config: str | None) -> None:
    from localforge.cli import cmd_init_opencode

    cmd_init_opencode(argparse.Namespace(config=config, exe_path=None, dry_run=False, refresh=True))


def cmd_config(args: argparse.Namespace) -> int:
    path = config_target(args.config)
    if args.action == "path":
        print(path)
        return 0
    if args.action == "show":
        print(yaml.safe_dump(load_config(args.config).model_dump(), sort_keys=False, allow_unicode=True), end="")
        return 0
    if not args.key or (args.action == "set" and args.value is None):
        print("error: use: localforge config set models.builder.name \"My coder\"", file=sys.stderr)
        return 1
    if args.action == "get":
        value: Any = load_config(args.config).model_dump()
        for name in args.key.split("."):
            if not isinstance(value, dict) or name not in value:
                print(f"error: there is no setting {args.key}; see: localforge config show", file=sys.stderr)
                return 1
            value = value[name]
        print(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value)
        return 0
    data = read_values(path)
    try:
        value = yaml.safe_load(args.value) if args.action == "set" else None
    except yaml.YAMLError:
        value = args.value
    set_value(data, args.key, value)
    save_values(path, data)
    print(f"saved {path}")
    refresh_opencode(str(path))
    if not args.key.endswith(".name"):  # a name is only for OpenCode, which has just loaded it
        print("Restart LocalForge to use the change.")
    return 0


# -- choosing a model ---------------------------------------------------------------------------


def use_model(path: Path, model: Path, settings: dict[str, Any] | None, roles: tuple[str, ...], hw: Any) -> None:
    """Make ``model`` do the jobs in ``roles``. A new config starts from the preset for this computer."""
    data = read_values(path)
    if not data:
        preset = presets_dir() / f"{recommend_preset(hw)}.yaml"
        data = {key: value for key, value in read_values(preset).items() if key != "models"}
    moe = bool(re.search(r"\d+B-A[\d.]+B", model.name, re.I))
    values = settings or {"engine": "auto", "is_moe": moe, "temperature": 0.6, "max_context": 65536}
    for role in roles:
        before = (data.get("models") or {}).get(role) or {}
        # The name belongs to the old model; the spare model still helps a .basalt one.
        kept = {key: before[key] for key in ("fallback_path",) if key in before and model.suffix == ".basalt"}
        set_value(data, f"models.{role}", {**values, "path": model.as_posix(), **kept})
    save_values(path, data)


def cmd_use(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    hw = probe(vram_total_mib=cfg.hardware.vram_total_mib)
    installed = hub.overview(cfg, hw)["installed"]
    wanted = args.model.lower()
    found = [m for m in installed if wanted in (m["file"].lower(), m["name"].lower())]
    found = found or [m for m in installed if wanted in m["file"].lower()]
    direct = Path(args.model).expanduser()
    if direct.is_file():
        chosen, settings = direct.resolve(), next((m["settings"] for m in installed if m["file"] == direct.name), None)
    elif len(found) == 1:
        chosen, settings = Path(found[0]["path"]), found[0]["settings"]
    else:
        names = "\n".join(f"  {m['file']}" for m in (found or installed))
        problem = "more than one model matches" if found else "no downloaded model matches"
        print(f"error: {problem} {args.model!r}. Models here:\n{names or '  none'}", file=sys.stderr)
        return 1
    roles = ROLES if args.role == "both" else (args.role,)
    target = config_target(args.config)
    use_model(target, chosen, settings, roles, hw)
    print(f"{' and '.join(roles)}: {chosen.name}\nsaved {target}")
    refresh_opencode(str(target))
    return 0


# -- setup --------------------------------------------------------------------------------------


def _bar(step: dict[str, Any]) -> None:
    share = int(100 * step["done"] / max(step["total"], 1))
    words = {"checking": "Checking", "downloading": "Downloading", "reconnecting": "Connecting again"}
    label = f"Installing {step['what']}" if step["state"] == "installing" else words.get(step["state"], "Finished")
    filled = share * 30 // 100
    print(f"\r  [{'#' * filled}{'.' * (30 - filled)}] {share:3d}%  {label:<26}", end="", flush=True)


def _ask(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin or not sys.stdin.isatty():
        print(f"{question} Skipped. Add --yes to accept.")
        return False
    return input(f"{question} [Y/n] ").strip().lower() in ("", "y", "yes")


def setup_engines(cfg: Config, hw: HardwareProfile, show: Callable[[dict[str, Any]], None], args: Any) -> None:
    rows = installer.engine_status(cfg, hw)
    wanted = [row["id"] for row in rows if row["can_install"] and (args.reinstall or not row["path"])]
    for row in rows if not args.json else []:
        state = f"found at {row['path']}" if row["path"] else "needed"
        print(f"  {row['title']:<10} {state}")
    if not args.json:
        for note in {row["note"] for row in rows if row["note"]}:
            print(f"  {note}")
    if not wanted:
        return
    installer.install(wanted, hw, show)
    if not args.json:
        print()


def _choose_model(cfg: Config, hw: HardwareProfile, args: argparse.Namespace) -> tuple[Path, Any] | None:
    overview = hub.overview(cfg, hw)
    current = cfg.model_for("builder").path
    if args.model == "none" or (args.model == "auto" and current and Path(current).is_file()):
        if current:
            print(f"  using {Path(current).name}")
        return None
    good = [m for m in overview["installed"] if m["fit"] == "good"]
    if args.model != "auto":
        found = [m for m in overview["installed"] + overview["recommended"] if m["file"] == args.model]
        if not found:
            raise hub.HubError(f"{args.model} is not downloaded and not in the list. See: localforge models")
        chosen = found[0]
    elif good:
        chosen = good[0]
    elif overview["recommended"]:
        chosen = overview["recommended"][0]
    else:
        raise hub.HubError("No model in the list fits this computer. Look for one with: localforge models search")
    if "path" in chosen:
        print(f"  using {chosen['file']}")
        return Path(chosen["path"]), chosen["settings"]
    print(f"  {chosen['name']}: {chosen['about']}")
    if not _ask(f"  Download it ({chosen['size'] / 1e9:.1f} GB, from huggingface.co/{chosen['repo']})?", args.yes):
        return None
    path = hub.download(chosen["repo"], chosen["file"], cfg.download_dir, _bar)
    print()
    return path, chosen["settings"]


def cmd_setup(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    hw = probe(vram_total_mib=cfg.hardware.vram_total_mib)
    if args.check:
        rows = installer.engine_status(cfg, hw)
        if args.json:
            print(json.dumps(rows))
        for row in rows if not args.json else []:
            print(f"{row['title']:<10} {row['path'] or 'missing, run: localforge setup --engines'}")
        return 0

    def show(step: dict[str, Any]) -> None:
        print(json.dumps(step), flush=True) if args.json else _bar(step)

    try:
        if not args.json:
            print(f"Computer: {hw.name}\nEngines, the programs that run the models:")
        setup_engines(cfg, hw, show, args)
        if args.engines:
            return 0
        print("Model:")
        chosen = _choose_model(cfg, hw, args)
        target = config_target(args.config)
        if chosen:
            use_model(target, chosen[0], chosen[1], ROLES, hw)
            print(f"  saved {target}")
    except (installer.SetupError, hub.HubError) as exc:
        print(f"{'' if args.json else chr(10)}error: {exc}", file=sys.stderr)
        return 1
    if not args.no_opencode:
        from localforge.cli import cmd_init_opencode

        print("OpenCode:")
        config = str(target) if target.is_file() else None
        code = cmd_init_opencode(argparse.Namespace(config=config, exe_path=None, dry_run=False, refresh=False))
        if code:
            return code
    print("\nReady. Start it with: localforge serve")
    return 0


# -- a running OpenCode -------------------------------------------------------------------------


def _opencode_programs() -> list[Path]:
    """The program inside OpenCode Desktop first, since it belongs to the server that is running."""
    name = "opencode-cli.exe" if os.name == "nt" else "opencode-cli"
    roots = [os.environ.get("APPDATA"), Path.home() / "Library/Application Support", Path.home() / ".config"]
    found = [p for root in roots if root for p in Path(root).glob(f"*opencode*/cli/*/{name}")]
    found.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    plain = shutil.which("opencode")
    return [*found[:1], *([Path(plain)] if plain else [])]


def _run_opencode(program: Path, *words: str) -> str | None:
    try:
        done = subprocess.run(
            [str(program), *words],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=child_env(),
            timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def reload_opencode() -> str:
    """Make a running OpenCode read its config again. Open chats go on. Gives a sentence for the user."""
    for program in _opencode_programs():
        version = re.search(r"(\d+)\.\d+", _run_opencode(program, "--version") or "")
        if not version or int(version.group(1)) < 2:  # older ones cannot reload
            continue
        if "http" not in (_run_opencode(program, "service", "status") or ""):
            return "OpenCode is not open. It uses the new settings when you open it."
        if _run_opencode(program, "reload") is not None:
            return "OpenCode has loaded the new settings."
    return "If OpenCode is open, close it and open it again to see the change."
