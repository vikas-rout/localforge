"""Innovation 5: detection and budgets for every kind of hardware."""

import json
import sys

import pytest
from conftest import VULKAN_INTEL, amd, nvidia, profile

from localforge import cli
from localforge.config import ConfigError, load_config
from localforge.hardware import HardwareProfile, compute_budget, recommend_preset, run_tool
from localforge.paths import presets_dir


def apple(gigabytes):
    return {"sysctl": str(gigabytes * 1024**3)}


APPLE = apple(32)


@pytest.mark.parametrize(
    ("tools", "where", "vendor", "blackwell", "preset", "dense", "moe", "kv"),
    [
        (nvidia(8192, 700, 8.6), {}, "nvidia", False, "8gb-universal", 32768, 65536, "nvfp4"),
        (nvidia(12288, 500, 8.9), {}, "nvidia", False, "12gb-universal", 65536, 131072, "int8"),
        (nvidia(16311, 900, 12.0), {}, "nvidia", True, "16gb-blackwell", 65536, 131072, "int8"),
        (nvidia(16376, 900, 8.9), {}, "nvidia", False, "16gb-universal", 65536, 131072, "int8"),
        (nvidia(24564, 1000, 8.9), {}, "nvidia", False, "24gb-universal", 131072, 131072, "int8"),
        (amd(16368, 400), {}, "amd", False, "16gb-universal", 65536, 131072, "int8"),
        (APPLE, {"system": "Darwin", "machine": "arm64"}, "apple", False, "apple-silicon", 131072, 131072, "int8"),
        (apple(16), {"system": "Darwin", "machine": "arm64"}, "apple", False, "mac-mini", 65536, 131072, "int8"),
        (apple(8), {"system": "Darwin", "machine": "arm64"}, "apple", False, "macbook-neo", 16384, 16384, "nvfp4"),
        ({"vulkaninfo": VULKAN_INTEL}, {}, "intel", False, "8gb-universal", 16384, 16384, "nvfp4"),
        ({}, {}, "cpu", False, "8gb-universal", 16384, 16384, "nvfp4"),
    ],
    ids=["8gb", "12gb", "16gb-blackwell", "16gb", "24gb", "amd", "apple", "mac-mini", "macbook-neo", "intel", "cpu"],
)
def test_tiers(tools, where, vendor, blackwell, preset, dense, moe, kv):
    hw = profile(tools, **where)
    assert (hw.vendor, hw.is_blackwell) == (vendor, blackwell)
    assert hw.gpu_available is (vendor != "cpu")
    assert recommend_preset(hw) == preset
    assert compute_budget(hw).max_context == dense
    assert compute_budget(hw, is_moe=True).max_context == moe
    assert compute_budget(hw).basalt_kv == kv


@pytest.mark.parametrize(
    ("free", "dense", "moe"),
    [(18000, 131072, 131072), (17999, 65536, 131072), (10000, 65536, 131072), (9999, 32768, 65536),
     (6500, 32768, 65536), (6499, 16384, 16384), (0, 16384, 16384)],
)  # fmt: skip
def test_tier_boundaries(free, dense, moe):
    hw = HardwareProfile("nvidia", "Test GPU", True, 0, 24576, 24576 - free, free)
    assert compute_budget(hw).max_context == dense
    assert compute_budget(hw, is_moe=True).max_context == moe


def test_busy_vram_steps_down_and_is_not_counted_twice():
    idle, busy = profile(nvidia(16384, 500, 12.0)), profile(nvidia(16384, 9000, 12.0))
    assert compute_budget(idle).max_context == 65536
    assert compute_budget(busy).max_context == 32768
    assert compute_budget(idle).vram_reserve_mib == compute_budget(busy).vram_reserve_mib == 1024
    assert compute_budget(idle, min_reserve_mib=4096).vram_reserve_mib == 4096


def test_model_ceiling_is_never_exceeded():
    assert compute_budget(profile(nvidia(24564, 0, 12.0)), ceiling=40960).max_context == 40960


def test_apple_uses_three_quarters_of_unified_memory():
    hw = profile(APPLE, system="Darwin", machine="arm64")
    assert (hw.total_mib, hw.unified_memory) == (24576, True)
    assert compute_budget(hw, min_reserve_mib=2048).vram_reserve_mib == 2048


def test_largest_of_several_cards_wins():
    rows = nvidia(8192, 0, 8.6)["nvidia-smi"] + nvidia(24564, 0, 12.0)["nvidia-smi"]
    hw = profile({"nvidia-smi": rows})
    assert (hw.gpu_index, hw.total_mib) == (1, 24564)


@pytest.mark.parametrize(
    "garbage", ["", "No devices were found", "a, b, c, d, e", "Test GPU, [N/A], [N/A], [N/A], [N/A]"]
)
def test_broken_driver_output_falls_back_to_cpu(garbage):
    assert profile({"nvidia-smi": garbage, "rocm-smi": "{broken", "vulkaninfo": garbage}).vendor == "cpu"


def test_unknown_memory_can_be_configured():
    hw = profile({"vulkaninfo": VULKAN_INTEL}, vram_total_mib=16384)
    assert (hw.name, hw.free_mib, compute_budget(hw).max_context) == ("Test Intel GPU", 16384, 65536)


def test_missing_and_failing_tools_return_none():
    assert run_tool(["localforge-no-such-tool"]) is None
    assert run_tool([sys.executable, "-c", "raise SystemExit(3)"]) is None


def test_doctor_without_a_gpu(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("localforge.hardware.run_tool", lambda argv: None)
    monkeypatch.setattr("localforge.hardware.probe.__defaults__", (lambda argv: None,))
    monkeypatch.setattr("localforge.hardware.platform.system", lambda: "Linux")
    assert cli.main(["doctor"]) == 0
    assert "CPU only [cpu]" in capsys.readouterr().out
    assert cli.main(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["recommended_preset"] == "8gb-universal"


def test_doctor_writes_a_config_once(tmp_path, capsys):
    target = tmp_path / "new" / "localforge.yaml"
    assert cli.main(["doctor", "--write-config", str(target), "--preset", "12gb-universal"]) == 0
    assert load_config(target).models.builder.max_context == 65536
    target.write_text("server: {port: 9000}", encoding="utf-8")
    assert cli.main(["doctor", "--write-config", str(target)]) == 0
    assert load_config(target).server.port == 9000
    assert cli.main(["doctor", "--write-config", str(tmp_path / "x.yaml"), "--preset", "nope"]) == 1


def test_presets_and_example_are_valid(tmp_path):
    files = [*presets_dir().glob("*.yaml"), presets_dir().parent / "localforge.example.yaml"]
    assert len(files) == 9
    for path in files:
        assert "~" not in load_config(path).models.planner.path


def test_config_errors_are_readable(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "bad.yaml"
    for text in ("server: {prot: 1}", "server: [", "- a", "server: 5"):
        bad.write_text(text, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(bad)
    assert cli.main(["doctor", "--config", str(bad)]) == 1
    assert "error: invalid config" in capsys.readouterr().err
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALFORGE_PORT", "9123")
    assert load_config().server.port == 9123
