"""ComfyUI client that borrows the VRAM from the LLM while it generates."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx

from .config import Config, StudioConfig
from .hashline import HashlineError, resolve_inside
from .paths import templates_dir

log = logging.getLogger("localforge.studio")

_HEADERS = {"x-localforge": "1"}
_DEFAULT_VARIABLES: dict[str, Any] = {
    "NEGATIVE": "blurry, low quality, watermark, text",
    "CHECKPOINT": "image_model.safetensors",
    "VIDEO_MODEL": "video_model.safetensors",
    "VIDEO_TEXT_ENCODER": "video_text_encoder.safetensors",
    "VIDEO_CLIP_TYPE": "wan",
    "VIDEO_VAE": "video_vae.safetensors",
    "STEPS": 25,
    "CFG": 6.0,
    "FRAMES": 49,
    "FPS": 16,
}


class StudioError(Exception):
    """An asset could not be generated. The message is safe to show to users."""


@asynccontextmanager
async def vram_lease(router_url: str, ttl_sec: float) -> AsyncGenerator[bool, None]:
    """Make the router unload its LLM for the duration of the block.

    Yields False if no router is running: then it holds no VRAM either.
    """
    # The router needs time to finish a running answer, so the read timeout is longer than its own.
    timeout = httpx.Timeout(330, connect=5)
    async with httpx.AsyncClient(base_url=router_url, headers=_HEADERS, timeout=timeout, trust_env=False) as client:
        try:
            reply = await client.post("/internal/vram/acquire", json={"timeout_sec": 300, "ttl_sec": ttl_sec})
        except httpx.ConnectError:
            yield False
            return
        except httpx.HTTPError as exc:
            raise StudioError(f"the router did not hand over the VRAM: {type(exc).__name__}") from exc
        if reply.status_code != 200:
            raise StudioError(f"the router did not hand over the VRAM: {_error_text(reply)}")
        token = reply.json()["token"]
        try:
            yield True
        finally:
            try:
                await client.post("/internal/vram/release", json={"token": token})
            except httpx.HTTPError as exc:
                log.warning("could not release the VRAM (%s); it frees itself later", type(exc).__name__)


def _error_text(reply: httpx.Response) -> str:
    try:
        error = reply.json()["error"]
        return str(error.get("message") if isinstance(error, dict) else error)
    except (ValueError, KeyError, TypeError):
        return f"HTTP {reply.status_code} {reply.text[:300]}"


def fill_workflow(node: Any, variables: dict[str, Any]) -> Any:
    """Replace ``%NAME%`` placeholders. A string that is only a placeholder keeps the value's type."""
    if isinstance(node, dict):
        return {key: fill_workflow(value, variables) for key, value in node.items()}
    if isinstance(node, list):
        return [fill_workflow(value, variables) for value in node]
    if isinstance(node, str):
        whole = re.fullmatch(r"%([A-Z_]+)%", node)
        if whole and whole.group(1) in variables:
            return variables[whole.group(1)]
        return re.sub(r"%([A-Z_]+)%", lambda m: str(variables.get(m.group(1), m.group())), node)
    return node


def load_workflow(cfg: StudioConfig, kind: str) -> dict[str, Any]:
    custom = cfg.image_workflow if kind == "image" else cfg.video_workflow
    path = Path(custom) if custom else templates_dir() / f"comfyui_{kind}_workflow.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise StudioError(f"cannot read the workflow {path}: {exc}") from exc
    if not isinstance(data, dict) or "nodes" in data:
        raise StudioError(f"{path.name} is not in API format; in ComfyUI use 'Export (API)'")
    return data


