"""Find, judge and download models from Hugging Face. Downloads resume, and are checked before use."""

from __future__ import annotations

import hashlib
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx

from . import __version__
from .config import ROLES, Config, model_name
from .hardware import HardwareProfile, recommend_preset

HUB = "https://huggingface.co"
GIB = 1024**3
MIB = 1024**2
SPARE_DISK = 2 * GIB
# Context, work buffers and a drafter, on top of the weights.
WORK_MEMORY_GB = 1.5
# What the desktop and its programs usually take from a card that also drives the screen.
DESKTOP_MIB = 1200

Fit = Literal["good", "slow", "too-big", "unsupported"]

_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")
_PART = re.compile(r"-(\d{5})-of-(\d{5})(?=\.gguf$)", re.I)
# Files that only work beside a main model.
_HELPER = re.compile(r"(^|[/_-])(mmproj|mtp|dflash|dspark|imatrix|assistant)[-_/.]", re.I)
# These need an engine newer than the released one.
_NEEDS_NEWER_ENGINE = re.compile(r"(-STQDrafter|bpw-(?!24GB)[\w-]+GB-v4)\.basalt$", re.I)


class HubError(Exception):
    """The message is safe to show to users."""


# Best first. ``memory_gb`` is what the model needs to answer at full speed.
CATALOG: list[dict[str, Any]] = [
    {
        "repo": "florian862-art/Muse-Glimmer-1.5-30B-STQ-Basalt",
        "file": "Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt",
        "size": 14878690804,
        "memory_gb": 13.5,
        "about": "Strongest coding agent for a 16 GB card. Fits completely on the card.",
        "settings": {
            "engine": "basalt", "is_moe": False,
            "temperature": 1.0, "reasoning_effort": "medium", "max_context": 131072,
        },
    },
    {
        "repo": "unsloth/Muse-Glimmer-1.5-30B-GGUF",
        "file": "Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf",
        "size": 15686273120,
        "memory_gb": 17.0,
        "about": "Strongest coding agent for 24 GB cards and Macs with 32 GB or more.",
        "settings": {
            "engine": "llama-server", "is_moe": False,
            "temperature": 1.0, "reasoning_effort": "medium", "max_context": 131072,
        },
    },
    {
        "repo": "florian862-art/Qwen4-35B-A3B-STQ-Basalt",
        "file": "Qwen4-35B-A3B-STQ-3.000bpw-16GB.basalt",
        "size": 28511192485,
        "memory_gb": 14.2,
        "about": "Fast all-rounder. Scores lower on coding than Muse Glimmer.",
        "settings": {"engine": "basalt", "is_moe": True, "temperature": 1.0, "max_context": 131072},
    },
    {
        "repo": "unsloth/Muse-Glimmer-1.5-30B-GGUF",
        "file": "Muse-Glimmer-1.5-30B-UD-IQ3_XXS.gguf",
        "size": 13124419872,
        "memory_gb": 14.5,
        "about": "Strong coding agent, compressed for 16 GB cards of any brand.",
        "settings": {
            "engine": "llama-server", "is_moe": False,
            "temperature": 1.0, "reasoning_effort": "medium", "max_context": 65536,
        },
    },
    {
        "repo": "ornith-ai/Ornith-1.5-9B-GGUF",
        "file": "Ornith-1.5-9B-Q4_K_M.gguf",
        "size": 5780090816,
        "memory_gb": 7.5,
        "about": "Small coding agent for a Mac mini with 16 GB or a card with 8 to 12 GB.",
        "settings": {"engine": "llama-server", "is_moe": False, "temperature": 0.6, "max_context": 65536},
    },
    {
        "repo": "unsloth/Qwen3.5-4B-GGUF",
        "file": "Qwen3.5-4B-Q4_K_M.gguf",
        "size": 2740937888,
        "memory_gb": 3.9,
        "about": "Light model for a MacBook Neo or a computer with 8 GB. Good for small edits.",
        "settings": {"engine": "llama-server", "is_moe": False, "temperature": 0.6, "max_context": 16384},
    },
]


