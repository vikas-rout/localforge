"""Command line entry point, including the embedded self-test that also runs from the frozen executable.

Imports are absolute because PyInstaller runs this file as a plain script.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import AsyncGenerator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from localforge import __version__
from localforge.config import Config, ConfigError, Role, find_config, load_config
from localforge.paths import is_frozen, opencode_config_path, presets_dir, self_command, templates_dir, user_config_path

# -- init-opencode ------------------------------------------------------------------------------


def parse_jsonc(text: str) -> Any:
    """JSON with // and /* */ comments and trailing commas."""
    token = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.DOTALL)
    plain = token.sub(lambda m: m.group() if m.group()[0] == '"' else " ", text.lstrip("\ufeff"))
    plain = re.sub(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', lambda m: m.group(1) or "", plain)
    return json.loads(plain)


def render_opencode(command: list[str], cfg: Config) -> str:
    text = (templates_dir() / "opencode.jsonc.template").read_text(encoding="utf-8")
    planner, builder = cfg.model_for("planner"), cfg.model_for("builder")

    def title(role: Role) -> str:
        return json.dumps(cfg.title_for(role) or f"LocalForge {role.capitalize()}", ensure_ascii=False)

    values = {
        '["localforge", "mcp"]': json.dumps(command, ensure_ascii=False),
        "http://127.0.0.1:8080": cfg.router_url,
        '"LocalForge Planner"': title("planner"),
        '"LocalForge Builder"': title("builder"),
    }
    if planner.path:  # without a model, the template has the better values
        values['"context": 65536'] = f'"context": {planner.max_context}'
        values['"temperature": 0.3'] = f'"temperature": {planner.temperature:g}'
    if builder.path:
        values['"context": 131072'] = f'"context": {builder.max_context}'
        values['"temperature": 0.6'] = f'"temperature": {builder.temperature:g}'
    # One pass, so a new value is never replaced again.
    return re.sub("|".join(map(re.escape, values)), lambda m: values[m.group()], text)


def refresh_opencode(existing: dict[str, Any], ours: dict[str, Any]) -> dict[str, Any] | None:
    """Update only the model names, limits and program. None when OpenCode is not connected to LocalForge."""
    provider = (existing.get("providers") or {}).get("localforge")
    if not isinstance(provider, dict):
        return None
    fresh = ours["providers"]["localforge"]
    provider = {**provider, "models": {**(provider.get("models") or {}), **fresh["models"]}}
    provider["settings"] = {**(provider.get("settings") or {}), "baseURL": fresh["settings"]["baseURL"]}
    agents = dict(existing.get("agents") or {})
    for name in ("plan", "build"):
        if isinstance(agents.get(name), dict):
            agents[name] = {**agents[name], "request": ours["agents"][name]["request"]}
    merged = {**existing, "providers": {**existing["providers"], "localforge": provider}}
    tools = ((existing.get("mcp") or {}).get("servers") or {}).get("localforge")
    if isinstance(tools, dict):  # the program moves when the desktop app brings its own
        servers = {**existing["mcp"]["servers"]}
        servers["localforge"] = {**tools, "command": ours["mcp"]["servers"]["localforge"]["command"]}
        merged["mcp"] = {**existing["mcp"], "servers": servers}
    return {**merged, "agents": agents} if agents else merged


def merge_opencode(existing: dict[str, Any], ours: dict[str, Any]) -> dict[str, Any]:
    """Add the LocalForge entries and keep everything else the user has."""
    merged = {**existing, "$schema": existing.get("$schema", ours["$schema"])}
    for key in ("providers", "agents"):
        merged[key] = {**(existing.get(key) or {}), **ours[key]}
    mcp = dict(existing.get("mcp") or {})
    mcp["servers"] = {**(mcp.get("servers") or {}), **ours["mcp"]["servers"]}
    merged["mcp"] = mcp
    merged.setdefault("tool_output", ours["tool_output"])
    return merged


def cmd_init_opencode(args: argparse.Namespace) -> int:
    from localforge import manage

    cfg = load_config(args.config)
    command = [str(Path(args.exe_path).expanduser().resolve()), "mcp"] if args.exe_path else self_command("mcp")
    text = render_opencode(command, cfg)
    target = opencode_config_path()
    existing = target.read_text(encoding="utf-8-sig") if target.is_file() else None
    if existing and existing.strip():
        try:
            current = parse_jsonc(existing)
            if not isinstance(current, dict):
                raise ValueError("the top level is not an object")
        except ValueError as exc:
            print(f"error: cannot parse {target}: {exc}. Fix or move the file, then run this again.", file=sys.stderr)
            return 1
        merged = (refresh_opencode if args.refresh else merge_opencode)(current, parse_jsonc(text))
        if merged is None or merged == current:
            print("OpenCode is not connected to LocalForge" if merged is None else f"{target} is already up to date")
            return 0
        text = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
    elif args.refresh:
        print("OpenCode is not connected to LocalForge")
        return 0
    if args.dry_run:
        print(f"# dry run: would write {target}\n{text}")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    if existing is not None:
        backup = target.with_name(f"{target.name}.{time.strftime('%Y%m%d-%H%M%S')}.bak")
        shutil.copy2(target, backup)
        print(f"backup: {backup}")
    part = target.with_name(target.name + ".part")
    part.unlink(missing_ok=True)
    # The config can hold API keys, so nobody else may read it, not even while it is written.
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as sink:
        sink.write(text)
    if existing is not None:
        shutil.copymode(target, part)
    part.replace(target)
    print(f"wrote {target}")
    print(manage.reload_opencode())
    return 0


# -- setup, use, config -------------------------------------------------------------------------


def _manage(name: str) -> Callable[[argparse.Namespace], int]:
    def run(args: argparse.Namespace) -> int:
        from localforge import manage

        return getattr(manage, name)(args)

    return run


cmd_setup, cmd_use, cmd_config = _manage("cmd_setup"), _manage("cmd_use"), _manage("cmd_config")


# -- models -------------------------------------------------------------------------------------


def cmd_models(args: argparse.Namespace) -> int:
    from localforge import hub
    from localforge.hardware import probe

    cfg = load_config(args.config)
    hw = probe(vram_total_mib=cfg.hardware.vram_total_mib)
    words = {"good": "fits", "slow": "slow here", "too-big": "too big", "unsupported": "not supported here"}
    try:
        if args.action == "download":
            if not args.target or not args.file:
                raise hub.HubError("Use: localforge models download OWNER/NAME FILE")

            def show(step: dict[str, Any]) -> None:
                if args.json:
                    print(json.dumps(step), flush=True)
                else:
                    share = 100 * step["done"] / max(step["total"], 1)
                    print(f"\r{step['state']:<13}{share:5.1f}%  {step['done'] / 1e9:.1f} GB", end="", flush=True)

            path = hub.download(args.target, args.file, Path(args.dir) if args.dir else cfg.download_dir, show)
            print(json.dumps({"state": "saved", "path": path.as_posix()}) if args.json else f"\nsaved {path}")
            return 0
        if args.action == "search":
            result: Any = hub.search(args.target or "", hw)
            rows = [f"{r['repo']}  ({r['downloads']:,} downloads)" for r in result]
        elif args.action == "files":
            result = hub.files(args.target or "", hw)
            rows = [f"{r['size'] / 1e9:6.1f} GB  {words[r['fit']]:<19}{r['file']}" for r in result]
        else:
            result = hub.overview(cfg, hw)
            rows = [f"folder: {result['folder']}", "installed:"]
            rows += [f"  {r['size'] / 1e9:6.1f} GB  {words[r['fit']]:<19}{r['file']}" for r in result["installed"]]
            rows.append("recommended for this computer:")
            rows += [f"  {r['size'] / 1e9:6.1f} GB  {r['repo']} {r['file']}" for r in result["recommended"]]
    except hub.HubError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result) if args.json else "\n".join(rows))
    return 0


