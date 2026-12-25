"""独立 VLM 服务的空闲休眠 middleware（ADR-0045）行为回归。

覆盖的是「显存什么时候归还、什么时候必须先唤醒」这套规则本身：空闲计时、活动口径、在飞请求保护、
唤醒失败不转发、没有 sleep 能力时完全直通。引擎一律用替身，不依赖 vLLM。
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from mineru.kit.vlm_server import vllm_server
from mineru.model.vlm import idle_sleep
from mineru.model.vlm.idle_sleep import IDLE_STATUS_PATH, MIDDLEWARE_IMPORT_PATH, VlmIdleSleepMiddleware

POLL_S = 0.01


class FakeEngine:
    """只实现 middleware 用到的三个方法，并记录调用。"""

    def __init__(
        self,
        *,
        sleeping: bool = False,
        sleep_error: Exception | None = None,
        wake_error: Exception | None = None,
    ) -> None:
        self.sleeping = sleeping
        self.sleep_error = sleep_error
        self.wake_error = wake_error
        self.sleep_calls: list[tuple[int, str]] = []
        self.wake_calls = 0

    async def is_sleeping(self) -> bool:
        return self.sleeping

    async def sleep(self, level: int = 1, mode: str = "abort") -> None:
        self.sleep_calls.append((level, mode))
        if self.sleep_error is not None:
            raise self.sleep_error
        self.sleeping = True

    async def wake_up(self, tags: list[str] | None = None) -> None:
        self.wake_calls += 1
        if self.wake_error is not None:
            raise self.wake_error
        self.sleeping = False


class FakeApp:
    """被包住的 vLLM app：记录请求是否真的到达，并可模拟一段在飞耗时。"""

    def __init__(self, engine: Any, *, delay: float = 0.0) -> None:
        self.state = SimpleNamespace(engine_client=engine)
        self.requests: list[str] = []
        self.delay = delay

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        self.requests.append(f"{scope.get('method', 'GET')} {scope['path']}")
        if self.delay:
            await asyncio.sleep(self.delay)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


def build(engine: Any, *, ttl_s: float = 0.05, delay: float = 0.0) -> tuple[VlmIdleSleepMiddleware, FakeApp]:
    app = FakeApp(engine, delay=delay)
    middleware = VlmIdleSleepMiddleware(app)  # type: ignore[arg-type]
    middleware._idle_ttl_s = ttl_s
    return middleware, app


async def request(middleware: VlmIdleSleepMiddleware, path: str, *, method: str = "POST") -> tuple[int, dict[str, Any]]:
    """走一次完整 ASGI 调用，返回状态码与解析后的 JSON 体。"""
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "path": path,
        "headers": [],
        "app": middleware._app,
    }
    result: dict[str, Any] = {}

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            result["status"] = message["status"]
        elif message["type"] == "http.response.body":
            result["body"] = result.get("body", b"") + message.get("body", b"")

    await middleware(scope, receive, send)
    body = result.get("body", b"")
    try:
        payload = json.loads(body) if body else {}
    except ValueError:
        payload = {}
    return int(result.get("status", 0)), payload


async def _startup(middleware: VlmIdleSleepMiddleware) -> None:
    """走一遍 vLLM 的 startup，让休眠循环按生产路径挂起来。"""
    app = middleware._app

    async def lifespan_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send({"type": "lifespan.startup.complete"})

    async def receive() -> dict[str, Any]:
        return {"type": "lifespan.startup"}

    async def send(message: dict[str, Any]) -> None:
        return None

    middleware._app = lifespan_app  # type: ignore[assignment]
    await middleware({"type": "lifespan", "app": app}, receive, send)
    middleware._app = app  # type: ignore[assignment]


async def _shutdown(middleware: VlmIdleSleepMiddleware) -> None:
    """走一遍 shutdown，验证后台任务跟着退出。"""
    app = middleware._app

    async def lifespan_app(scope: dict[str, Any], receive_: Any, send: Any) -> None:
        await receive_()
        await send({"type": "lifespan.shutdown.complete"})

    async def receive() -> dict[str, Any]:
        return {"type": "lifespan.shutdown"}

    async def send(message: dict[str, Any]) -> None:
        return None

    middleware._app = lifespan_app  # type: ignore[assignment]
    await middleware({"type": "lifespan", "app": app}, receive, send)
    middleware._app = app  # type: ignore[assignment]


async def _await(predicate: Any, timeout: float = 2.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(POLL_S)
    return bool(predicate())


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(idle_sleep, "_POLL_INTERVAL_S", POLL_S)


def test_sleeps_after_idle_window_and_wakes_before_the_next_request() -> None:
    """空闲满 TTL 归还显存；下一个请求先唤醒再交给引擎，顺序不能反。"""
    engine = FakeEngine()
    middleware, app = build(engine)

    async def scenario() -> None:
        await _startup(middleware)
        assert (await request(middleware, "/v1/chat/completions"))[0] == 200
        assert engine.sleep_calls == []
        assert await _await(lambda: engine.sleeping), "空闲窗口后应当休眠"
        assert engine.sleep_calls == [(1, "wait")], "只用 level=1 且 mode=wait，不打断在飞请求"
        assert (await request(middleware, "/v1/chat/completions"))[0] == 200
        assert engine.wake_calls == 1
        assert engine.sleeping is False
        assert app.requests == ["POST /v1/chat/completions", "POST /v1/chat/completions"]

    asyncio.run(scenario())


def test_health_polling_does_not_hold_the_engine_awake() -> None:
    """监控页每几秒敲一次 `/v1/models`；这类路径不算活动，否则引擎永远睡不着。"""
    engine = FakeEngine()
    middleware, app = build(engine)

    async def scenario() -> None:
        await _startup(middleware)
        await request(middleware, "/v1/chat/completions")
        for _ in range(20):
            assert (await request(middleware, "/v1/models"))[0] == 200
            await asyncio.sleep(POLL_S)
        assert await _await(lambda: engine.sleeping), "健康轮询不应把空闲计时一直清零"
        assert any(path.endswith("/v1/models") for path in app.requests)

    asyncio.run(scenario())


def test_in_flight_requests_are_never_interrupted() -> None:
    """有推理在飞时不休眠；收尾后的下一个窗口才归还显存。"""
    engine = FakeEngine()
    middleware, _app = build(engine, delay=0.4)

    async def scenario() -> None:
        await _startup(middleware)
        inflight = asyncio.create_task(request(middleware, "/v1/chat/completions"))
        await asyncio.sleep(0.2)
        assert not engine.sleeping, "在飞请求期间不得休眠"
        assert middleware._in_flight == 1
        assert (await inflight)[0] == 200
        assert await _await(lambda: engine.sleeping)

    asyncio.run(scenario())


def test_failed_wake_fails_fast_instead_of_hanging() -> None:
    """唤醒失败不能把请求转给还在睡觉的引擎——那会变成永久挂起。"""
    engine = FakeEngine(wake_error=RuntimeError("engine core gone"))
    middleware, app = build(engine)

    async def scenario() -> None:
        await _startup(middleware)
        assert await _await(lambda: engine.sleeping)
        status, payload = await request(middleware, "/v1/chat/completions")
        assert status == 503
        assert payload["error"]["code"] == "vlm_wake_failed"
        assert app.requests == [], "唤醒失败时不得把请求交给引擎"

    asyncio.run(scenario())


def test_engine_without_sleep_protocol_is_passthrough() -> None:
    """引擎没有 sleep 协议时完全直通，也不建后台任务。"""
    engine = SimpleNamespace(is_sleeping=lambda: True)  # 缺 sleep / wake_up
    middleware, app = build(engine)

    async def scenario() -> None:
        await _startup(middleware)
        assert (await request(middleware, "/v1/chat/completions"))[0] == 200
        await asyncio.sleep(0.1)
        assert middleware._reaper is None
        assert app.requests == ["POST /v1/chat/completions"]

    asyncio.run(scenario())


def test_repeated_sleep_failures_stop_retrying() -> None:
    """没开 sleep mode 的端点：试几次就收手，但请求照常服务。"""
    engine = FakeEngine(sleep_error=ValueError("Sleep mode is not enabled"))
    middleware, app = build(engine)

    async def scenario() -> None:
        await _startup(middleware)
        assert await _await(lambda: middleware._reaper is not None and middleware._reaper.done())
        attempts = len(engine.sleep_calls)
        assert 1 <= attempts <= idle_sleep._MAX_SLEEP_FAILURES
        await asyncio.sleep(0.1)
        assert len(engine.sleep_calls) == attempts, "已判定不支持后不再重试"
        assert (await request(middleware, "/v1/chat/completions"))[0] == 200

    asyncio.run(scenario())


def test_idle_status_endpoint_reports_state_without_reaching_the_app() -> None:
    """状态端点由 middleware 自己回答，供 api-server 监控页区分常驻与休眠。"""
    engine = FakeEngine()
    middleware, app = build(engine)

    async def scenario() -> None:
        await _startup(middleware)
        status, payload = await request(middleware, IDLE_STATUS_PATH)
        assert (status, payload["object"], payload["supported"]) == (200, "vlm_idle_status", True)
        assert payload["sleeping"] is False and payload["in_flight"] == 0
        assert await _await(lambda: engine.sleeping)
        assert (await request(middleware, IDLE_STATUS_PATH))[1]["sleeping"] is True
        assert app.requests == [], "状态端点不该打到引擎"

    asyncio.run(scenario())


def test_zero_ttl_keeps_the_model_resident() -> None:
    """`model.idle_ttl_s=0` 是「常驻」的既定语义：不休眠、不建后台任务。"""
    engine = FakeEngine()
    middleware, app = build(engine, ttl_s=0.0)

    async def scenario() -> None:
        await _startup(middleware)
        assert (await request(middleware, "/v1/chat/completions"))[0] == 200
        await asyncio.sleep(0.1)
        assert engine.sleep_calls == []
        assert middleware._reaper is None
        assert app.requests == ["POST /v1/chat/completions"]

    asyncio.run(scenario())


def test_lifespan_shutdown_stops_the_reaper() -> None:
    """后台任务跟着 vLLM 起落，不能比引擎活得久。"""
    engine = FakeEngine()
    middleware, _app = build(engine)

    async def scenario() -> None:
        await _startup(middleware)
        assert await _await(lambda: middleware._reaper is not None and not middleware._reaper.done())
        await _shutdown(middleware)
        assert middleware._reaper is None or middleware._reaper.done()

    asyncio.run(scenario())


def test_ttl_follows_model_idle_ttl_s(monkeypatch: pytest.MonkeyPatch) -> None:
    """空闲窗口只有一个来源：`model.idle_ttl_s`，不是 middleware 里的第二个常数。"""
    config = SimpleNamespace(model=SimpleNamespace(idle_ttl_s=42.0))
    monkeypatch.setattr("mineru.config.get_config", lambda: config)
    assert VlmIdleSleepMiddleware(FakeApp(FakeEngine()))._idle_ttl_s == 42.0  # type: ignore[arg-type]


def test_import_does_not_load_engine_dependencies() -> None:
    """middleware 由 vLLM 装载，import 它不该顺手把 torch/vllm 拖进来。"""
    code = (
        "import sys; import mineru.model.vlm.idle_sleep;"
        "print(','.join(n for n in ('torch', 'vllm', 'transformers', 'onnxruntime') if n in sys.modules))"
    )
    output = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert output.stdout.strip() == ""


# ── vllm serve 的参数装配 ───────────────────────────────────────────


def _run_vllm_entry(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> list[str]:
    """跑一次 `mineru-kit vlm-server` 的 vLLM 分支，返回真正交给 vLLM CLI 的参数。"""
    seen: dict[str, list[str]] = {}

    def fake_cli_main() -> None:
        seen["argv"] = list(sys.argv)
        raise SystemExit(0)

    cli = ModuleType("vllm.entrypoints.cli.main")
    cli.main = fake_cli_main  # type: ignore[attr-defined]
    # 四层都要顶住：只顶最后一级会让 import 机制去加载真正的 vllm，后面的用例就会真的拉起引擎。
    for name in ("vllm", "vllm.entrypoints", "vllm.entrypoints.cli"):
        stub = ModuleType(name)
        if name == "vllm":
            # 4.5 的显存预算会读 vllm.__version__（≥ 0.11 放宽小卡预算），替身要带真实协议的版本字段。
            stub.__version__ = "0.11.0"  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, name, stub)
    monkeypatch.setitem(sys.modules, "vllm.entrypoints.cli.main", cli)
    monkeypatch.setattr(vllm_server, "ensure_vllm_transformers_compatibility", lambda: None)
    monkeypatch.setattr(vllm_server, "enable_custom_logits_processors", lambda: False)
    monkeypatch.setattr(vllm_server, "_is_mac_cpu_mode", lambda: False)
    monkeypatch.setattr(type(vllm_server.MINERU_2_5_PRO_2605_1_2B), "ensure", lambda *args, **kwargs: "/models/mineru-vlm")
    monkeypatch.setattr(sys, "argv", ["mineru-openai-server", *argv])
    with pytest.raises(SystemExit):
        vllm_server.main()
    return seen["argv"]


def test_vllm_entry_wires_sleep_mode_and_middleware(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINERU_VLM_IDLE_SLEEP", raising=False)
    monkeypatch.delenv("MINERU_VLLM_DEVICE", raising=False)
    argv = _run_vllm_entry(monkeypatch, ["--port", "30000"])
    assert "--enable-sleep-mode" in argv
    assert argv[argv.index("--middleware") + 1] == MIDDLEWARE_IMPORT_PATH


def test_vllm_entry_does_not_duplicate_explicit_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINERU_VLM_IDLE_SLEEP", raising=False)
    monkeypatch.delenv("MINERU_VLLM_DEVICE", raising=False)
    argv = _run_vllm_entry(monkeypatch, ["--enable-sleep-mode", "--middleware", "someone.else:Middleware"])
    assert argv.count("--enable-sleep-mode") == 1
    assert argv.count("--middleware") == 1
    assert argv[argv.index("--middleware") + 1] == "someone.else:Middleware"


def test_vllm_entry_respects_the_disable_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINERU_VLM_IDLE_SLEEP", "0")
    monkeypatch.delenv("MINERU_VLLM_DEVICE", raising=False)
    argv = _run_vllm_entry(monkeypatch, ["--port", "30000"])
    assert "--enable-sleep-mode" not in argv
    assert "--middleware" not in argv


def test_vllm_entry_skips_unverified_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 CUDA 加速卡的显存回收路径未验证，不擅自接管。"""
    monkeypatch.delenv("MINERU_VLM_IDLE_SLEEP", raising=False)
    monkeypatch.setenv("MINERU_VLLM_DEVICE", "corex")
    argv = _run_vllm_entry(monkeypatch, ["--port", "30000"])
    assert "--middleware" not in argv


def test_management_traffic_alone_never_arms_the_reaper() -> None:
    """只有探活流量的服务不会默默起后台休眠任务。

    休眠循环只在 lifespan 启动完成、或首个真正请求处装配。把探活当装配点，一个只是被
    监控盯着、从没人解析的服务就会在没人预料的时候把引擎睡下。
    """
    engine = FakeEngine()
    middleware, app = build(engine)

    async def scenario() -> None:
        for _ in range(6):
            assert (await request(middleware, "/v1/models", method="GET"))[0] == 200
            await asyncio.sleep(POLL_S)
        assert middleware._reaper is None
        assert engine.sleep_calls == []
        assert app.requests == ["GET /v1/models"] * 6

    asyncio.run(scenario())