def memory_need_gb(name: str, size: int) -> float:
    """Rough memory need of a model file. Qwen4 files hold a 10.7 GB table that stays on the disk."""
    weights = size / GIB - (10.7 if re.search(r"qwen4-35b", name, re.I) and size > 14 * GIB else 0)
    return round(weights + WORK_MEMORY_GB, 1)


def judge(need_gb: float, name: str, hw: HardwareProfile) -> Fit:
    if name.lower().endswith(".basalt") and not hw.is_blackwell:
        return "unsupported"
    if _NEEDS_NEWER_ENGINE.search(name):
        return "unsupported"
    if hw.unified_memory:
        fast, slow = hw.total_mib, hw.total_mib
    elif hw.gpu_available and hw.memory_known:
        fast = hw.total_mib - DESKTOP_MIB
        slow = fast + hw.ram_mib // 2
    else:
        fast, slow = 0, hw.ram_mib // 2
    need = need_gb * 1024
    return "good" if need <= fast else "slow" if need <= slow else "too-big"


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(30, connect=15),
        follow_redirects=True,
        headers={"User-Agent": f"LocalForge/{__version__}"},
    )


def _get(path: str, **params: Any) -> Any:
    try:
        with _client() as client:
            reply = client.get(f"{HUB}{path}", params=params)
    except httpx.HTTPError as exc:
        raise HubError("Hugging Face could not be reached. Check your internet connection.") from exc
    if reply.status_code in (401, 403):
        raise HubError("This model is private, needs a licence to be accepted on Hugging Face, or does not exist.")
    if reply.status_code == 404:
        raise HubError("This model was not found on Hugging Face.")
    if reply.status_code == 429:
        raise HubError("Hugging Face is limiting requests. Try again in a minute.")
    if reply.status_code >= 400:
        raise HubError(f"Hugging Face answered with error {reply.status_code}. Try again later.")
    try:
        return reply.json()
    except ValueError as exc:
        raise HubError("Hugging Face gave an unreadable answer. Try again later.") from exc


def check_repo(repo: str) -> str:
    repo = re.sub(r"^https?://(www\.)?huggingface\.co/", "", repo.strip()).strip("/")
    repo = "/".join(repo.split("/")[:2])
    if not _REPO.match(repo):
        raise HubError("Write the model as owner/name, for example unsloth/Qwen3.5-4B-GGUF.")
    return repo


def search(query: str, hw: HardwareProfile, limit: int = 20) -> list[dict[str, Any]]:
    query = query.strip()
    if "/" in query:  # a pasted link or an exact name
        info = _get(f"/api/models/{check_repo(query)}")
        return [_summary(info)]
    found: dict[str, dict[str, Any]] = {}
    for kind in ["gguf", *(["basalt"] if hw.is_blackwell else [])]:
        for info in _get("/api/models", search=query, filter=kind, sort="downloads", limit=limit):
            found.setdefault(info["id"], _summary(info))
    return sorted(found.values(), key=lambda item: -item["downloads"])[:limit]


def _summary(info: dict[str, Any]) -> dict[str, Any]:
    return {"repo": info["id"], "downloads": info.get("downloads") or 0, "likes": info.get("likes") or 0}


def files(repo: str, hw: HardwareProfile) -> list[dict[str, Any]]:
    """The usable models in a repository, smallest first. The parts of a split model count as one."""
    repo = check_repo(repo)
    info = _get(f"/api/models/{repo}", blobs="true")
    groups: dict[str, dict[str, Any]] = {}
    for item in info.get("siblings") or []:
        name = item["rfilename"]
        if not name.lower().endswith((".gguf", ".basalt")) or _HELPER.search(name):
            continue
        group = groups.setdefault(_PART.sub("", name), {"file": name, "size": 0, "parts": 0})
        group["file"] = min(group["file"], name)  # part 1 stands for the whole model
        group["size"] += item.get("size") or 0
        group["parts"] += 1
    result = []
    for group in groups.values():
        known = next((entry for entry in CATALOG if (entry["repo"], entry["file"]) == (repo, group["file"])), None)
        need = known["memory_gb"] if known else memory_need_gb(group["file"], group["size"])
        fit = judge(need, group["file"], hw)
        result.append({**group, "repo": repo, "memory_gb": need, "fit": fit, "name": model_name(group["file"])})
    return sorted(result, key=lambda item: item["size"])


