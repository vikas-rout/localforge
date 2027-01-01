"""Innovation 1 and multi-model support: engine choice, swapping, the VRAM mutex and streaming."""

import asyncio
import json
import os
import socket
import sys
import time

import httpx
import pytest

from localforge.cli import FakeBackend, fake_setup, free_port, running_router
from localforge.engines import EngineError, EngineProcess, EngineSupervisor, LaunchPlan, build_plan
from localforge.hardware import Budget, HardwareProfile


def chat(model="builder", **extra):
    return {"model": model, "messages": [{"role": "user", "content": "hi"}], **extra}


def client(cfg):
    return httpx.AsyncClient(base_url=cfg.router_url, timeout=30, trust_env=False)


def supervisor(cfg, launcher, hw):
    return EngineSupervisor(cfg, launcher=launcher, prober=lambda: hw, poll_interval=0.02)


def lifecycle(launcher):
    return [event for event in launcher.events if event.startswith(("start", "stop"))]


def test_basalt_config_on_blackwell(cfg, blackwell):
    plan = build_plan(cfg, "builder", blackwell)
    assert (plan.engine, plan.argv[1:3]) == ("basalt", ["serve", "--config"])
    with open(plan.argv[3], encoding="utf-8") as source:
        assert json.load(source) == {
            "version": 2,
            "models": [
                {
                    "model": cfg.models.builder.path, "alias": "builder", "gpu": "0", "kv": "int8",
                    "max-context": 131072, "vision": "dynamic",
                }
            ],
            "engine": {"resident-experts": True, "vram-reserve-mib": 1024},
            "server": {"host": "127.0.0.1", "port": cfg.basalt.port},
        }  # fmt: skip


def test_llama_server_flags(cfg, blackwell):
    cfg.llama_server.extra_args = ["--mlock", "--no-mmap", "--metrics"]
    dense, moe = build_plan(cfg, "planner", blackwell), build_plan(cfg, "builder", blackwell, allow_basalt=False)
    text = " ".join(dense.argv)
    for part in ("-fa on", "-ctk q8_0", "-ctv q8_0", "--jinja", "-np 1", "--host 127.0.0.1", "-c 65536", "--metrics"):
        assert part in text
    assert f"--port {cfg.llama_server.port}" in text
    assert "--cpu-moe" not in text
    assert " ".join(moe.argv).count("--cpu-moe --moe-cache-fit") == 1
    assert not {"--mlock", "--no-mmap"} & {*dense.argv, *moe.argv}
    assert len(dense.warnings) == 2


@pytest.mark.parametrize("case", ["older gpu", "no binary", "no model file", "cpu"])
def test_automatic_fallback_to_llama_server(case, cfg, blackwell, older_nvidia, caplog):
    hw = {"older gpu": older_nvidia, "cpu": HardwareProfile()}.get(case, blackwell)
    if case == "no binary":
        cfg.basalt.binary = "localforge-no-such-binary"
    if case == "no model file":
        os.remove(cfg.models.builder.path)
    plan = build_plan(cfg, "builder", hw)
    assert plan.engine == "llama-server"
    assert cfg.models.builder.fallback_path in plan.argv
    assert "using llama-server instead" in caplog.text


def test_unusable_setups_explain_themselves(cfg, older_nvidia):
    cfg.models.builder.fallback_path = None
    with pytest.raises(EngineError, match="no fallback_path"):
        build_plan(cfg, "builder", older_nvidia)
    cfg.llama_server.binary = "localforge-no-such-binary"
    with pytest.raises(EngineError, match="llama-server was not found"):
        build_plan(cfg, "planner", older_nvidia)
    os.remove(cfg.models.planner.path)
    with pytest.raises(EngineError, match="model file not found"):
        build_plan(cfg, "planner", older_nvidia)
    cfg.models.planner.path = None
    with pytest.raises(EngineError, match="no model configured"):
        build_plan(cfg, "planner", older_nvidia)


