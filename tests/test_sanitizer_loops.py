"""Reasoning extraction, tool-call repair and loop hints."""

import json

import httpx
import pytest

from localforge.cli import running_router
from localforge.sanitizer import (
    StreamSanitizer,
    ThinkSplitter,
    inject_loop_hint,
    repair_json,
    repeated_failures,
    sanitize_message,
    split_think,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("<think>why</think>\n\nanswer", ("why", "answer")),
        ("  \n<think>\nwhy\n</think>answer", ("why", "answer")),
        ("plain answer", ("", "plain answer")),
        ("use the `<think>` tag</think>", ("", "use the `<think>` tag</think>")),
        ("<think>cut off", ("cut off", "")),
        ("<think></think>answer", ("", "answer")),
        ("<thinking>is not the tag", ("", "<thinking>is not the tag")),
        ("  indented", ("", "  indented")),
        ("", ("", "")),
    ],
)
@pytest.mark.parametrize("size", [1, 3, 1000])
def test_think_splitting_for_any_chunk_size(text, expected, size):
    splitter = ThinkSplitter()
    parts = [splitter.feed(text[i : i + size]) for i in range(0, len(text), size)] + [splitter.flush()]
    joined = "".join(p[0] for p in parts), "".join(p[1] for p in parts)
    assert (joined[0].strip(), joined[1]) == expected
    assert split_think(text) == expected


@pytest.mark.parametrize(
    ("broken", "value"),
    [
        ('{"a": 1,}', {"a": 1}),
        ('{"a": [1, 2, ], "b": {"c": 3,\n},}', {"a": [1, 2], "b": {"c": 3}}),
        ('{"code": "x = [1,]\\n\\",}\\"",}', {"code": 'x = [1,]\n",}"'}),
        ("", {}),
        ('{"ok": true}', {"ok": True}),
    ],
)
def test_trailing_commas(broken, value):
    assert json.loads(repair_json(broken)) == value


def test_truncated_json_is_not_completed():
    cut = '{"path": "a.py", "text": "half a fi'
    assert repair_json(cut) == cut


def test_complete_message():
    call = {"id": "1", "type": "function", "function": {"name": "ast_map", "arguments": '{"path": ".",}'}}
    message = sanitize_message({"role": "assistant", "content": "<think>x</think>y", "tool_calls": [call]})
    assert (message["content"], message["reasoning_content"]) == ("y", "x")
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == {"path": "."}
    empty = sanitize_message({"content": None, "reasoning": "r"})
    assert empty == {"content": None, "reasoning_content": "r"}


def test_streamed_tool_calls_are_repaired_per_call():
    def chunk(delta, finish=None):
        return {"id": "c", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

    def call(index, arguments, **extra):
        return {"tool_calls": [{"index": index, **extra, "function": {"arguments": arguments}}]}

    cleaner = StreamSanitizer()
    incoming = [
        chunk({"tool_calls": [{"index": 0, "id": "a", "function": {"name": "one", "arguments": ""}}]}),
        chunk(call(0, '{"x": [1,')),
        chunk(call(1, '{"y"', id="b")),
        chunk(call(0, "],}")),
        chunk(call(1, ": 2}")),
        chunk({}, "tool_calls"),
    ]
    out = [item for c in incoming for item in cleaner.feed(c)] + cleaner.flush()
    joined = {0: "", 1: ""}
    for item in out:
        for part in item["choices"][0]["delta"].get("tool_calls", []):
            joined[part["index"]] += part["function"].get("arguments", "")
    assert {k: json.loads(v) for k, v in joined.items()} == {0: {"x": [1]}, 1: {"y": 2}}
    assert out[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_usage_chunk_passes_through():
    usage = {"id": "c", "choices": [], "usage": {"completion_tokens": 3}}
    assert StreamSanitizer().feed(usage) == [usage]


def turn(result, name="verify_build", arguments="{}", call_id="1"):
    call = {"id": call_id, "function": {"name": name, "arguments": arguments}}
    return [{"role": "assistant", "tool_calls": [call]}, {"role": "tool", "tool_call_id": call_id, "content": result}]


FAIL = "status: FAIL exit=1\nerror_fingerprint: " + "a" * 40


def test_hint_after_two_identical_failures():
    assert inject_loop_hint(turn(FAIL)) == turn(FAIL)
    messages = turn(FAIL) * 2
    hinted = inject_loop_hint(messages)
    assert "2 times in a row" in hinted[-1]["content"]
    assert messages[-1]["content"] == FAIL, "the caller's messages must not change"
    assert "[localforge]" not in hinted[1]["content"]


def test_same_fingerprint_counts_even_with_edits_between():
    edit = turn("edited a.py (1 change)", "hashline_edit", '{"path": "a.py"}', "2")
    assert repeated_failures([*turn(FAIL + "\ntime=1s"), *edit, *turn(FAIL + "\ntime=2s")]) == 2


@pytest.mark.parametrize(
    "messages",
    [
        [*turn(FAIL), *turn(FAIL.replace("a" * 40, "b" * 40))],
        [*turn(FAIL), *turn("status: PASS exit=0"), *turn(FAIL)],
        turn("status: PASS exit=0\n12 passed") * 3,
        [*(turn(FAIL) * 2), {"role": "user", "content": "try again"}],
        [{"role": "user", "content": "error: hi"}],
    ],
    ids=["other failure", "passed in between", "success", "user turn", "no tools"],
)
def test_no_hint(messages):
    assert inject_loop_hint(messages) == messages


async def test_router_applies_hint_and_repair(cfg, launcher, blackwell):
    seen = []

    def configure(backend):
        backend.requests = seen
        call = {"id": "1", "type": "function", "function": {"name": "ast_map", "arguments": '{"path": ".",}'}}
        backend.message = {"role": "assistant", "content": "<think>t</think>", "tool_calls": [call]}

    launcher.configure = configure
    async with running_router(cfg, launcher, blackwell):
        async with httpx.AsyncClient(base_url=cfg.router_url, timeout=30, trust_env=False) as http:
            body = {"model": "builder", "messages": [{"role": "user", "content": "go"}, *(turn(FAIL) * 2)]}
            message = (await http.post("/v1/chat/completions", json=body)).json()["choices"][0]["message"]
    assert "[localforge]" in seen[0]["messages"][-1]["content"]
    assert message["reasoning_content"] == "t"
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == {"path": "."}
