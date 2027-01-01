"""Engine selection, process supervision and the VRAM swap mutex."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
import psutil

from .config import Config, ModelConfig, Role
from .hardware import Budget, HardwareProfile, compute_budget, probe
from .paths import child_env, state_dir

log = logging.getLogger("localforge.engines")

EngineName = Literal["basalt", "llama-server"]
# Removed from llama.cpp; current builds refuse to start with them.
_LEGACY_FLAGS = {"--no-mmap", "--mlock"}
WHOLE_MODEL_RESERVE_MIB = 512
_NO_ROOM = re.compile(r"MiB available after weights")


class EngineError(Exception):
    """An engine cannot be selected, started or reached. The message is safe to show to users."""


class VramBusyError(EngineError):
    """VRAM could not be handed over in time."""


@dataclass(frozen=True)
class LaunchPlan:
    role: Role
    engine: EngineName
    argv: list[str]
    port: int
    budget: Budget
    warnings: list[str] = field(default_factory=list)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class ProcessHandle(Protocol):
    def poll(self) -> int | None: ...
    def stop(self) -> None: ...
    def log_tail(self) -> str: ...


Launcher = Callable[[LaunchPlan], ProcessHandle]
Prober = Callable[[], HardwareProfile]


def kill_tree(pid: int, grace: float = 10.0) -> None:
    """Stop a process and all its children: politely first, then forcefully."""
    try:
        parent = psutil.Process(pid)
        family = [*parent.children(recursive=True), parent]
    except psutil.NoSuchProcess:
        return
    for proc in family:
        try:
            proc.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(family, timeout=grace)
    for proc in alive:
        try:
            proc.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=5)


class EngineProcess:
    """A real engine process, with its output in a log file."""

    def __init__(self, plan: LaunchPlan) -> None:
        logs = state_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        self.log_path = logs / f"{plan.engine}-{plan.role}.log"
        with self.log_path.open("wb") as sink:
            self._proc = subprocess.Popen(
                plan.argv,
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=subprocess.STDOUT,
                env=child_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def poll(self) -> int | None:
        return self._proc.poll()

    def stop(self) -> None:
        if self._proc.poll() is None:
            kill_tree(self._proc.pid)
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log.error("engine process %s did not exit", self._proc.pid)

    def log_text(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def log_tail(self) -> str:
        return "\n".join(self.log_text().splitlines()[-12:])


def find_binary(name: str) -> str | None:
    if os.path.isfile(name):
        return str(Path(name).resolve())
    return shutil.which(name)


def slow_start_warning(name: str, log_text: str) -> str | None:
    """Basalt says in its log when part of a model did not fit in memory. That makes every answer slow."""
    found = re.search(r"experts on SSD \(([\d.]+) GiB\)", log_text)
    if not found:
        return None
    return (
        f"{name} does not fit in memory: {found.group(1)} GB of it is read from the disk, so answers are slow. "
        "Close other programs and restart LocalForge, or choose a smaller model."
    )


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        # Windows needs the opposite option to refuse a port that something else already listens on.
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR if exclusive is None else exclusive, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return True
        return False


def _must_fit_whole(model: ModelConfig) -> bool:
    """Muse Glimmer packs have no experts to move to RAM, so they start only if everything fits."""
    name = Path(model.path or "").name.lower()
    return name.startswith("muse-glimmer") and name.endswith(".basalt")


def write_basalt_config(
    cfg: Config, role: Role, hw: HardwareProfile, budget: Budget, *, without_drafter: bool = False
) -> Path:
    model = cfg.model_for(role)
    entry: dict[str, Any] = {
        "model": str(Path(model.path or "").resolve()),
        "alias": role,
        "gpu": str(hw.gpu_index),
        "kv": budget.basalt_kv,
        "max-context": budget.max_context,
        "vision": "dynamic",
    }
    if model.reasoning_effort:
        entry["reasoning-effort"] = model.reasoning_effort
    if model.thinking_budget:
        entry["reasoning-budget-tokens"] = model.thinking_budget
    reserve = budget.vram_reserve_mib
    if _must_fit_whole(model):
        reserve = min(reserve, WHOLE_MODEL_RESERVE_MIB)
        entry["kv-resident"] = "auto"  # context that does not fit goes to RAM
        if without_drafter:
            entry["spec"] = 0
    document = {
        "version": 2,
        "models": [entry],
        "engine": {"resident-experts": True, "vram-reserve-mib": reserve},
        "server": {"host": "127.0.0.1", "port": cfg.basalt.port},
    }
    target = state_dir() / "run" / role / "basalt_config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return target


def _gguf_path(model: ModelConfig) -> str | None:
    if model.path and not model.path.lower().endswith(".basalt"):
        return model.path
    return model.fallback_path


def _llama_argv(cfg: Config, role: Role, binary: str, gguf: str, budget: Budget, warnings: list[str]) -> list[str]:
    model = cfg.model_for(role)
    argv = [
        binary, "--model", gguf, "--alias", role,
        "--host", "127.0.0.1", "--port", str(cfg.llama_server.port),
        "-c", str(budget.max_context),
        "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "--jinja", "-np", "1",
    ]  # fmt: skip
    if model.is_moe:
        argv += ["--cpu-moe", "--moe-cache-fit"]
    if model.reasoning_effort:
        argv += ["--reasoning-effort", model.reasoning_effort]
    if model.thinking_budget:
        argv += ["--reasoning-budget", str(model.thinking_budget)]
    if model.mmproj:
        argv += ["--mmproj", model.mmproj]
    for arg in [*cfg.llama_server.extra_args, *model.extra_args]:
        if arg in _LEGACY_FLAGS:
            warnings.append(f"ignored the removed llama-server flag {arg}")
        else:
            argv.append(arg)
    return argv


def build_plan(
    cfg: Config, role: Role, hw: HardwareProfile, *, allow_basalt: bool = True, without_drafter: bool = False
) -> LaunchPlan:
    """Pick the engine and build its command line. Writes the Basalt config when Basalt is chosen."""
    model = cfg.model_for(role)
    ceiling = max(cfg.model_for(other).max_context for other in cfg.roles_sharing(role))
    budget = compute_budget(
        hw, is_moe=model.is_moe, ceiling=ceiling, min_reserve_mib=cfg.hardware.min_reserve_mib
    )
    warnings: list[str] = []
    is_pack = bool(model.path and model.path.lower().endswith(".basalt"))
    wants_basalt = bool(model.path) and (model.engine == "basalt" or (model.engine == "auto" and is_pack))

    if wants_basalt:
        binary = find_binary(cfg.basalt.binary)
        if not allow_basalt:
            reason = "Basalt failed to start"
        elif not hw.is_blackwell:
            reason = "Basalt needs an NVIDIA GPU with compute capability 12.0 or later"
        elif not binary:
            reason = f"the Basalt binary was not found ({cfg.basalt.binary})"
        elif not os.path.isfile(model.path or ""):
            reason = f"the model file was not found ({model.path})"
        else:
            if _must_fit_whole(model) and budget.basalt_kv == "int8":
                # Its context may use RAM, so the limit for dense models does not apply.
                budget = replace(budget, max_context=ceiling)
            config = write_basalt_config(cfg, role, hw, budget, without_drafter=without_drafter)
            argv = [binary, "serve", "--config", str(config)]
            return LaunchPlan(role, "basalt", argv, cfg.basalt.port, budget, warnings)
        warnings.append(f"{role}: {reason}; using llama-server instead")
        log.warning(warnings[-1])
        gguf = model.fallback_path or (None if is_pack else model.path)
        if not gguf:
            raise EngineError(f"{role}: {reason}, and no fallback_path (GGUF) is configured")
    else:
        gguf = _gguf_path(model)
        if not gguf:
            raise EngineError(f"{role}: no model configured; set models.{role}.path in localforge.yaml")

    if not os.path.isfile(gguf):
        raise EngineError(f"{role}: model file not found: {gguf}")
    binary = find_binary(cfg.llama_server.binary)
    if not binary:
        raise EngineError(f"llama-server was not found ({cfg.llama_server.binary}); install llama.cpp or set its path")
    argv = _llama_argv(cfg, role, binary, gguf, budget, warnings)
    return LaunchPlan(role, "llama-server", argv, cfg.llama_server.port, budget, warnings)


class EngineSupervisor:
    """Keeps at most one LLM in VRAM.

    ``_gate`` is a FIFO lock around "decide what is loaded", so requests for the other role or for
    the studio cannot be starved. Running requests are counted in ``_inflight``: an engine is only
    stopped once that count is zero.
    """

    def __init__(
        self,
        cfg: Config,
        *,
        launcher: Launcher = EngineProcess,
        prober: Prober | None = None,
        poll_interval: float = 0.25,
    ) -> None:
        self.cfg = cfg
        self._launcher = launcher
        self._prober = prober or (lambda: probe(vram_total_mib=cfg.hardware.vram_total_mib))
        self._poll_interval = poll_interval
        self._gate = asyncio.Lock()
        self._changed = asyncio.Condition()
        self._inflight = 0
        self._plan: LaunchPlan | None = None
        self._handle: ProcessHandle | None = None
        self._vram_token: str | None = None
        self._vram_deadline = 0.0
        self._closing = False
        self._tasks: set[asyncio.Task[None]] = set()
        self.hardware: HardwareProfile | None = None
        self.swaps = 0

    # -- public API -------------------------------------------------------------------------

    async def checkout(self, role: Role) -> LaunchPlan:
        """Load ``role`` if needed and reserve it. Every checkout needs exactly one checkin."""
        async with self._gate:
            await self._wait_vram_released()
            if self._closing:
                raise EngineError("LocalForge is shutting down")
            if not (self._plan and role in self.cfg.roles_sharing(self._plan.role) and self._alive()):
                await self._wait_idle(None)
                await self._load(role)
            assert self._plan is not None
            self._inflight += 1
            return self._plan

    def checkin(self) -> None:
        """Synchronous on purpose: it must also work while the caller is being cancelled."""
        self._inflight -= 1
        task = asyncio.get_running_loop().create_task(self._notify())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _notify(self) -> None:
        async with self._changed:
            self._changed.notify_all()

    @asynccontextmanager
    async def lease(self, role: Role) -> AsyncGenerator[LaunchPlan, None]:
        plan = await self.checkout(role)
        try:
            yield plan
        finally:
            self.checkin()

    async def acquire_vram(self, *, timeout: float = 300, ttl: float = 2100) -> str:
        """Unload the LLM and hold VRAM for the studio. The hold expires after ``ttl`` seconds."""
        try:
            async with asyncio.timeout(timeout):
                async with self._gate:
                    await self._wait_vram_released()
                    await self._wait_idle(None)
                    await self._stop_engine()
                    self._vram_token = secrets.token_hex(8)
                    self._vram_deadline = time.monotonic() + ttl
                    return self._vram_token
        except TimeoutError:
            raise VramBusyError(f"VRAM was still in use after {timeout:g} s") from None

    async def release_vram(self, token: str) -> bool:
        async with self._changed:
            if not self._vram_token or not secrets.compare_digest(token.encode(), self._vram_token.encode()):
                return False
            self._vram_token = None
            self._changed.notify_all()
            return True

    async def aclose(self) -> None:
        self._closing = True
        async with self._changed:
            self._vram_token = None
            self._changed.notify_all()
        async with self._gate:
            await self._stop_engine()

    def status(self) -> dict[str, Any]:
        plan = self._plan if self._alive() else None
        return {
            "active_role": plan.role if plan else None,
            "active_model": self.cfg.model_for(plan.role).display_name if plan else None,
            "engine": plan.engine if plan else None,
            "max_context": plan.budget.max_context if plan else None,
            "warnings": plan.warnings if plan else [],
            "inflight": self._inflight,
            "swaps": self.swaps,
            "vram_held_by_studio": self._vram_held(),
        }

    # -- internals --------------------------------------------------------------------------

    def _alive(self) -> bool:
        return self._handle is not None and self._handle.poll() is None

    def _vram_held(self) -> bool:
        return self._vram_token is not None and time.monotonic() < self._vram_deadline

    async def _wait_idle(self, timeout: float | None) -> None:
        async with asyncio.timeout(timeout):
            async with self._changed:
                await self._changed.wait_for(lambda: self._inflight == 0)

    async def _wait_vram_released(self) -> None:
        async with self._changed:
            while self._vram_held():
                try:
                    async with asyncio.timeout(self._vram_deadline - time.monotonic()):
                        await self._changed.wait()
                except TimeoutError:
                    if not self._vram_held():
                        log.warning("the studio VRAM hold expired; reclaiming it")
            self._vram_token = None

    async def _stop_engine(self) -> None:
        handle, self._handle, self._plan = self._handle, None, None
        if handle:
            await asyncio.to_thread(handle.stop)

    async def _load(self, role: Role) -> None:
        await self._stop_engine()
        # Probe after the old engine is gone: its memory must count as free.
        self.hardware = await asyncio.to_thread(self._prober)
        plan = build_plan(self.cfg, role, self.hardware)
        try:
            await self._start(plan)
        except EngineError as exc:
            model = self.cfg.model_for(role)
            if plan.engine == "basalt" and _must_fit_whole(model) and _NO_ROOM.search(str(exc)):
                # Its drafter takes 1.7 GiB and only adds speed, so the same model still runs without it.
                lean = build_plan(self.cfg, role, self.hardware, without_drafter=True)
                lean.warnings.append(
                    f"Other programs use much of the graphics memory, so {model.display_name} runs slower. "
                    "Close them and restart LocalForge."
                )
                try:
                    await self._start(lean)
                    self.swaps += 1
                    return
                except EngineError as second:
                    exc = second
            if plan.engine != "basalt" or not model.fallback_path:
                raise exc
            log.warning("Basalt failed to start: %s", exc)
            await self._start(build_plan(self.cfg, role, self.hardware, allow_basalt=False))
        self.swaps += 1

    async def _start(self, plan: LaunchPlan) -> None:
        if await asyncio.to_thread(_port_in_use, plan.port):
            raise EngineError(f"port {plan.port} is already in use; stop the other program or change the port")
        log.info("starting %s for %s (context %s)", plan.engine, plan.role, plan.budget.max_context)
        try:
            handle = await asyncio.to_thread(self._launcher, plan)
        except OSError as exc:
            raise EngineError(f"cannot start {plan.engine}: {exc}") from exc
        try:
            await self._wait_healthy(plan, handle)
        except BaseException:
            await asyncio.shield(asyncio.to_thread(handle.stop))
            raise
        read_log = getattr(handle, "log_text", None)
        name = self.cfg.model_for(plan.role).display_name or plan.role
        warning = slow_start_warning(name, read_log()) if read_log else None
        if warning:
            plan.warnings.append(warning)
            log.warning(warning)
        self._plan, self._handle = plan, handle

    async def _wait_healthy(self, plan: LaunchPlan, handle: ProcessHandle) -> None:
        deadline = time.monotonic() + self.cfg.startup_timeout_sec
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            while time.monotonic() < deadline:
                code = handle.poll()
                if code is not None:
                    raise EngineError(f"{plan.engine} exited with code {code} while loading\n{handle.log_tail()}")
                try:
                    reply = await client.get(f"{plan.base_url}/health")
                    # Basalt answers 200 with "loaded": false while it is still reading weights.
                    if reply.status_code == 200 and reply.json().get("loaded", True):
                        return
                except (httpx.HTTPError, ValueError, AttributeError):
                    pass
                await asyncio.sleep(self._poll_interval)
        raise EngineError(f"{plan.engine} was not ready after {self.cfg.startup_timeout_sec:g} s")