async def test_swap_between_planner_and_builder(cfg, launcher, blackwell):
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        for model in ("planner", "planner", "localforge/builder", "planner"):
            reply = await http.post("/v1/chat/completions", json=chat(model))
            assert reply.status_code == 200, reply.text
        assert "planner" in reply.json()["choices"][0]["message"]["content"]
        status = (await http.get("/v1/localforge/status")).json()
        assert (status["active_role"], status["engine"], status["swaps"]) == ("planner", "llama-server", 3)
        assert len(launcher.running) == 1
    assert launcher.running == {}
    assert lifecycle(launcher) == [
        "start:llama-server:planner", "stop:llama-server:planner",
        "start:basalt:builder", "stop:basalt:builder",
        "start:llama-server:planner", "stop:llama-server:planner",
    ]  # fmt: skip


async def test_mutex_never_runs_two_engines_or_cuts_an_answer(cfg, launcher, blackwell):
    launcher.configure = lambda backend: setattr(backend, "delay", 0.05)
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        jobs = [http.post("/v1/chat/completions", json=chat(m)) for m in ("planner", "builder") * 4]
        replies = await asyncio.gather(*jobs)
    assert [r.status_code for r in replies] == [200] * 8
    running = 0
    for event in lifecycle(launcher):
        running += 1 if event.startswith("start") else -1
        assert running in (0, 1)
    assert not [e for e in launcher.events if e.startswith("disconnect")]


async def test_basalt_crash_falls_back(cfg, launcher, blackwell):
    launcher.fail.add("basalt")
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        assert (await http.post("/v1/chat/completions", json=chat())).status_code == 200
        status = (await http.get("/v1/localforge/status")).json()
    assert status["engine"] == "llama-server"
    assert "Basalt failed to start" in status["warnings"][0]


async def test_failed_start_is_a_503_and_can_be_retried(cfg, launcher, older_nvidia):
    launcher.fail.add("llama-server")
    async with running_router(cfg, launcher, older_nvidia), client(cfg) as http:
        reply = await http.post("/v1/chat/completions", json=chat("planner", stream=True))
        assert reply.status_code == 503
        assert "simulated failure" in reply.json()["error"]["message"]
        launcher.fail.clear()
        assert (await http.post("/v1/chat/completions", json=chat("planner"))).status_code == 200


async def test_waits_while_basalt_still_loads(cfg, launcher, blackwell):
    launcher.configure = lambda backend: setattr(backend, "loading_polls", 3)
    engines = supervisor(cfg, launcher, blackwell)
    async with engines.lease("builder"):
        assert launcher.running["basalt:builder"].loading_polls < 0
    await engines.aclose()


async def test_dead_engine_is_restarted(cfg, launcher, blackwell):
    engines = supervisor(cfg, launcher, blackwell)
    async with engines.lease("planner"):
        pass
    launcher.running.pop("llama-server:planner").close()
    assert engines.status()["active_role"] is None
    async with engines.lease("planner"):
        assert "llama-server:planner" in launcher.running
    await engines.aclose()


async def test_busy_port_is_reported(cfg, launcher, older_nvidia):
    other = FakeBackend(cfg.llama_server.port)
    try:
        with pytest.raises(EngineError, match="already in use"):
            await supervisor(cfg, launcher, older_nvidia).checkout("planner")
    finally:
        other.close()


async def test_streaming_passthrough(cfg, launcher, blackwell):
    def configure(backend):
        backend.delay = 0.1
        backend.chunks = [{"role": "assistant", "content": ""}, {"content": "<thi"}, {"content": "nk>plan</think>\n"},
                          {"content": "one "}, {"content": "two \u00e9"}]  # fmt: skip

    launcher.configure = configure
    content, reasoning, times = "", "", []
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        async with http.stream("POST", "/v1/chat/completions", json=chat(stream=True)) as reply:
            assert reply.headers["content-type"].startswith("text/event-stream")
            lines = [line async for line in _timed(reply, times)]
    assert lines[-1] == "data: [DONE]"
    for line in lines[:-1]:
        choice = json.loads(line[6:])["choices"][0]
        content += choice["delta"].get("content") or ""
        reasoning += choice["delta"].get("reasoning_content") or ""
    assert (reasoning, content, choice["finish_reason"]) == ("plan", "one two \u00e9", "stop")
    assert times[-1] - times[0] > 0.3, "the answer was buffered instead of streamed"


async def _timed(reply, times):
    async for line in reply.aiter_lines():
        if line:
            times.append(time.monotonic())
            yield line


