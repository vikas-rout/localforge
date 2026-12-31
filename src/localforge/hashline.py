"""Hash-anchored reads and atomic, verified edits with snapshots and undo."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_WINDOW = 400
KEEP_SNAPSHOTS = 200
_ANCHOR = re.compile(r"^\s*(\d+):([0-9a-f]{3})\b")


class HashlineError(Exception):
    """An edit or read was refused. No file was changed."""


def line_hash(text: str) -> str:
    return hashlib.blake2s(text.encode("utf-8", "surrogatepass"), digest_size=2).hexdigest()[:3]


def resolve_inside(root: Path, path: str) -> Path:
    """Resolve ``path`` and refuse anything outside ``root``, including through symlinks."""
    base = root.resolve()
    target = (base / path).resolve()
    if not target.is_relative_to(base):
        raise HashlineError(f"path is outside the project: {path}")
    return target


@dataclass
class _Document:
    bom: str
    lines: list[str]  # without line endings
    endings: list[str]

    @property
    def newline(self) -> str:
        return "\r\n" if self.endings.count("\r\n") > self.endings.count("\n") else "\n"

    def render(self) -> bytes:
        body = "".join(line + end for line, end in zip(self.lines, self.endings, strict=True))
        return (self.bom + body).encode("utf-8")


def _load(path: Path) -> _Document:
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise HashlineError(f"not a UTF-8 text file: {path.name}") from None
    except OSError as exc:
        raise HashlineError(f"cannot read {path.name}: {exc.strerror}") from None
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    lines, endings = [], []
    for raw in re.findall(r"[^\n]*\n|[^\n]+$", text[len(bom) :]):
        end = "\r\n" if raw.endswith("\r\n") else "\n" if raw.endswith("\n") else ""
        lines.append(raw[: len(raw) - len(end)])
        endings.append(end)
    return _Document(bom, lines, endings)


def _format(lines: list[str], start: int, end: int) -> str:
    return "\n".join(f"{n}:{line_hash(lines[n - 1])}| {lines[n - 1]}" for n in range(start, end + 1))


def read_window(root: Path, path: str, start_line: int = 1, end_line: int = 120) -> str:
    target = resolve_inside(root, path)
    if not target.is_file():
        raise HashlineError(f"file not found: {path}")
    lines = _load(target).lines
    total = len(lines)
    start = max(1, start_line)
    end = min(total, max(start, end_line), start + MAX_WINDOW - 1)
    header = f"{path} lines {start}-{end} of {total}"
    if start > total:
        return f"{path} has {total} lines"
    return f"{header}\n{_format(lines, start, end)}"


def _anchor(value: Any, lines: list[str], stale: list[int]) -> int:
    match = _ANCHOR.match(str(value))
    if not match:
        raise HashlineError(f"bad anchor {value!r}; expected LINE:HASH such as 42:a7f")
    number = int(match.group(1))
    if not 1 <= number <= len(lines) or line_hash(lines[number - 1]) != match.group(2):
        stale.append(number)
    return number


def _plan(edits: Any, lines: list[str]) -> list[tuple[int, int, list[str]]]:
    """Validate every edit against the current lines. Returns (start, end, new_lines) slices."""
    if not isinstance(edits, list) or not edits:
        raise HashlineError("edits must be a non-empty list")
    changes: list[tuple[int, int, list[str]]] = []
    stale: list[int] = []
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) - {"op", "at", "to", "text"}:
            raise HashlineError("each edit takes only: op, at, to, text")
        op = edit.get("op", "replace")
        text = edit.get("text")
        if op not in ("replace", "insert_after", "delete"):
            raise HashlineError(f"unknown op {op!r}; use replace, insert_after or delete")
        if op != "delete" and not isinstance(text, str):
            raise HashlineError(f"{op} needs text")
        new = [] if op == "delete" else str(text).replace("\r\n", "\n").removesuffix("\n").split("\n")
        if op == "insert_after" and str(edit.get("at")).strip() == "0":
            changes.append((0, 0, new))
            continue
        first = _anchor(edit.get("at"), lines, stale)
        if op == "insert_after":
            changes.append((first, first, new))
            continue
        last = _anchor(edit["to"], lines, stale) if edit.get("to") else first
        if last < first:
            raise HashlineError(f"'to' ({last}) is before 'at' ({first})")
        changes.append((first - 1, last, new))
    if stale:
        near = max(1, min(stale) - 3), min(len(lines), max(stale) + 3)
        near = near[0], min(near[1], near[0] + 60)
        fresh = _format(lines, *near) if near[0] <= near[1] else "(the line does not exist)"
        raise HashlineError(
            f"hash mismatch at line {', '.join(map(str, sorted(set(stale))))}; nothing was changed. "
            f"Current content:\n{fresh}"
        )
    changes.sort(key=lambda c: (c[0], c[1]))
    for (_, end, _), (start, _, _) in zip(changes, changes[1:], strict=False):
        if start < end:
            raise HashlineError(f"edits overlap near line {start + 1}; nothing was changed")
    return changes


def _write_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=target.parent, prefix=".localforge-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as sink:
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
        if target.exists():
            shutil.copymode(target, temp)
        elif os.name != "nt":
            os.chmod(temp, 0o644)
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _digest(data: bytes) -> str:
    return hashlib.blake2s(data).hexdigest()


def snapshots_dir(root: Path) -> Path:
    return root.resolve() / ".localforge" / "snapshots"


def ensure_state_dir(root: Path) -> Path:
    """Create ``.localforge`` in a project, with a .gitignore so that it is never committed."""
    state = root.resolve() / ".localforge"
    state.mkdir(exist_ok=True)
    ignore = state / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    return state


def _snapshot(root: Path, target: Path, before: bytes | None, after: bytes) -> Path:
    ensure_state_dir(root)
    folder = snapshots_dir(root)
    folder.mkdir(exist_ok=True)
    slot = folder / f"{time.time_ns():020d}"
    while slot.exists():
        slot = folder / f"{int(slot.name) + 1:020d}"
    slot.mkdir()
    if before is not None:
        (slot / "content").write_bytes(before)
    meta = {
        "path": target.relative_to(root.resolve()).as_posix(),
        "created": before is None,
        "after": _digest(after),
    }
    (slot / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    for old in sorted(p for p in folder.iterdir() if p.is_dir())[:-KEEP_SNAPSHOTS]:
        shutil.rmtree(old, ignore_errors=True)
    return slot


def apply_edits(root: Path, path: str, edits: Any) -> str:
    """Apply all edits or none. Anchors always refer to the file as it was before this call."""
    target = resolve_inside(root, path)
    if target.is_dir():
        raise HashlineError(f"is a folder: {path}")
    exists = target.exists()
    document = _load(target) if exists else _Document("", [], [])
    before = target.read_bytes() if exists else None
    changes = _plan(edits, document.lines)
    newline = document.newline
    ends_open = bool(document.endings) and document.endings[-1] == ""
    for start, end, new in reversed(changes):
        document.lines[start:end] = new
        document.endings[start:end] = [newline] * len(new)
    if document.endings:
        # Only the last line may lack a line ending, and only if the file was like that before.
        document.endings = [e or newline for e in document.endings]
        if ends_open:
            document.endings[-1] = ""
    after = document.render()
    if after == before:
        return f"no change: {path}"
    slot = _snapshot(root, target, before, after)
    try:
        _write_atomic(target, after)
    except OSError as exc:
        shutil.rmtree(slot, ignore_errors=True)
        raise HashlineError(f"cannot write {path}: {exc.strerror}") from None

    parts = [f"{'edited' if exists else 'created'} {path} ({len(changes)} change{'s' * (len(changes) != 1)})"]
    shift = budget = 0
    for start, end, new in changes:
        first, last = max(1, start + shift), min(len(document.lines), start + shift + len(new) + 1)
        shift += len(new) - (end - start)
        last = min(last, first + 19)
        budget += last - first + 1
        if budget <= 60 and first <= last:
            parts.append(_format(document.lines, first, last))
    return "\n...\n".join(parts) if len(parts) > 2 else "\n".join(parts)


def undo_last(root: Path, *, force: bool = False) -> str:
    """Revert the newest edit. Refuses if the file changed since, unless ``force`` is set."""
    folder = snapshots_dir(root)
    slots = sorted(p for p in folder.iterdir() if (p / "meta.json").is_file()) if folder.is_dir() else []
    if not slots:
        raise HashlineError("nothing to undo")
    slot = slots[-1]
    try:
        meta = json.loads((slot / "meta.json").read_text(encoding="utf-8"))
        target = resolve_inside(root, meta["path"])
    except (OSError, ValueError, KeyError):
        raise HashlineError(f"the snapshot {slot.name} is damaged") from None
    current = target.read_bytes() if target.is_file() else None
    if not force and (current is None or _digest(current) != meta["after"]):
        raise HashlineError(f"{meta['path']} changed after that edit; use --force to restore it anyway")
    if meta["created"]:
        target.unlink(missing_ok=True)
        done = f"removed {meta['path']} (it was created by that edit)"
    else:
        _write_atomic(target, (slot / "content").read_bytes())
        done = f"restored {meta['path']}"
    shutil.rmtree(slot, ignore_errors=True)
    return done
