"""Output clean-up: reasoning extraction, tool-call JSON repair and repeated-failure detection."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

OPEN_TAG = "<think>"
CLOSE_TAG = "</think>"

LOOP_HINT = (
    "\n\n[localforge] This is the same failure {count} times in a row. Do not repeat the call. "
    "Re-read the relevant code, state a different root cause, then try another approach."
)

_FAILURE = re.compile(
    r"error_fingerprint|\bstatus: fail|\berror\b\s*[:\[(]|\bTraceback\b|\b\w*(?:Error|Exception):"
    r"|\bhash mismatch\b|\bcommand not found\b|\bNo such file\b",
    re.IGNORECASE,
)
_FINGERPRINT = re.compile(r"error_fingerprint\W+([0-9a-f]{8,40})")


class ThinkSplitter:
    """Splits a stream into reasoning and content.

    Only a ``<think>`` block at the very start of a message is reasoning. The same text further
    down (in code about chat templates, say) is left alone.
    """

    def __init__(self) -> None:
        self._state = "start"
        self._buffer = ""

    def feed(self, text: str) -> tuple[str, str]:
        """Returns ``(reasoning, content)`` that is safe to emit now."""
        if self._state == "content":
            return "", text
        self._buffer += text
        if self._state == "start":
            stripped = self._buffer.lstrip()
            if stripped.startswith(OPEN_TAG):
                self._state = "think"
                self._buffer = stripped[len(OPEN_TAG) :]
            elif OPEN_TAG.startswith(stripped):  # could still become the tag
                return "", ""
            else:
                self._state = "content"
                content, self._buffer = self._buffer, ""
                return "", content
        if self._state == "after":
            content, self._buffer = self._buffer, ""
            return "", self._after(content)
        end = self._buffer.find(CLOSE_TAG)
        if end >= 0:
            reasoning, content = self._buffer[:end], self._buffer[end + len(CLOSE_TAG) :]
            self._state, self._buffer = "after", ""
            return reasoning, self._after(content)
        keep = next((n for n in range(len(CLOSE_TAG) - 1, 0, -1) if self._buffer.endswith(CLOSE_TAG[:n])), 0)
        cut = len(self._buffer) - keep
        reasoning, self._buffer = self._buffer[:cut], self._buffer[cut:]
        return reasoning, ""

    def _after(self, content: str) -> str:
        """Drop the blank lines between the reasoning block and the answer."""
        content = content.lstrip()
        if content:
            self._state = "content"
        return content

    def flush(self) -> tuple[str, str]:
        rest, self._buffer = self._buffer, ""
        return (rest, "") if self._state == "think" else ("", rest)


def split_think(text: str) -> tuple[str, str]:
    splitter = ThinkSplitter()
    first, last = splitter.feed(text), splitter.flush()
    return (first[0] + last[0]).strip(), first[1] + last[1]


def _drop_trailing_commas(text: str) -> str:
    out: list[str] = []
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "}]":
            index = len(out) - 1
            while index >= 0 and out[index].isspace():
                index -= 1
            if index >= 0 and out[index] == ",":
                del out[index]
        out.append(char)
    return "".join(out)


def repair_json(text: str) -> str:
    """Return valid JSON when only trailing commas were wrong, else the text unchanged.

    Unclosed brackets are deliberately not completed: they mean the output was cut off, and a
    completed call could write half a file.
    """
    candidate = text.strip() or "{}"
    try:
        json.loads(candidate)
        return candidate
    except ValueError:
        pass
    fixed = _drop_trailing_commas(candidate)
    try:
        json.loads(fixed)
        return fixed
    except ValueError:
        return text


def _repair_calls(calls: Any) -> None:
    for call in calls if isinstance(calls, list) else []:
        function = call.get("function") if isinstance(call, dict) else None
        if isinstance(function, dict) and isinstance(function.get("arguments"), str):
            function["arguments"] = repair_json(function["arguments"])


def _normalise_reasoning(part: dict[str, Any]) -> None:
    if "reasoning" in part and "reasoning_content" not in part:
        part["reasoning_content"] = part.pop("reasoning")


def sanitize_message(message: dict[str, Any]) -> dict[str, Any]:
    """Clean a complete (non-streaming) assistant message in place."""
    _normalise_reasoning(message)
    if isinstance(message.get("content"), str):
        reasoning, content = split_think(message["content"])
        if reasoning:
            message["reasoning_content"] = (message.get("reasoning_content") or "") + reasoning
        message["content"] = content
    _repair_calls(message.get("tool_calls"))
    return message


class StreamSanitizer:
    """Cleans the chunks of one streamed completion.

    Tool-call arguments are held back until the call is complete, because JSON can only be
    repaired as a whole. Everything else passes straight through.
    """

    def __init__(self) -> None:
        self._splitters: dict[int, ThinkSplitter] = {}
        self._arguments: dict[int, dict[int, str]] = {}
        self._last: dict[str, Any] = {}

    def feed(self, chunk: dict[str, Any]) -> list[dict[str, Any]]:
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            return [chunk]
        self._last = {k: v for k, v in chunk.items() if k not in ("choices", "usage")}
        extra: list[dict[str, Any]] = []
        for choice in choices:
            index = choice.get("index", 0)
            delta = choice.get("delta")
            if isinstance(delta, dict):
                self._feed_delta(index, delta)
            if choice.get("finish_reason"):
                extra += self._drain(index)
        return [*extra, chunk]

    def flush(self) -> list[dict[str, Any]]:
        """Whatever is left when the stream ends without a finish_reason."""
        indexes = sorted(set(self._splitters) | set(self._arguments))
        return [chunk for index in indexes for chunk in self._drain(index)]

    def _feed_delta(self, index: int, delta: dict[str, Any]) -> None:
        _normalise_reasoning(delta)
        if isinstance(delta.get("content"), str):
            splitter = self._splitters.setdefault(index, ThinkSplitter())
            reasoning, content = splitter.feed(delta["content"])
            delta["content"] = content
            if reasoning:
                delta["reasoning_content"] = (delta.get("reasoning_content") or "") + reasoning
        for call in delta.get("tool_calls") or []:
            function = call.get("function") or {}
            if isinstance(function.get("arguments"), str):
                held = self._arguments.setdefault(index, {})
                slot = call.get("index", 0)
                held[slot] = held.get(slot, "") + function["arguments"]
                function["arguments"] = ""

    def _drain(self, index: int) -> list[dict[str, Any]]:
        deltas: list[dict[str, Any]] = []
        splitter = self._splitters.pop(index, None)
        reasoning, content = splitter.flush() if splitter else ("", "")
        if reasoning:
            deltas.append({"reasoning_content": reasoning})
        if content:
            deltas.append({"content": content})
        calls = self._arguments.pop(index, {})
        if calls:
            deltas.append(
                {
                    "tool_calls": [
                        {"index": slot, "function": {"arguments": repair_json(text)}}
                        for slot, text in sorted(calls.items())
                    ]
                }
            )
        return [{**self._last, "choices": [{"index": index, "delta": d, "finish_reason": None}]} for d in deltas]


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


def repeated_failures(messages: list[dict[str, Any]]) -> int:
    """How many times in a row the newest tool failure has happened (0 if it is not a failure).

    Two failures are the same when their error fingerprint matches, or else when the call and its
    result are identical. Other tools used in between (reads, edits) do not break the streak.
    """
    calls: dict[str, tuple[str, str]] = {}
    results: list[tuple[str, str | None]] = []
    for message in messages:
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            calls[str(call.get("id"))] = (str(function.get("name")), str(function.get("arguments")))
        if message.get("role") == "tool":
            name, arguments = calls.get(str(message.get("tool_call_id")), (str(message.get("name")), ""))
            text = _text(message.get("content")).split("\n\n[localforge]", 1)[0]
            key = None
            if _FAILURE.search(text):
                mark = _FINGERPRINT.search(text)
                key = mark.group(1) if mark else hashlib.sha1(f"{arguments}\0{text}".encode()).hexdigest()
            results.append((name, key))
    if not results or messages[-1].get("role") != "tool" or results[-1][1] is None:
        return 0
    tool, wanted = results[-1]
    count = 0
    for name, key in reversed(results):
        if name != tool:
            continue
        if key != wanted:
            break
        count += 1
    return count


def inject_loop_hint(messages: list[dict[str, Any]], threshold: int = 2) -> list[dict[str, Any]]:
    """Append a hint to the newest tool result once the same failure has repeated.

    The hint goes into the tool result, since many chat templates reject a system message that is
    not the first message.
    """
    count = repeated_failures(messages)
    if count < threshold:
        return messages
    last = dict(messages[-1])
    hint = LOOP_HINT.format(count=count)
    if isinstance(last.get("content"), list):
        last["content"] = [*last["content"], {"type": "text", "text": hint}]
    else:
        last["content"] = _text(last.get("content")) + hint
    return [*messages[:-1], last]