async def test_client_disconnect_releases_the_engine(cfg, launcher, blackwell):
    def configure(backend):
        backend.delay = 0.02
        backend.chunks = [{"content": f"{i} "} for i in range(2000)]

    launcher.configure = configure
    async with running_router(cfg, launcher, blackwell) as engines, client(cfg) as http:
        async with http.stream("POST", "/v1/chat/completions", json=chat("planner", stream=True)) as reply:
            async for _ in reply.aiter_lines():
                break
        async with asyncio.timeout(10):
            while engines.status()["inflight"]:  # noqa: ASYNC110
                await asyncio.sleep(0.02)
            launcher.configure = lambda backend: None
            assert (await http.post("/v1/chat/completions", json=chat("builder"))).status_code == 200


async def test_bad_requests(cfg, launcher, blackwell):
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        post = "/v1/chat/completions"
        assert (await http.post(post, content=b"{oops")).status_code == 400
        assert (await http.post(post, json=[])).status_code == 400
        assert (await http.post(post, json={"model": "builder", "messages": []})).status_code == 400
        missing = await http.post(post, json=chat("gpt"))
        assert missing.status_code == 404
        assert "planner, builder" in missing.json()["error"]["message"]
        assert [m["id"] for m in (await http.get("/v1/models")).json()["data"]] == ["planner", "builder"]
        assert (await http.get("/health")).json() == {"status": "ok"}
        assert (await http.get("/health", headers={"host": "evil.example"})).status_code == 400
    assert launcher.events == []


async def test_role_temperature_is_a_default(cfg, launcher, blackwell):
    seen = []
    launcher.configure = lambda backend: setattr(backend, "requests", seen)
    async with running_router(cfg, launcher, blackwell), client(cfg) as http:
        await http.post("/v1/chat/completions", json=chat("planner"))
        await http.post("/v1/chat/completions", json=chat("planner", temperature=0))
    assert [r["temperature"] for r in seen] == [0.3, 0]


def test_real_process_is_started_logged_and_killed():
    code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
    code += "print('engine up', flush=True); time.sleep(60)"
    budget = Budget(1, 1, "int8", "high")
    plan = LaunchPlan("planner", "llama-server", [sys.executable, "-c", code], free_port(), budget)
    process = EngineProcess(plan)
    deadline = time.monotonic() + 15
    while "engine up" not in process.log_tail():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert process.poll() is None
    process.stop()
    assert process.poll() is not None


def test_free_ports_differ_from_used_ones():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        assert free_port() != sock.getsockname()[1]


def test_paths_with_spaces(tmp_path, blackwell):
    cfg = fake_setup(tmp_path / "my models")
    assert cfg.models.planner.path in build_plan(cfg, "planner", blackwell).argv


def muse(cfg, tmp_path):
    pack = tmp_path / "Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt"
    pack.write_bytes(b"x")
    cfg.models.builder.path = str(pack)
    cfg.models.builder.is_moe = False
    cfg.models.builder.fallback_path = None


def test_a_model_that_must_fit_whole_keeps_its_full_context(cfg, blackwell, tmp_path):
    muse(cfg, tmp_path)
    plan = build_plan(cfg, "builder", blackwell)
    with open(plan.argv[3], encoding="utf-8") as source:
        config = json.load(source)
    entry = config["models"][0]
    assert (entry["max-context"], entry["kv-resident"], plan.budget.max_context) == (131072, "auto", 131072)
    assert config["engine"]["vram-reserve-mib"] == 512 and "spec" not in entry


async def test_full_graphics_memory_drops_the_drafter_and_says_so(cfg, launcher, blackwell, tmp_path):
    muse(cfg, tmp_path)
    started = []

    def launch(plan):
        with open(plan.argv[3], encoding="utf-8") as source:
            started.append(json.load(source)["models"][0].get("spec"))
        if len(started) == 1:
            raise OSError("--max-context 65536 needs 2472 MiB, 1959 MiB available after weights")
        return launcher(plan)

    supervisor = EngineSupervisor(cfg, launcher=launch, prober=lambda: blackwell, poll_interval=0.01)
    plan = await supervisor.checkout("builder")
    supervisor.checkin()
    await supervisor.aclose()
    assert started == [None, 0]
    assert "runs slower" in plan.warnings[-1]
