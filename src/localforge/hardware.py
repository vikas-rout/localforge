"""Multi-vendor GPU and memory probe, plus the free-VRAM budget calculator. Never raises."""

from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, Literal

import psutil

from .paths import child_env

Vendor = Literal["nvidia", "amd", "apple", "intel", "vulkan", "cpu"]
Runner = Callable[[list[str]], str | None]

MIB = 1024 * 1024
HEADROOM_MIB = 768
_PCI_VENDORS: dict[int, Vendor] = {0x10DE: "nvidia", 0x1002: "amd", 0x8086: "intel"}


@dataclass(frozen=True)
class HardwareProfile:
    vendor: Vendor = "cpu"
    name: str = "CPU only"
    gpu_available: bool = False
    gpu_index: int = 0
    total_mib: int = 0
    used_mib: int = 0
    free_mib: int = 0
    compute_cap: float = 0.0
    unified_memory: bool = False
    ram_mib: int = 0

    @property
    def is_blackwell(self) -> bool:
        return self.vendor == "nvidia" and self.compute_cap >= 12.0

    @property
    def memory_known(self) -> bool:
        return self.total_mib > 0

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "is_blackwell": self.is_blackwell}


@dataclass(frozen=True)
class Budget:
    max_context: int
    vram_reserve_mib: int
    basalt_kv: Literal["int8", "nvfp4"]
    tier: Literal["high", "standard", "compact", "minimal"]