# -- doctor -------------------------------------------------------------------------------------


def _reachable(url: str) -> bool:
    import httpx

    try:
        return httpx.get(url, timeout=1, trust_env=False).status_code == 200
    except (httpx.HTTPError, httpx.InvalidURL):
        return False


def doctor_report(config_path: str | None) -> dict[str, Any]:
    from localforge.paths import find_binary
    from localforge.hardware import compute_budget, probe, recommend_preset

    source = find_config(config_path)
    cfg = load_config(config_path)
    hw = probe(vram_total_mib=cfg.hardware.vram_total_mib)
    # Closed ports answer slowly on Windows, so check both services at the same time.
    with ThreadPoolExecutor(2) as pool:
        services = pool.map(_reachable, (f"{cfg.studio.comfyui_url}/system_stats", f"{cfg.router_url}/health"))
        comfyui, router = services
    models: dict[str, Any] = {}
    for role in ("planner", "builder"):
        model = cfg.model_for(role)
        budget = compute_budget(
            hw, is_moe=model.is_moe, ceiling=model.max_context, min_reserve_mib=cfg.hardware.min_reserve_mib
        )
        models[role] = {
            "path": model.path,
            "name": model.display_name,
            "exists": bool(model.path and os.path.isfile(model.path)),
            "fallback_path": model.fallback_path,
            "max_context": budget.max_context,
            "tier": budget.tier,
        }
    return {
        "version": __version__,
        "frozen": is_frozen(),
        "config": str(source) if source else None,
        "hardware": hw.to_dict(),
        "recommended_preset": recommend_preset(hw),
        "llama_server": find_binary(cfg.llama_server.binary),
        "basalt": find_binary(cfg.basalt.binary),
        "comfyui": comfyui,
        "router": router,
        "models": models,
    }


