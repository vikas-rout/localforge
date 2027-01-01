"""OpenAI-compatible router in front of the engines."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import Receive, Scope, Send

from . import __version__
from .config import ROLES, Config, Role
from .engines import EngineError, EngineSupervisor, LaunchPlan, VramBusyError
from .sanitizer import StreamSanitizer, inject_loop_hint, sanitize_message

log = logging.getLogger("localforge.server")

_LOOPBACK = ("127.0.0.1", "localhost", "::1")


class AcquireRequest(BaseModel):
    timeout_sec: float = Field(300, gt=0, le=3600)
    ttl_sec: float = Field(2100, gt=0, le=86400)


class ReleaseRequest(BaseModel):
    token: str


class ApiError(Exception):
    def __init__(self, status: int, message: str, kind: str = "invalid_request_error") -> None:
        super().__init__(message)
        self.status, self.message, self.kind = status, message, kind


def _error_body(message: str, kind: str) -> dict[str, Any]:
    return {"error": {"message": message, "type": kind}}


class _LeasedStream(StreamingResponse):
    """Runs ``cleanup`` even if the client left before the first byte was sent."""

    def __init__(self, content: AsyncIterator[bytes], cleanup: Callable[[], None]) -> None:
        super().__init__(content, media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
        self._cleanup = cleanup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._cleanup()


def _resolve_role(name: Any) -> Role:
    short = str(name or "").rsplit("/", 1)[-1]
    for role in ROLES:
        if short == role:
            return role
    raise ApiError(404, f"unknown model {name!r}; use one of: {', '.join(ROLES)}")


def _sse(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n".encode()


async def _relay(upstream: httpx.Response) -> AsyncIterator[bytes]:
    """Forward an engine's SSE stream through the sanitizer."""
    cleaner = StreamSanitizer()
    try:
        async for line in upstream.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                log.warning("skipped a malformed chunk from the engine")
                continue
            for item in cleaner.feed(chunk) if isinstance(chunk, dict) else []:
                yield _sse(item)
        for item in cleaner.flush():
            yield _sse(item)
        yield b"data: [DONE]\n\n"
    except httpx.HTTPError as exc:
        # No [DONE]: the client must see that the answer is incomplete.
        yield _sse(_error_body(f"the engine connection was lost: {type(exc).__name__}", "engine_error"))


def create_app(cfg: Config, supervisor: EngineSupervisor | None = None) -> FastAPI:
    engines = supervisor or EngineSupervisor(cfg)
    client = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=10), trust_env=False)
    background: set[asyncio.Task[Any]] = set()

    def spawn(work: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(work)
        background.add(task)
        task.add_done_callback(background.discard)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await engines.aclose()
        await client.aclose()

    app = FastAPI(title="LocalForge", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.engines = engines
    if cfg.server.host in _LOOPBACK:
        # Stops web pages from reaching the router through DNS rebinding.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=[*_LOOPBACK, "[::1]"])

    @app.exception_handler(ApiError)
    async def on_api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(_error_body(exc.message, exc.kind), exc.status)

    @app.exception_handler(EngineError)
    async def on_engine_error(_: Request, exc: EngineError) -> JSONResponse:
        return JSONResponse(_error_body(str(exc), "engine_error"), 503)

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        text = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        return JSONResponse(_error_body(text, "invalid_request_error"), 422)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        entries = [
            {"id": role, "name": cfg.model_for(role).display_name or role, "object": "model", "created": 0,
             "owned_by": "localforge",
             "context_window": cfg.model_for(role).max_context}
            for role in ROLES
        ]  # fmt: skip
        return {"object": "list", "data": entries}

    @app.get("/v1/localforge/status")
    async def status() -> dict[str, Any]:
        hardware = engines.hardware.to_dict() if engines.hardware else None
        return {"version": __version__, "hardware": hardware, **engines.status()}

    @app.post("/v1/chat/completions")
    async def chat(request: Request) -> Any:
        try:
            body = await request.json()
        except ValueError:
            raise ApiError(400, "the request body is not valid JSON") from None
        if not isinstance(body, dict):
            raise ApiError(400, "the request body must be a JSON object")
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
            raise ApiError(400, "messages must be a non-empty list of objects")
        role = _resolve_role(body.get("model"))
        body["model"] = role
        body["messages"] = inject_loop_hint(messages, cfg.loop_threshold)
        if body.get("temperature") is None:
            body["temperature"] = cfg.model_for(role).temperature
        if body.get("stream"):
            return await _stream(role, body)
        async with engines.lease(role) as plan:
            reply = await _forward(plan, body, stream=False)
        try:
            data = reply.json()
        except ValueError:
            raise ApiError(502, "the engine returned an invalid response", "engine_error") from None
        for choice in data.get("choices") or []:
            if isinstance(choice.get("message"), dict):
                sanitize_message(choice["message"])
        return JSONResponse(data)

    async def _forward(plan: LaunchPlan, body: dict[str, Any], *, stream: bool) -> httpx.Response:
        # Planner and builder can share one loaded model, which knows only the name it was started with.
        body = {**body, "model": plan.role}
        request = client.build_request("POST", f"{plan.base_url}/v1/chat/completions", json=body)
        try:
            reply = await client.send(request, stream=stream)
            if reply.status_code >= 400:
                detail = (await reply.aread()).decode("utf-8", "replace")
                await reply.aclose()
        except httpx.HTTPError as exc:
            raise ApiError(502, f"the engine is not reachable: {type(exc).__name__}", "engine_error") from exc
        if reply.status_code >= 400:
            try:
                detail = json.loads(detail)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                detail = detail[:500]
            raise ApiError(reply.status_code, f"{plan.engine}: {detail}", "engine_error")
        return reply

    async def _stream(role: Role, body: dict[str, Any]) -> StreamingResponse:
        plan = await engines.checkout(role)
        try:
            upstream = await _forward(plan, body, stream=True)
        except BaseException:
            engines.checkin()
            raise

        def cleanup() -> None:
            # Closing the connection makes the engine stop generating.
            spawn(upstream.aclose())
            engines.checkin()

        return _LeasedStream(_relay(upstream), cleanup)

    def _require_client_header(request: Request) -> None:
        # A custom header cannot be sent cross-origin without a CORS preflight, which is never granted.
        if request.headers.get("x-localforge") != "1":
            raise ApiError(403, "the x-localforge header is required")

    @app.post("/internal/vram/acquire")
    async def acquire(request: Request, options: AcquireRequest) -> Any:
        _require_client_header(request)
        started = time.monotonic()
        try:
            token = await engines.acquire_vram(timeout=options.timeout_sec, ttl=options.ttl_sec)
        except VramBusyError as exc:
            raise ApiError(409, str(exc), "vram_busy") from exc
        return {"token": token, "waited_sec": round(time.monotonic() - started, 3)}

    @app.post("/internal/vram/release")
    async def release(request: Request, options: ReleaseRequest) -> dict[str, bool]:
        _require_client_header(request)
        return {"released": await engines.release_vram(options.token)}

    return app