def local_models(folder: Path) -> list[dict[str, Any]]:
    """Model files in ``folder`` that are complete and can be chosen."""
    found = []
    for path in sorted(folder.glob("*")) if folder.is_dir() else []:
        if path.suffix.lower() not in (".gguf", ".basalt") or _HELPER.search(path.name) or not path.is_file():
            continue
        part = _PART.search(path.name)
        size = path.stat().st_size
        if part:
            if int(part.group(1)) != 1:
                continue
            siblings = [path.with_name(name) for name in _part_names(path.name)]
            if not all(s.is_file() for s in siblings):
                continue
            size = sum(s.stat().st_size for s in siblings)
        found.append({"path": path.as_posix(), "file": path.name, "name": model_name(path.name), "size": size})
    return found


def overview(cfg: Config, hw: HardwareProfile) -> dict[str, Any]:
    """Everything the desktop app's model page shows, without using the internet."""
    folder = cfg.download_dir
    installed = local_models(folder)
    listed = {item["path"].lower() for item in installed}
    for role in ROLES:  # a model in use may be in another folder
        path = Path(cfg.model_for(role).path or "")
        if path.name and path.is_file() and path.as_posix().lower() not in listed:
            listed.add(path.as_posix().lower())
            entry = {"path": path.as_posix(), "file": path.name, "name": model_name(path.name)}
            installed.append({**entry, "size": path.stat().st_size})
    for item in installed:
        item["fit"] = judge(memory_need_gb(item["file"], item["size"]), item["file"], hw)
        known = next((entry for entry in CATALOG if entry["file"] == item["file"]), None)
        item["settings"] = known["settings"] if known else None
        if known:
            item["fit"] = judge(known["memory_gb"], item["file"], hw)
    catalog = []
    for entry in CATALOG:
        fit = judge(entry["memory_gb"], entry["file"], hw)
        if fit in ("good", "slow"):
            catalog.append({**entry, "name": model_name(entry["file"]), "fit": fit})
    # A model that fits beats a stronger one that must use slow memory.
    catalog.sort(key=lambda entry: entry["fit"] != "good")
    # The catalog has the same model for several engines. Show its best file, once, and only while
    # no version of it that fits is on this computer.
    seen = {item["name"].lower() for item in installed if item["fit"] == "good"}
    recommended = []
    for entry in catalog:
        if entry["name"].lower() not in seen:
            seen.add(entry["name"].lower())
            recommended.append(entry)
    return {
        "folder": folder.as_posix(),
        "free_disk": _free_disk(folder),
        "preset": recommend_preset(hw),
        "installed": installed,
        "recommended": recommended[:4],
    }


def _free_disk(folder: Path) -> int:
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return 0


def _part_names(name: str) -> list[str]:
    part = _PART.search(name)
    if not part:
        return [name]
    start, count, end = name[: part.start()], part.group(2), name[part.end() :]
    return [f"{start}-{number:05d}-of-{count}{end}" for number in range(1, int(count) + 1)]