def cmd_doctor(args: argparse.Namespace) -> int:
    if args.write_config:
        from localforge.hardware import probe, recommend_preset

        preset = presets_dir() / f"{args.preset or recommend_preset(probe())}.yaml"
        if not preset.is_file():
            known = ", ".join(sorted(p.stem for p in presets_dir().glob("*.yaml")))
            print(f"error: unknown preset {args.preset!r}; use one of: {known}", file=sys.stderr)
            return 1
        target = Path(args.write_config).expanduser()
        if target.exists():
            print(f"kept the existing {target}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(preset, target)
            print(f"wrote {target} from preset {preset.stem}")
        return 0
    report = doctor_report(args.config)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    hw = report["hardware"]
    memory = (
        f"{hw['total_mib']} MiB total, {hw['free_mib']} MiB free" if hw["total_mib"]
        else "memory unknown; set hardware.vram_total_mib" if hw["gpu_available"] else f"{hw['ram_mib']} MiB RAM"
    )  # fmt: skip

    def found(value: Any, missing: str = "not found") -> str:
        return str(value) if value and value is not True else "reachable" if value else missing

    print(f"LocalForge {report['version']}")
    print(f"  device        {hw['name']} [{hw['vendor']}] - {memory}")
    if hw["vendor"] == "nvidia":
        turbo = "yes" if hw["is_blackwell"] else "no"
        print(f"  Basalt ready  {turbo} (compute capability {hw['compute_cap']})")
    print(f"  preset        {report['recommended_preset']}")
    print(f"  config        {found(report['config'], 'defaults (no localforge.yaml)')}")
    print(f"  llama-server  {found(report['llama_server'])}")
    print(f"  basalt        {found(report['basalt'], 'not found (optional)')}")
    print(f"  ComfyUI       {found(report['comfyui'], 'not running (optional)')}")
    print(f"  router        {found(report['router'], 'not running')}")
    for role, model in report["models"].items():
        state = "not configured" if not model["path"] else "ok" if model["exists"] else "file missing"
        print(f"  {role:<13} {state}; context up to {model['max_context']} ({model['tier']} tier)")
    return 0


# -- serve, mcp, undo, bench --------------------------------------------------------------------


def cmd_serve(args: argparse.Namespace) -> int:
    import logging

    import uvicorn

    from localforge.server import create_app

    cfg = load_config(args.config)
    if args.port:
        cfg.server.port = args.port
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if cfg.server.host not in ("127.0.0.1", "localhost", "::1"):
        print("warning: the router has no authentication and listens beyond this computer", file=sys.stderr)
    print(f"LocalForge {__version__} on {cfg.router_url}/v1", file=sys.stderr)
    uvicorn.run(create_app(cfg), host=cfg.server.host, port=cfg.server.port, log_level="warning")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from localforge.mcp_server import run

    # Without --config the file is read when a tool needs it, so a bad one cannot block the code tools.
    run(load_config(args.config) if args.config else None)
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    from localforge.hashline import HashlineError, undo_last

    try:
        print(undo_last(Path(args.root), force=args.force))
        return 0
    except HashlineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def cmd_bench(args: argparse.Namespace) -> int:
    import httpx

    cfg = load_config(args.config)
    body = {
        "model": args.model,
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": args.max_tokens,
        "messages": [{"role": "user", "content": "Write a Python function that merges two sorted lists."}],
    }
    started = time.perf_counter()
    first: float | None = None
    pieces = tokens = 0
    try:
        with httpx.stream(
            "POST", f"{cfg.router_url}/v1/chat/completions", json=body, timeout=None, trust_env=False
        ) as reply:
            if reply.status_code != 200:
                print(f"error: {reply.read().decode('utf-8', 'replace')}", file=sys.stderr)
                return 1
            for line in reply.iter_lines():
                if not line.startswith("data:") or line.endswith("[DONE]"):
                    continue
                chunk = json.loads(line[5:])
                if "error" in chunk:
                    print(f"error: {chunk['error'].get('message')}", file=sys.stderr)
                    return 1
                delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
                if delta.get("content") or delta.get("reasoning_content"):
                    first = first or time.perf_counter()
                    pieces += 1
                tokens = (chunk.get("usage") or {}).get("completion_tokens") or tokens
    except httpx.ConnectError:
        print(f"error: no router at {cfg.router_url}; start it with: localforge serve", file=sys.stderr)
        return 1
    if first is None:
        print("error: the model returned no text", file=sys.stderr)
        return 1
    count, span = tokens or pieces, max(time.perf_counter() - first, 1e-6)
    print(f"model={args.model} first_token={first - started:.2f}s tokens={count} speed={count / span:.1f} tok/s")
    print("first_token includes loading the model if it was not in memory")
    return 0


# -- test-all: embedded self-test ---------------------------------------------------------------


class FakeBackend:
    """A localhost stand-in for llama-server, Basalt and ComfyUI. Shared with the pytest suite."""

    IMAGE = b"\x89PNG\r\n\x1a\nfake"

    def __init__(self, port: int = 0, events: list[str] | None = None, name: str = "fake") -> None:
        self.name = name
        self.events = events if events is not None else []
        self.requests: list[dict[str, Any]] = []
        self.message: dict[str, Any] = {"role": "assistant", "content": f"hello from {name}"}
        self.chunks: list[dict[str, Any]] | None = None  # deltas of a streamed answer
        self.delay = 0.0
        self.loading_polls = 0  # answer "still loading" this many times
        self.comfy_error: str | None = None
        self.active = self.max_active = 0
        self._lock = threading.Lock()
        backend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                pass

            def reply(self, data: Any, status: int = 200, kind: str = "application/json") -> None:
                body = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                path = self.path.split("?")[0]
                if path == "/health":
                    backend.loading_polls -= 1
                    self.reply({"status": "ok", "loaded": backend.loading_polls < 0})
                elif path == "/system_stats":
                    self.reply({"system": {}})
                elif path.startswith("/history/"):
                    self.reply(backend.history())
                elif path == "/view":
                    self.reply(backend.IMAGE, kind="image/png")
                else:
                    self.reply({"error": "not found"}, 404)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/v1/chat/completions":
                    backend.chat(self, body)
                elif self.path == "/prompt":
                    backend.requests.append(body)
                    backend.events.append("comfy:prompt")
                    self.reply({"prompt_id": "p1"})
                else:
                    backend.events.append(f"comfy:{self.path.strip('/')}")
                    self.reply({})

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            # On Windows this option would let two servers share one port.
            allow_reuse_address = os.name != "nt"

        self._server = Server(("127.0.0.1", port), Handler)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def history(self) -> dict[str, Any]:
        if self.comfy_error:
            details = [["execution_error", {"exception_message": self.comfy_error}]]
            return {"p1": {"status": {"status_str": "error", "messages": details}, "outputs": {}}}
        image = {"filename": "out.png", "subfolder": "", "type": "output"}
        return {"p1": {"status": {"status_str": "success"}, "outputs": {"9": {"images": [image]}}}}

    def chat(self, handler: Any, body: dict[str, Any]) -> None:
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            self.requests.append(body)
            self.events.append(f"chat:{self.name}")
            if not body.get("stream"):
                time.sleep(self.delay)
                finish = "tool_calls" if self.message.get("tool_calls") else "stop"
                choice = {"index": 0, "message": self.message, "finish_reason": finish}
                handler.reply({"id": "c1", "object": "chat.completion", "choices": [choice]})
                return
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.end_headers()
            deltas = self.chunks if self.chunks is not None else [{"content": self.message["content"]}]
            for delta in [*deltas, None]:
                choice = {"index": 0, "delta": delta or {}, "finish_reason": None if delta else "stop"}
                payload = {"id": "c1", "object": "chat.completion.chunk", "choices": [choice]}
                handler.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
                handler.wfile.flush()
                time.sleep(self.delay)
            handler.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            self.events.append(f"disconnect:{self.name}")
        finally:
            with self._lock:
                self.active -= 1

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class FakeLauncher:
    """Starts a FakeBackend instead of an engine process and records what happened."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.plans: list[Any] = []
        self.running: dict[str, FakeBackend] = {}
        self.fail: set[str] = set()
        self.configure: Callable[[FakeBackend], None] = lambda _: None

    def __call__(self, plan: Any) -> Any:
        launcher = self
        name = f"{plan.engine}:{plan.role}"
        self.plans.append(plan)
        self.events.append(f"start:{name}")
        backend = None if plan.engine in self.fail else FakeBackend(plan.port, self.events, name)
        if backend:
            self.configure(backend)
            self.running[name] = backend

        class Handle:
            def poll(self) -> int | None:
                return None if launcher.running.get(name) is backend and backend else 1

            def stop(self) -> None:
                if backend and launcher.running.pop(name, None):
                    backend.close()
                    launcher.events.append(f"stop:{name}")

            def log_tail(self) -> str:
                return "simulated failure"

        return Handle()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@asynccontextmanager
async def running_router(cfg: Config, launcher: FakeLauncher, hw: Any) -> AsyncGenerator[Any, None]:
    """The real router on a real socket, with fake engines behind it."""
    import uvicorn

    from localforge.engines import EngineSupervisor
    from localforge.server import create_app

    engines = EngineSupervisor(cfg, launcher=launcher, prober=lambda: hw, poll_interval=0.02)
    server = uvicorn.Server(uvicorn.Config(create_app(cfg, engines), port=cfg.server.port, log_level="error"))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if task.done():
                raise RuntimeError("the router did not start")
            await asyncio.sleep(0.01)
        yield engines
    finally:
        server.should_exit = True
        await asyncio.gather(task, return_exceptions=True)


def fake_setup(folder: Path, **models: dict[str, Any]) -> Config:
    """A config whose model files and engine binaries are empty placeholder files."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("planner.gguf", "builder.gguf", "builder.basalt", "llama-server", "basalt"):
        (folder / name).touch()
    return Config.model_validate(
        {
            "server": {"port": free_port()},
            "llama_server": {"binary": str(folder / "llama-server"), "port": free_port()},
            "basalt": {"binary": str(folder / "basalt"), "port": free_port()},
            "models": {
                "planner": {"path": str(folder / "planner.gguf"), "max_context": 65536, "temperature": 0.3},
                "builder": {
                    "path": str(folder / "builder.basalt"),
                    "fallback_path": str(folder / "builder.gguf"),
                    "is_moe": True,
                },
                **models,
            },
            "studio": {"poll_interval_sec": 0.02},
            "startup_timeout_sec": 20,
        }
    )


def _check_hardware(_: Path) -> None:
    from localforge.hardware import HardwareProfile, compute_budget, probe

    cpu = probe(lambda argv: None, system="Linux", machine="x86_64", ram_mib=16384)
    assert (cpu.vendor, cpu.gpu_available) == ("cpu", False)
    row = "Test GPU, 16384, 1024, 15360, 12.0"
    card = probe(lambda argv: row if argv[0] == "nvidia-smi" else None, ram_mib=1)
    assert card.is_blackwell and compute_budget(card).vram_reserve_mib == 1024
    expected = {24000: (131072, 131072), 12000: (65536, 131072), 8000: (32768, 65536), 4000: (16384, 16384)}
    for free, contexts in expected.items():
        hw = HardwareProfile("amd", "Test GPU", True, 0, free, 0, free)
        assert tuple(compute_budget(hw, is_moe=moe).max_context for moe in (False, True)) == contexts


async def _check_engines_and_studio(folder: Path) -> None:
    import httpx

    from localforge.hardware import HardwareProfile
    from localforge.studio import generate_asset

    cfg = fake_setup(folder)
    launcher = FakeLauncher()
    comfy = FakeBackend(events=launcher.events, name="comfy")
    cfg.studio.comfyui_url = comfy.url
    turbo = HardwareProfile("nvidia", "Test GPU", True, 0, 16384, 1024, 15360, 12.0)
    try:
        async with running_router(cfg, launcher, turbo):
            async with httpx.AsyncClient(base_url=cfg.router_url, timeout=30, trust_env=False) as client:

                async def ask(model: str) -> None:
                    body = {"model": model, "messages": [{"role": "user", "content": "hi"}]}
                    (await client.post("/v1/chat/completions", json=body)).raise_for_status()

                await ask("planner")
                await ask("builder")
                result = await generate_asset(cfg, folder, "a red cube")
                await ask("builder")
    finally:
        comfy.close()
    assert launcher.events == [
        "start:llama-server:planner", "chat:llama-server:planner", "stop:llama-server:planner",
        "start:basalt:builder", "chat:basalt:builder", "stop:basalt:builder",
        "comfy:prompt", "comfy:free",
        "start:basalt:builder", "chat:basalt:builder", "stop:basalt:builder",
    ], launcher.events  # fmt: skip
    assert result.startswith("saved assets/asset.png")
    assert (folder / "assets" / "asset.png").read_bytes() == FakeBackend.IMAGE


def _check_sanitizer(_: Path) -> None:
    from localforge.sanitizer import inject_loop_hint, repair_json, split_think

    assert split_think("<think>why</think>\nanswer") == ("why", "answer")
    assert json.loads(repair_json('{"a": [1, 2,], "b": ",}",}')) == {"a": [1, 2], "b": ",}"}
    call = {"id": "1", "function": {"name": "verify_build", "arguments": "{}"}}
    turn = [{"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "1", "content": "status: FAIL"}]  # fmt: skip
    assert "[localforge]" not in inject_loop_hint(turn)[-1]["content"]
    assert "[localforge]" in inject_loop_hint(turn * 2)[-1]["content"]


def _check_edits(folder: Path) -> None:
    from localforge.ast_tools import ast_map
    from localforge.hashline import HashlineError, apply_edits, line_hash, undo_last

    target = folder / "sample.py"
    target.write_bytes(b"class A:\n    def run(self):\n        return 1\n")
    outline = ast_map(target, folder)
    assert "1: class A" in outline and "2:   def run(self)" in outline, outline
    anchor = f"3:{line_hash('        return 1')}"
    apply_edits(folder, "sample.py", [{"at": anchor, "text": "        return 2"}])
    assert b"return 2" in target.read_bytes()
    try:
        apply_edits(folder, "sample.py", [{"at": anchor, "text": "        return 3"}])
        raise AssertionError("a stale anchor was accepted")
    except HashlineError:
        pass
    undo_last(folder)
    assert b"return 1" in target.read_bytes()


def _check_verifier(folder: Path) -> None:
    from localforge.verifier import VerifyResult, error_fingerprint, run_command

    noise = [f"compiling unit {i}" for i in range(500)]
    noise[250] = "\x1b[31mERROR: undefined symbol frobnicate\x1b[0m"
    text = "\n".join(noise)
    report = VerifyResult("make", 1, 1.0, text, error_fingerprint(text)).render()
    assert len(report.splitlines()) <= 60 and "undefined symbol frobnicate" in report and "\x1b" not in report
    assert error_fingerprint(text) == error_fingerprint(text.replace("unit 7", "unit 8"))
    assert run_command("echo ready", folder, 20).ok


def _check_mcp(folder: Path) -> None:
    from localforge.mcp_server import create_mcp, tool_schemas

    tools = asyncio.run(tool_schemas(create_mcp(Config(), folder)))
    assert [t["name"] for t in tools] == ["ast_map", "hashline_edit", "verify_build", "generate_asset"]
    assert len(json.dumps(tools, separators=(",", ":"))) < 2200


def _check_resources(_: Path) -> None:
    presets = sorted(presets_dir().glob("*.yaml"))
    assert len(presets) == 8, presets
    for preset in presets:
        load_config(preset)
    config = parse_jsonc(render_opencode(["localforge", "mcp"], Config()))
    assert config["mcp"]["servers"]["localforge"]["command"] == ["localforge", "mcp"]


SELF_TESTS: list[tuple[str, Callable[[Path], Any]]] = [
    ("hardware tiers and free-VRAM scaling", _check_hardware),
    ("engine swap and VRAM studio", _check_engines_and_studio),
    ("reasoning, JSON repair and loop hints", _check_sanitizer),
    ("ast_map, hashline_edit and undo", _check_edits),
    ("verify_build compaction and fingerprint", _check_verifier),
    ("MCP schema budget", _check_mcp),
    ("bundled presets and templates", _check_resources),
]


def run_self_tests() -> int:
    failed = 0
    for title, check in SELF_TESTS:
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="localforge-", ignore_cleanup_errors=True) as folder:
            try:
                outcome = check(Path(folder).resolve())
                if asyncio.iscoroutine(outcome):
                    asyncio.run(asyncio.wait_for(outcome, 60))
                state = "PASS"
            except Exception:
                failed += 1
                state = "FAIL"
                traceback.print_exc()
        print(f"  {state}  {title} ({time.perf_counter() - started:.2f}s)", flush=True)
    print(f"self-test: {len(SELF_TESTS) - failed} passed, {failed} failed", flush=True)
    return 1 if failed else 0


def cmd_test_all(_: argparse.Namespace) -> int:
    code = 0
    tests = Path(__file__).resolve().parents[2] / "tests"
    if not is_frozen() and tests.is_dir() and importlib.util.find_spec("pytest"):
        code = subprocess.run([sys.executable, "-m", "pytest", "-q", str(tests)], cwd=tests.parent).returncode
    return run_self_tests() or code


# -- entry point --------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="localforge", description="Local LLM router and 4-tool MCP studio")
    parser.add_argument("--version", action="version", version=f"localforge {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    def add(name: str, handler: Callable[[argparse.Namespace], int], text: str, config: bool = True) -> Any:
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(handler=handler)
        if config:
            sub.add_argument("--config", help=f"config file (default: ./localforge.yaml or {user_config_path()})")
        return sub

    serve = add("serve", cmd_serve, "Run the OpenAI-compatible router")
    serve.add_argument("--port", type=int)
    add("mcp", cmd_mcp, "Run the MCP stdio server for the current folder")
    init = add("init-opencode", cmd_init_opencode, "Connect OpenCode to LocalForge")
    init.add_argument("--dry-run", action="store_true", help="print the result without writing it")
    init.add_argument("--exe-path", help="LocalForge executable that OpenCode should start")
    init.add_argument("--refresh", action="store_true", help="only update model names and limits, if connected")
    setup = add("setup", cmd_setup, "Set up everything: engines, a model and OpenCode")
    setup.add_argument("--yes", action="store_true", help="download without asking")
    setup.add_argument("--engines", action="store_true", help="only install the engines")
    setup.add_argument("--reinstall", action="store_true", help="install the engines even if they were found")
    setup.add_argument("--check", action="store_true", help="only show which engines are here")
    setup.add_argument("--model", default="auto", help="a file name, none, or auto (default)")
    setup.add_argument("--no-opencode", action="store_true", help="do not change the OpenCode settings")
    setup.add_argument("--json", action="store_true", help="machine-readable; with --engines or --check")
    use = add("use", cmd_use, "Choose the model that plans and builds")
    use.add_argument("model", help="a downloaded model, by name or file")
    use.add_argument("--role", choices=("both", "planner", "builder"), default="both")
    config = add("config", cmd_config, "Show or change the settings")
    config.add_argument("action", choices=("show", "get", "set", "unset", "path"), nargs="?", default="show")
    config.add_argument("key", nargs="?", help="for example models.builder.name")
    config.add_argument("value", nargs="?")
    models = add("models", cmd_models, "List, search and download models from Hugging Face")
    models.add_argument("action", choices=("list", "search", "files", "download"), nargs="?", default="list")
    models.add_argument("target", nargs="?", help="words to search for, or OWNER/NAME")
    models.add_argument("file", nargs="?", help="the file to download")
    models.add_argument("--dir", help="folder for the download (default: where the current models are)")
    models.add_argument("--json", action="store_true")
    doctor = add("doctor", cmd_doctor, "Show the detected hardware, engines and config")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--write-config", metavar="PATH", help="create a config from a preset (never overwrites)")
    doctor.add_argument("--preset", help="preset for --write-config (default: the recommended one)")
    add("test-all", cmd_test_all, "Run the offline test suite; needs no GPU or models", config=False)
    bench = add("bench", cmd_bench, "Measure the speed of a running router")
    bench.add_argument("--model", choices=("planner", "builder"), default="builder")
    bench.add_argument("--max-tokens", type=int, default=256)
    undo = add("undo", cmd_undo, "Revert the newest hashline_edit", config=False)
    undo.add_argument("--root", default=".", help="project folder")
    undo.add_argument("--force", action="store_true", help="restore even if the file changed since")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # paths may hold characters outside the console code page
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
