"""MCP stdio server with exactly four small tools."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Literal

from . import ast_tools, hashline, studio, verifier
from .config import Config, load_config

try:  # mcp 2.x renamed FastMCP
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef]


def project_root() -> Path:
    return Path(os.environ.get("LOCALFORGE_ROOT") or Path.cwd()).resolve()


def create_mcp(cfg: Config | None = None, root: Path | None = None) -> Any:
    base = (root or project_root()).resolve()
    # Log level: stdout carries the protocol, and clients show stderr to the user.
    mcp = FastMCP("localforge", log_level="WARNING")

    @mcp.tool(structured_output=False)
    async def ast_map(path: str = ".", max_lines: int = 120) -> str:
        """Outline classes and functions with line numbers for a file or folder."""
        try:
            target = hashline.resolve_inside(base, path)
        except hashline.HashlineError as exc:
            return f"error: {exc}"
        return await asyncio.to_thread(ast_tools.ast_map, target, base, max_lines)

    @mcp.tool(structured_output=False)
    async def hashline_edit(
        path: str,
        mode: Literal["read", "edit"],
        start_line: int = 1,
        end_line: int = 120,
        edits: list[dict] | None = None,
    ) -> str:
        """Read lines as `42:a7f| code`, or edit by those anchors (all or nothing).
        Edit: {"op":"replace"|"insert_after"|"delete","at":"42:a7f","to":"45:0c1","text":"new"}.
        "to" ends a range. insert_after at "0" adds to the top or creates the file."""
        try:
            if mode == "read":
                return await asyncio.to_thread(hashline.read_window, base, path, start_line, end_line)
            return await asyncio.to_thread(hashline.apply_edits, base, path, edits)
        except hashline.HashlineError as exc:
            return f"error: {exc}"

    @mcp.tool(structured_output=False)
    async def verify_build(command: str | None = None, timeout_sec: int = 60) -> str:
        """Run the project's tests or build (auto-detected) and return a short error report."""
        return await asyncio.to_thread(verifier.verify, base, command, timeout_sec)

    @mcp.tool(structured_output=False)
    async def generate_asset(
        prompt: str,
        kind: Literal["image", "video"] = "image",
        filename: str = "asset.png",
        width: int = 1024,
        height: int = 1024,
    ) -> str:
        """Generate an image or video with ComfyUI and save it in assets/."""
        try:
            return await studio.generate_asset(cfg or load_config(), base, prompt, kind, filename, width, height)
        except Exception as exc:  # the model needs a readable reason, never a stack trace
            return f"error: {exc}"

    return mcp


async def tool_schemas(mcp: Any) -> list[dict[str, Any]]:
    return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in await mcp.list_tools()]


def run(cfg: Config | None = None) -> None:
    create_mcp(cfg).run()