def download(
    repo: str, file: str, folder: Path, progress: Callable[[dict[str, Any]], None], *, retries: int = 8
) -> Path:
    """Fetch one model with all its parts. Returns the path to give to the engine."""
    repo = check_repo(repo)
    info = _get(f"/api/models/{repo}", blobs="true")
    remote = {item["rfilename"]: item for item in info.get("siblings") or []}
    names = _part_names(file)
    missing = [name for name in names if name not in remote]
    if missing or not file.lower().endswith((".gguf", ".basalt")):
        raise HubError(f"{file} is not a model file in {repo}.")
    sizes = {name: remote[name].get("size") or 0 for name in names}
    total = sum(sizes.values())
    targets = {name: folder / Path(name).name for name in names}
    checksums = {name: (remote[name].get("lfs") or {}).get("sha256") or "" for name in names}
    if not all(checksums.values()):
        raise HubError(f"{repo} gives no checksum for {file}, so the file cannot be verified.")

    def have(name: str) -> int:
        target = targets[name]
        if target.is_file():
            return target.stat().st_size
        part = target.with_name(target.name + ".part")
        return part.stat().st_size if part.is_file() else 0

    for name, target in targets.items():
        if target.is_file() and target.stat().st_size != sizes[name]:
            raise HubError(f"Another file with this name is already in the folder: {target}")
    still_needed = total - sum(have(name) for name in names)
    free = _free_disk(folder)
    if still_needed and free < still_needed + SPARE_DISK:
        needed = (still_needed + SPARE_DISK) / GIB
        raise HubError(f"Not enough space in {folder}: {needed:.1f} GB needed, {free / GIB:.1f} GB free.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HubError(f"The folder {folder} cannot be created: {exc.strerror}") from exc

    finished = 0
    for name in names:
        target = targets[name]
        before = finished
        if target.is_file():
            # The same name and size can still be another publisher's file, or a damaged one.
            found = _sha256(target, lambda d, b=before: progress({"state": "checking", "done": b + d, "total": total}))
            if found != checksums[name]:
                raise HubError(f"A different or damaged file with this name is already in the folder: {target}")
        else:
            url = f"{HUB}/{repo}/resolve/{info.get('sha') or 'main'}/{quote(name)}"
            fetch(url, target, sizes[name], checksums[name], lambda d, s, b=before: progress(
                {"state": s, "done": b + d, "total": total}), retries)  # fmt: skip
        finished += sizes[name]
    progress({"state": "done", "done": total, "total": total})
    return targets[names[0]]


def _sha256(path: Path, report: Callable[[int], None]) -> str:
    digest = hashlib.sha256()
    done = 0
    last = 0.0
    try:
        with path.open("rb") as source:
            while block := source.read(8 * MIB):
                digest.update(block)
                done += len(block)
                if time.monotonic() - last >= 0.5:
                    last = time.monotonic()
                    report(done)
    except OSError as exc:
        raise HubError(f"The file could not be read: {exc.strerror or exc}") from exc
    return digest.hexdigest()


def fetch(
    url: str, target: Path, size: int, checksum: str, report: Callable[[int, str], None], retries: int = 8
) -> None:
    """Download one file. It resumes, and gets its name only after its checksum was right."""
    part = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    done = 0
    last = 0.0

    def tell(state: str, force: bool = False) -> None:
        nonlocal last
        if force or time.monotonic() - last >= 0.5:
            last = time.monotonic()
            report(done, state)

    try:
        if part.is_file() and part.stat().st_size > size:
            part.unlink()
        with part.open("ab+") as sink, _client() as client:
            sink.seek(0)
            while block := sink.read(8 * MIB):  # the checksum must cover what an earlier try saved
                digest.update(block)
                done += len(block)
                tell("checking")
            failures = 0
            while done < size:
                start = done
                try:
                    with client.stream("GET", url, headers={"Range": f"bytes={done}-"} if done else {}) as reply:
                        if reply.status_code not in (200, 206) or (done and reply.status_code == 200):
                            raise HubError(f"The download was refused (error {reply.status_code}). Try again later.")
                        for block in reply.iter_bytes(MIB):
                            sink.write(block)
                            digest.update(block)
                            done += len(block)
                            tell("downloading")
                except httpx.HTTPError as exc:
                    failures = 1 if done > start else failures + 1
                    if failures > retries:
                        raise HubError("The connection was lost. What is saved stays. Press Resume to go on.") from exc
                    tell("reconnecting", force=True)
                    time.sleep(min(2**failures, 30))
    except OSError as exc:
        raise HubError(f"The file could not be saved: {exc.strerror or exc}") from exc
    if done != size or digest.hexdigest() != checksum:
        part.unlink(missing_ok=True)
        raise HubError("The downloaded file was damaged and has been removed. Download it again.")
    part.replace(target)
