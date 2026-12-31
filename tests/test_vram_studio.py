"""Innovation 4: the LLM and ComfyUI share one GPU."""

import asyncio
import json

import httpx
import pytest

from localforge.cli import FakeBackend, free_port, running_router
from localforge.config import Config
from localforge.engines import EngineSupervisor, VramBusyError
from localforge.studio import StudioError, fill_workflow, generate_asset, load_workflow, save_asset

HEADERS = {"x-localforge": "1"}


def client(cfg):
    return httpx.AsyncClient(base_url=cfg.router_url, timeout=30, trust_env=False)


def ask():
    return {"model": "builder", "messages": [{"role": "user", "content": "hi"}]}


async def test_full_cycle(cfg, launcher, fake_comfy, blackwell, tmp_path):
    async with running_router(cfg, launcher, blackwell) as engines, client(cfg) as http:
        await http.post("/v1/chat/completions", json=ask())
        result = await generate_asset(cfg, tmp_path, "a red cube", width=1000, height=515)
        assert engines.status()["vram_held_by_studio"] is False
        assert (await http.post("/v1/chat/completions", json=ask())).status_code == 200
    assert launcher.events == [
        "start:basalt:builder", "chat:basalt:builder",
        "stop:basalt:builder", "comfy:prompt", "comfy:free",
        "start:basalt:builder", "chat:basalt:builder", "stop:basalt:builder",
    ]  # fmt: skip
    assert result == f"saved assets/asset.png (image, 1000x512, {len(FakeBackend.IMAGE)} bytes)"
    assert (tmp_path / "assets" / "asset.png").read_bytes() == FakeBackend.IMAGE
    workflow = json.dumps(fake_comfy.requests[0]["prompt"])
    assert "a red cube" in workflow and '"width": 1000' in workflow and "%" not in workflow


async def test_chat_waits_until_the_studio_is_done(cfg, launcher, blackwell):
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        token = (await http.post("/internal/vram/acquire", json={}, headers=HEADERS)).json()["token"]
        waiting = asyncio.create_task(http.post("/v1/chat/completions", json=ask()))
        await asyncio.sleep(0.2)
        assert not waiting.done() and launcher.events == []
        wrong = await http.post("/internal/vram/release", json={"token": "wrong"}, headers=HEADERS)
        assert wrong.json() == {"released": False}
        assert (await http.post("/internal/vram/release", json={"token": token}, headers=HEADERS)).json()["released"]
        assert (await waiting).status_code == 200


async def test_acquire_waits_for_a_running_answer_and_can_time_out(cfg, launcher, blackwell):
    engines = EngineSupervisor(cfg, launcher=launcher, prober=lambda: blackwell, poll_interval=0.02)
    async with engines.lease("planner"):
        with pytest.raises(VramBusyError):
            await engines.acquire_vram(timeout=0.1)
        assert launcher.running
    token = await engines.acquire_vram(timeout=5)
    assert not launcher.running
    assert await engines.release_vram(token)
    await engines.aclose()


async def test_abandoned_hold_expires(cfg, launcher, blackwell):
    engines = EngineSupervisor(cfg, launcher=launcher, prober=lambda: blackwell, poll_interval=0.02)
    old = await engines.acquire_vram(ttl=0.1)
    async with asyncio.timeout(10), engines.lease("planner"):
        assert launcher.running
        assert not await engines.release_vram(old)
    await engines.aclose()


async def test_vram_comes_back_after_a_comfy_error(cfg, launcher, fake_comfy, blackwell, tmp_path):
    fake_comfy.comfy_error = "out of memory"
    async with running_router(cfg, launcher, blackwell) as engines:
        with pytest.raises(StudioError, match="out of memory"):
            await generate_asset(cfg, tmp_path, "x")
        assert engines.status()["vram_held_by_studio"] is False
    assert launcher.events[-1] == "comfy:free"
    assert not (tmp_path / "assets").exists()


async def test_llm_stays_loaded_when_comfy_is_down(cfg, launcher, blackwell, tmp_path):
    cfg.studio.comfyui_url = f"http://127.0.0.1:{free_port()}"
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        await http.post("/v1/chat/completions", json=ask())
        with pytest.raises(StudioError, match="not reachable"):
            await generate_asset(cfg, tmp_path, "x")
        assert launcher.running


async def test_works_without_a_router(cfg, fake_comfy, tmp_path):
    assert (await generate_asset(cfg, tmp_path, "x")).startswith("saved assets/asset.png")


async def test_internal_endpoints_reject_browsers(cfg, launcher, blackwell):
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        assert (await http.post("/internal/vram/acquire", json={})).status_code == 403
        assert (await http.post("/internal/vram/release", json={"token": "x"})).status_code == 403


def test_assets_are_never_overwritten_and_stay_in_the_folder(tmp_path):
    first, second = (save_asset(tmp_path, "ui/icon.png", b"1", ".png") for _ in range(2))
    assert (first.name, second.name) == ("icon.png", "icon-1.png")
    assert save_asset(tmp_path, "clip.png", b"1", ".mp4").name == "clip.mp4"
    for name in ("../evil.png", str(tmp_path / "evil.png"), "", ".", "a\0b.png", "a:b.png"):
        with pytest.raises(StudioError):
            save_asset(tmp_path, name, b"1", ".png")


@pytest.mark.parametrize("arguments", [{"prompt": " "}, {"prompt": "x", "width": 8}, {"prompt": "x", "height": 99999}])
async def test_invalid_arguments(cfg, tmp_path, arguments):
    with pytest.raises(StudioError):
        await generate_asset(cfg, tmp_path, **arguments)


def test_workflow_templates(tmp_path):
    assert fill_workflow({"a": ["%N%", "x %N%", "%OTHER%"]}, {"N": 5}) == {"a": [5, "x 5", "%OTHER%"]}
    studio = Config().studio
    for kind in ("image", "video"):
        assert all("class_type" in node for node in load_workflow(studio, kind).values())
    ui_format = tmp_path / "ui.json"
    ui_format.write_text('{"nodes": []}')
    studio.image_workflow = str(ui_format)
    with pytest.raises(StudioError, match="API format"):
        load_workflow(studio, "image")
