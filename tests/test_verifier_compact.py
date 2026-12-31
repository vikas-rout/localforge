"""Innovations 2 and 3: short reports and stable error fingerprints."""

import re
import sys
import time

import pytest

from localforge.verifier import compact, detect_command, error_fingerprint, run_command, strip_ansi, verify


def noisy_log(seconds="1.23", line=42, folder="/home/a/work"):
    lines = [f"\x1b[32m  Compiling\x1b[0m crate-{i} v0.{i}" for i in range(500)]
    lines[120] = f"\x1b[31mE   TypeError: unsupported operand at {folder}/app/core.py:{line}: in add\x1b[0m"
    lines[300] = "error[E0308]: mismatched types"
    lines[301] = f"  --> src/lib.rs:{line}:9"
    lines[499] = f"==== 2 failed, 98 passed in {seconds}s ===="
    return "\n".join(lines)


def test_noisy_log_is_compacted():
    out = compact(noisy_log(), 60)
    text = "\n".join(out)
    assert len(noisy_log().splitlines()) == 500
    assert len(out) <= 60
    for needle in ("TypeError: unsupported operand", "error[E0308]", "--> src/lib.rs:42", "2 failed, 98 passed"):
        assert needle in text
    assert "\x1b" not in text
    assert re.match(r"\[\d+ low-signal lines omitted\]", out[0])


def test_thousands_of_errors_stay_within_the_limit():
    log = "\n".join(f"src/f{i}.py:1:1: error: bad thing {i}" for i in range(5000)) + "\n5000 errors"
    out = compact(log, 60)
    assert len(out) <= 60 and "5000 errors" in out[-1]


def test_short_and_successful_output():
    assert compact("a\n\nb", 60) == ["a", "b"]
    assert len(compact("\n".join(map(str, range(500))), 60, success=True)) <= 12


def test_fingerprint_ignores_noise_but_not_the_error():
    base = error_fingerprint(noisy_log())
    assert re.fullmatch(r"[0-9a-f]{40}", base)
    assert base == error_fingerprint(noisy_log())
    assert base == error_fingerprint(noisy_log("9.87", 57, "/tmp/other/place"))
    assert base != error_fingerprint(noisy_log().replace("TypeError", "ValueError"))
    assert error_fingerprint("AssertionError: 3 != 4") != error_fingerprint("AssertionError: 3 != 5")


def test_ansi_and_progress_bars():
    assert strip_ansi("\x1b]0;title\x07\x1b[1;31mred\x1b[0m") == "red"
    assert compact("10%\r50%\r100% done\nok", 60) == ["100% done", "ok"]


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"tests/test_a.py": ""}, "pytest"),
        ({"pyproject.toml": "[tool.pytest.ini_options]"}, "pytest"),
        ({"Cargo.toml": ""}, "cargo check"),
        ({"package.json": '{"scripts": {"test": "vitest run"}}'}, "npm test"),
        ({"package.json": '{"scripts": {"test": "echo no test specified"}}', "tsconfig.json": "{}"}, "tsc --noEmit"),
        ({"package.json": "broken", "tsconfig.json": "{}"}, "tsc --noEmit"),
        ({"project.godot": ""}, "godot --headless"),
        ({"main.py": ""}, "ruff check"),
    ],
)
def test_detection(project, files, expected):
    assert expected in " ".join(detect_command(project(files)))


def test_nothing_to_detect(project):
    assert detect_command(project({"readme.txt": ""})) is None
    assert verify(project({}), None).startswith("error: no build")


def test_real_failure_and_success(project):
    root = project({"tests/test_a.py": "def test_a():\n    assert 1 == 2\n"})
    first, second = verify(root), verify(root)
    assert first.startswith("status: FAIL exit=1")
    assert len(first.splitlines()) <= 60 and "assert 1 == 2" in first
    mark = re.search(r"error_fingerprint: ([0-9a-f]{40})", first).group(1)
    assert mark in second
    project({"tests/test_a.py": "def test_a():\n    assert True\n"})
    passed = verify(root)
    assert passed.startswith("status: PASS") and "error_fingerprint" not in passed


def test_timeout_kills_the_whole_tree(project):
    child = "import subprocess, sys; subprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])"
    started = time.monotonic()
    result = run_command([sys.executable, "-c", child], project({}), 1)
    assert time.monotonic() - started < 20
    assert result.exit_code is None and "timed out after 1 s" in result.output
    assert result.render().startswith("status: TIMEOUT (FAIL)")


def test_missing_tool_and_shell_command(project):
    root = project({})
    assert "not installed" in run_command(["localforge-no-such-tool"], root, 5).output
    assert "hello" in verify(root, "echo hello")
    assert "status: FAIL exit=3" in verify(root, "exit 3")