class ComfyClient:
    def __init__(self, cfg: StudioConfig) -> None:
        self.cfg = cfg
        self._http = httpx.AsyncClient(
            base_url=cfg.comfyui_url.rstrip("/"), timeout=httpx.Timeout(120, connect=5), trust_env=False
        )

    async def __aenter__(self) -> ComfyClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._http.aclose()

    async def ping(self) -> None:
        try:
            (await self._http.get("/system_stats")).raise_for_status()
        except httpx.HTTPError as exc:
            raise StudioError(f"ComfyUI is not reachable at {self.cfg.comfyui_url}") from exc

    async def generate(self, workflow: dict[str, Any]) -> tuple[bytes, str]:
        """Run a workflow and return the first output file as ``(data, extension)``."""
        reply = await self._http.post("/prompt", json={"prompt": workflow, "client_id": "localforge"})
        if reply.status_code != 200:
            raise StudioError(f"ComfyUI rejected the workflow: {self._reject_reason(reply)}")
        prompt_id = reply.json()["prompt_id"]
        deadline = time.monotonic() + self.cfg.timeout_sec
        while time.monotonic() < deadline:
            history = (await self._http.get(f"/history/{prompt_id}")).raise_for_status().json()
            if entry := history.get(prompt_id):
                return await self._download(entry)
            await asyncio.sleep(self.cfg.poll_interval_sec)
        await self._http.post("/interrupt")
        raise StudioError(f"generation timed out after {self.cfg.timeout_sec} s")

    @staticmethod
    def _reject_reason(reply: httpx.Response) -> str:
        reasons = [_error_text(reply)]
        try:
            for node in reply.json().get("node_errors", {}).values():
                reasons += [str(e.get("details") or e.get("message")) for e in node.get("errors", [])]
        except (ValueError, AttributeError):
            pass
        return "; ".join(reasons)[:600]

    async def _download(self, entry: dict[str, Any]) -> tuple[bytes, str]:
        status = entry.get("status") or {}
        if status.get("status_str") == "error":
            failures = [m[1] for m in status.get("messages", []) if m[0] == "execution_error"]
            details = [f.get("exception_message", "") for f in failures]
            raise StudioError(f"ComfyUI failed: {' '.join(details).strip() or 'unknown error'}")
        files = [
            item
            for output in (entry.get("outputs") or {}).values()
            for group in output.values()
            if isinstance(group, list)
            for item in group
            if isinstance(item, dict) and item.get("filename")
        ]
        # Prefer saved results over previews in the temp folder.
        files.sort(key=lambda f: f.get("type") != "output")
        if not files:
            raise StudioError("ComfyUI finished without an output file")
        chosen = files[0]
        query = {key: chosen.get(key, "") for key in ("filename", "subfolder", "type")}
        reply = (await self._http.get("/view", params=query)).raise_for_status()
        return reply.content, Path(chosen["filename"]).suffix.lower()

    async def free(self) -> None:
        try:
            reply = await self._http.post("/free", json={"unload_models": True, "free_memory": True})
            reply.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("ComfyUI did not unload its models: %s", type(exc).__name__)


def save_asset(root: Path, filename: str, data: bytes, extension: str) -> Path:
    """Save below ``assets/`` without ever replacing an existing file."""
    assets = root.resolve() / "assets"
    if not filename.strip() or re.search(r'[<>:"|?*\x00-\x1f]', filename):
        raise StudioError(f"invalid filename: {filename!r}")
    try:
        wanted = resolve_inside(assets, filename)
    except HashlineError:
        raise StudioError("filename must stay inside assets/") from None
    if wanted == assets:
        raise StudioError(f"invalid filename: {filename!r}")
    if extension and wanted.suffix.lower() != extension:
        wanted = wanted.with_suffix(extension)
    wanted.parent.mkdir(parents=True, exist_ok=True)
    target, number = wanted, 1
    while True:
        try:
            with target.open("xb") as sink:
                sink.write(data)
            return target
        except FileExistsError:
            target = wanted.with_stem(f"{wanted.stem}-{number}")
            number += 1


async def generate_asset(
    cfg: Config,
    root: Path,
    prompt: str,
    kind: Literal["image", "video"] = "image",
    filename: str = "asset.png",
    width: int = 1024,
    height: int = 1024,
) -> str:
    if not prompt.strip():
        raise StudioError("prompt is empty")
    if not (64 <= width <= 4096 and 64 <= height <= 4096):
        raise StudioError("width and height must be between 64 and 4096")
    multiple = 8 if kind == "image" else 16
    width, height = width // multiple * multiple, height // multiple * multiple
    variables = {
        **_DEFAULT_VARIABLES,
        **cfg.studio.variables,
        "PROMPT": prompt,
        "WIDTH": width,
        "HEIGHT": height,
        "SEED": random.getrandbits(48),
    }
    workflow = fill_workflow(load_workflow(cfg.studio, kind), variables)
    try:
        async with ComfyClient(cfg.studio) as comfy:
            await comfy.ping()  # before unloading the LLM for nothing
            async with vram_lease(cfg.router_url, cfg.studio.timeout_sec + 300):
                try:
                    data, extension = await comfy.generate(workflow)
                finally:
                    await comfy.free()
    except httpx.HTTPError as exc:
        raise StudioError(f"lost the connection to ComfyUI: {type(exc).__name__}") from exc
    target = save_asset(root, filename, data, extension)
    return f"saved {target.relative_to(root.resolve()).as_posix()} ({kind}, {width}x{height}, {len(data)} bytes)"