def run_tool(argv: list[str]) -> str | None:
    """Run a probe command. Returns its stdout, or None if it is missing, fails or hangs."""
    exe = shutil.which(argv[0])
    if not exe:
        return None
    try:
        done = subprocess.run(
            [exe, *argv[1:]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            env=child_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def _number(text: Any) -> float:
    match = re.search(r"\d+(?:\.\d+)?", str(text))
    return float(match.group()) if match else 0.0


def _probe_nvidia(run: Runner, ram: int) -> HardwareProfile | None:
    query = "--query-gpu=name,memory.total,memory.used,memory.free,compute_cap"
    out = run(["nvidia-smi", query, "--format=csv,noheader,nounits"])
    cards: list[HardwareProfile] = []
    for index, line in enumerate(row for row in (out or "").splitlines() if row.strip()):
        # Split from the right: a product name could contain a comma.
        fields = [f.strip() for f in line.rsplit(",", 4)]
        if len(fields) != 5 or not _number(fields[1]):
            continue
        total, used, free = (int(_number(f)) for f in fields[1:4])
        cards.append(
            HardwareProfile("nvidia", fields[0], True, index, total, used, free, _number(fields[4]), ram_mib=ram)
        )
    return max(cards, key=lambda c: c.total_mib, default=None)


def _probe_amd(run: Runner, ram: int) -> HardwareProfile | None:
    out = run(["rocm-smi", "--showproductname", "--showmeminfo", "vram", "--json"])
    try:
        # rocm-smi may print warnings before the JSON document.
        data = json.loads(out[out.index("{") :]) if out else {}
    except ValueError:
        return None
    cards: list[HardwareProfile] = []
    for key, info in data.items():
        if not key.lower().startswith("card") or not isinstance(info, dict):
            continue
        fields = {k.lower(): v for k, v in info.items()}
        total = int(_number(fields.get("vram total memory (b)", 0)) / MIB)
        used = int(_number(fields.get("vram total used memory (b)", 0)) / MIB)
        if total:
            name = str(fields.get("card series") or fields.get("card model") or "AMD GPU")
            index = int(_number(key))
            cards.append(HardwareProfile("amd", name, True, index, total, used, max(total - used, 0), ram_mib=ram))
    return max(cards, key=lambda c: c.total_mib, default=None)


def _probe_apple(run: Runner, system: str, machine: str) -> HardwareProfile | None:
    if system != "Darwin" or machine != "arm64":
        return None
    ram = int(_number(run(["sysctl", "-n", "hw.memsize"]) or 0) / MIB)
    if not ram:
        return None
    budget = int(ram * 0.75)
    return HardwareProfile("apple", "Apple Silicon", True, 0, budget, 0, budget, unified_memory=True, ram_mib=ram)


def _probe_generic(run: Runner, ram: int) -> HardwareProfile | None:
    out = run(["vulkaninfo", "--summary"]) or ""
    found: list[tuple[int, HardwareProfile]] = []
    for block in re.split(r"(?m)^GPU\d+:\s*$", out)[1:]:
        fields = dict(re.findall(r"(?m)^\s*(\w+)\s*=\s*(.+?)\s*$", block))
        kind = fields.get("deviceType", "")
        if "CPU" in kind:  # software rasteriser
            continue
        try:
            vendor = _PCI_VENDORS.get(int(fields.get("vendorID", "0"), 16), "vulkan")
        except ValueError:
            vendor = "vulkan"
        profile = HardwareProfile(vendor, fields.get("deviceName", "Vulkan GPU"), True, len(found), ram_mib=ram)
        found.append((0 if "DISCRETE" in kind else 1, profile))
    if found:
        return min(found, key=lambda item: item[0])[1]
    for line in (run(["sycl-ls"]) or "").splitlines():
        if ":gpu" in line.lower():
            name = line.split("]", 1)[-1].strip() or "SYCL GPU"
            return HardwareProfile("intel", name, True, ram_mib=ram)
    return None


def probe(
    run: Runner = run_tool,
    *,
    system: str | None = None,
    machine: str | None = None,
    ram_mib: int | None = None,
    vram_total_mib: int | None = None,
) -> HardwareProfile:
    """Detect the best device. The keyword arguments replace the real machine in tests."""
    ram = ram_mib if ram_mib is not None else psutil.virtual_memory().total // MIB
    system = system or platform.system()
    machine = machine or platform.machine()
    profile = (
        _probe_nvidia(run, ram)
        or _probe_amd(run, ram)
        or _probe_apple(run, system, machine)
        or _probe_generic(run, ram)
        or HardwareProfile(ram_mib=ram)
    )
    if vram_total_mib and profile.gpu_available and not profile.memory_known:
        profile = HardwareProfile(
            **{**asdict(profile), "total_mib": vram_total_mib, "free_mib": vram_total_mib}
        )
    return profile


def compute_budget(
    hw: HardwareProfile, *, is_moe: bool = False, ceiling: int = 131072, min_reserve_mib: int = 1024
) -> Budget:
    """Scale context, KV precision and the VRAM reserve to the memory that is free right now."""
    free = hw.free_mib
    if free >= 18000:
        cap, kv, tier = 131072, "int8", "high"
    elif free >= 10000:
        cap, kv, tier = (131072 if is_moe else 65536), "int8", "standard"
    elif free >= 6500:
        cap, kv, tier = (65536 if is_moe else 32768), "nvfp4", "compact"
    else:
        cap, kv, tier = 16384, "nvfp4", "minimal"
    # Basalt keeps this much free on top of what other programs already use. Adding their use here
    # would count it twice and push model weights out of VRAM.
    discrete = hw.gpu_available and not hw.unified_memory
    reserve = max(min_reserve_mib, HEADROOM_MIB) if discrete else min_reserve_mib
    return Budget(min(cap, ceiling), reserve, kv, tier)


def recommend_preset(hw: HardwareProfile) -> str:
    """Name of the file in ``presets/`` (without extension) that fits this machine."""
    if hw.vendor == "apple":
        if hw.ram_mib < 12000:
            return "macbook-neo"
        return "mac-mini" if hw.ram_mib < 24000 else "apple-silicon"
    if hw.total_mib >= 22000:
        return "24gb-universal"
    if hw.total_mib >= 14500:
        return "16gb-blackwell" if hw.is_blackwell else "16gb-universal"
    if hw.total_mib >= 11000:
        return "12gb-universal"
    return "8gb-universal"
