"""Build/test auto-detection, a safe runner and a compactor that keeps only high-signal lines."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .engines import kill_tree
from .paths import child_env, is_frozen

MAX_LINES = 60
MAX_LINE_CHARS = 240
_MAX_READ = 4 * 1024 * 1024

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_ERROR = re.compile(
    r"^E\s|\b(?:FAILED|FAIL|FATAL|panicked)\b|\berror(?:\[\w+\])?\s*[:(]|\berror TS\d+|\b\w*(?:Error|Exception)\b"
    r"|\bfatal:|\bTraceback\b|SCRIPT ERROR|^\s*(?:✕|✗|×|not ok\b)|:\d+: [A-Z]{1,4}\d{3,4}\b",
    re.IGNORECASE,
)
_CLEAN = re.compile(r"\b0 (?:errors?|failed|failures)\b|\bno errors?\b", re.IGNORECASE)
_LOCATION = re.compile(r"^\s*(?:File \"|-->|at .+:\d+)|^\S+\.\w+[:(]\d+")
_SUMMARY = re.compile(r"^=+ .* =+$|\b\d+ (?:passed|failed|errors?)\b|^test result:|^Tests?:|^Found \d+", re.IGNORECASE)
_VOLATILE = [
    (re.compile(r"0x[0-9a-fA-F]+"), "0xN"),
    (re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d\S*"), "TIME"),
    (re.compile(r"\b\d+(?:\.\d+)?\s?(?:ms|s|sec|seconds|m)\b"), "DURATION"),
    (re.compile(r"(?:[A-Za-z]:)?[\\/](?:[^\\/\s:\"']+[\\/])+"), ""),  # folders of absolute paths
    (re.compile(r"(?<=\w):\d+(?::\d+)?|\bline \d+|\(\d+,\d+\)"), ":N"),
    (re.compile(r"\s+"), " "),
]


@dataclass(frozen=True)
class VerifyResult:
    command: str
    exit_code: int | None  # None: timed out
    duration: float
    output: str
    fingerprint: str | None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def render(self) -> str:
        """At most MAX_LINES lines, header included."""
        state = "PASS" if self.ok else "TIMEOUT (FAIL)" if self.exit_code is None else "FAIL"
        head = [f"status: {state} exit={self.exit_code} time={self.duration:.1f}s", f"command: {self.command}"]
        if self.fingerprint:
            head.append(f"error_fingerprint: {self.fingerprint}")
        body = compact(self.output, MAX_LINES - len(head), success=self.ok)
        return "\n".join(head + body)


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def _clean_lines(text: str) -> list[str]:
    lines = []
    for raw in strip_ansi(text).replace("\r\n", "\n").split("\n"):
        line = raw.rsplit("\r", 1)[-1].rstrip()  # keep the final state of a progress bar
        lines.append(line if len(line) <= MAX_LINE_CHARS else line[: MAX_LINE_CHARS - 3] + "...")
    return lines


def _is_error(line: str) -> bool:
    return bool(_ERROR.search(line)) and not _CLEAN.search(line)


def compact(text: str, limit: int = MAX_LINES, *, success: bool = False) -> list[str]:
    lines = [line for line in _clean_lines(text) if line.strip()]
    if success:
        limit = min(limit, 12)
    if len(lines) <= limit:
        return lines
    keep: set[int] = set()

    def add(indexes: list[int], room: int) -> None:
        # One line of the budget is reserved for the "omitted" note.
        for index in indexes:
            if len(keep) >= min(room, limit - 1):
                return
            keep.add(index)

    seen: set[str] = set()
    errors = []
    for index, line in enumerate(lines):
        if _is_error(line) and (key := _normalise(line)) not in seen:
            seen.add(key)
            errors.append(index)
    tail = list(range(len(lines) - 1, max(-1, len(lines) - 9), -1))
    if success:
        add(tail, limit)
    else:
        add([i for i, line in enumerate(lines) if _SUMMARY.search(line)][-4:], 4)
        add(tail[:6], 10)
        add(errors, limit * 2 // 3)
        for index in errors:
            near = [i for i in range(max(0, index - 2), min(len(lines), index + 3)) if _LOCATION.search(lines[i])]
            add(near, limit)
        add(errors, limit)
        add([i for index in errors for i in (index - 1, index + 1) if 0 <= i < len(lines)], limit)
        add(tail, limit)
    chosen = [lines[i] for i in sorted(keep)]
    return [f"[{len(lines) - len(chosen)} low-signal lines omitted]", *chosen]


def _normalise(line: str) -> str:
    for pattern, replacement in _VOLATILE:
        line = pattern.sub(replacement, line)
    return line.strip()


def error_fingerprint(text: str) -> str:
    """SHA-1 of the distinct error lines, ignoring times, addresses, folders and line numbers."""
    lines = [line for line in _clean_lines(text) if line.strip()]
    errors = [n for line in lines if _is_error(line) and (n := _normalise(line))]
    if not errors:
        errors = [_normalise(line) for line in lines[-5:]]
    return hashlib.sha1("\n".join(sorted(set(errors))).encode("utf-8")).hexdigest()


def _python(root: Path) -> str | None:
    for folder in (".venv", "venv"):
        for relative in ("Scripts/python.exe", "bin/python"):
            candidate = root / folder / relative
            if candidate.is_file():
                return str(candidate)
    if not is_frozen():
        return sys.executable
    return shutil.which("python3") or shutil.which("python")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def detect_command(root: Path) -> list[str] | None:
    """The first check that fits the project: tests before type checks before linters."""
    pyproject = _read_text(root / "pyproject.toml")
    has_tests = any(root.glob("test_*.py")) or any((root / "tests").rglob("test_*.py"))
    if "[tool.pytest" in pyproject or (root / "pytest.ini").is_file() or has_tests:
        if python := _python(root):
            return [python, "-m", "pytest", "-q", "--color=no"]
    if (root / "Cargo.toml").is_file():
        return ["cargo", "check", "--color=never"]
    if (root / "package.json").is_file():
        try:
            script = json.loads(_read_text(root / "package.json")).get("scripts", {}).get("test", "")
        except (ValueError, AttributeError):
            script = ""
        if script and "no test specified" not in script:
            return ["npm", "test", "--silent"]
    if (root / "tsconfig.json").is_file():
        return ["npx", "--no-install", "tsc", "--noEmit", "--pretty", "false"]
    if (root / "project.godot").is_file():
        return ["godot", "--headless", "--path", str(root), "--quit"]
    if "[tool.ruff" in pyproject or (root / "ruff.toml").is_file() or any(root.glob("*.py")):
        return ["ruff", "check", "--output-format=concise", "."]
    return None


def run_command(command: str | list[str], root: Path, timeout_sec: float) -> VerifyResult:
    label = command if isinstance(command, str) else subprocess.list2cmdline(command)
    if isinstance(command, list):
        exe = shutil.which(command[0])
        if not exe:
            text = f"error: {command[0]} is not installed or not on PATH"
            return VerifyResult(label, 127, 0.0, text, error_fingerprint(text))
        command = [exe, *command[1:]]
    env = child_env(NO_COLOR="1", CI="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    started = time.monotonic()
    code: int | None
    # A file, not a pipe: a grandchild that survives could keep a pipe open and block us forever.
    with tempfile.TemporaryFile() as sink:
        process = subprocess.Popen(
            command,
            shell=isinstance(command, str),
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,  # stdin belongs to the MCP transport
            stdout=sink,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            code = process.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            if process.poll() is None:
                kill_tree(process.pid, grace=2)
        size = sink.seek(0, os.SEEK_END)
        sink.seek(max(0, size - _MAX_READ))
        output = sink.read().decode("utf-8", "replace")
    duration = time.monotonic() - started
    if code is None:
        output += f"\nerror: timed out after {timeout_sec:g} s"
    return VerifyResult(label, code, duration, output, None if code == 0 else error_fingerprint(output))


def verify(root: Path, command: str | None = None, timeout_sec: float = 60) -> str:
    chosen = command.strip() if command and command.strip() else detect_command(root)
    if not chosen:
        return "error: no build or test setup detected; pass a command"
    return run_command(chosen, root, max(1, min(timeout_sec, 3600))).render()
