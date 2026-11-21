# Copyright (c) Opendatalab. All rights reserved.
"""独立 VLM 服务的空闲休眠：把显存的归还放进真正握着它的那个进程。

`mineru-kit vlm-server` 用 vLLM 时，本模块以 ASGI middleware 的形式装进 vLLM 自己的 app
（`--middleware mineru.model.vlm.idle_sleep.VlmIdleSleepMiddleware`，见 ADR-0045），只做两件事：

- **推理前唤醒**：睡着的 vLLM 不会被请求叫醒，请求只会一直挂着，所以唤醒必须发生在转给引擎之前；
- **空闲后休眠**：一段时间没有任何会用到引擎的请求后，`sleep(level=1, mode="wait")` 把显存还给驱动。

空闲时长与 api-server 的模型卸载共用同一个来源 `model.idle_ttl_s`（`MINERU_MODEL_IDLE_TTL_S`），
`0` 表示常驻不休眠。健康检查与状态查询不算「VLM 活动」，否则监控页每几秒一次的 `/v1/models` 会让
引擎永远睡不着。依赖方向：vLLM 装载我们，我们不装载 vLLM——引擎对象在运行时从 app state 取，
本模块 import 时不触碰 vllm / torch。

"""

from __future__ import annotations

import asyncio
import json
import time
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = ["IDLE_STATUS_PATH", "MIDDLEWARE_IMPORT_PATH", "VlmIdleSleepMiddleware"]

#: `vllm serve --middleware` 需要的导入路径（`vllm` 按最后一个点切成 module + 属性名）。
MIDDLEWARE_IMPORT_PATH = "mineru.model.vlm.idle_sleep.VlmIdleSleepMiddleware"

#: middleware 自己回答的只读状态端点；不算活动，也不唤醒引擎。
IDLE_STATUS_PATH = "/v1/idle_status"

# 这些路径不产生推理，因此既不算活动也不需要唤醒。判据是排除式而非白名单：把真正干活的路径
# 误判成「非活动」会让请求在睡眠引擎上永远挂着，而把健康检查误判成活动只是这一次不休眠。
_MANAGEMENT_PATHS = frozenset(
    {
        "/v1/models",
        "/v1/health",
        "/health",
        "/healthz",
        "/live",
        "/ready",
        "/metrics",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/favicon.ico",
        "/is_sleeping",
        "/wake_up",
        "/sleep",
        IDLE_STATUS_PATH,
    }
)
_MANAGEMENT_PREFIXES = ("/docs/", "/redoc/", "/static/", "/tokenize")

# level 1：权重换出到宿主内存，唤醒约 1 秒。level 2 的唤醒在本版本只用 0.03 秒就返回，快于把
# 权重装回显存的物理下限，说明它没有做「丢弃后重载」，正确性未验证，因此不提供该档位。
_SLEEP_LEVEL = 1
_SLEEP_MODE = "wait"
# 唤醒兜底：超时不能把请求转给还在睡觉的引擎（那会变成永久挂起），也不能拖到任务超时。
_WAKE_TIMEOUT_S = 120.0
_POLL_INTERVAL_S = 1.0
# 连续失败到达这个次数就认定该端点没有可用的 sleep 能力，停掉后台任务，不再刷日志。
_MAX_SLEEP_FAILURES = 3


def _is_management_path(path: str) -> bool:
    """只读/管理路径判定；未知情形的默认值是「算活动」，宁可少睡一次。"""
    return path in _MANAGEMENT_PATHS or path.startswith(_MANAGEMENT_PREFIXES)


class VlmIdleSleepMiddleware:
    """vLLM 侧的空闲休眠编排；对不能休眠的引擎完全直通。"""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self._engine: Any | None = None
        self._owner: Any = app
        self._reaper: asyncio.Task[None] | None = None
        self._in_flight = 0
        self._transitioning = False
        self._failures = 0
        self._idle_ttl_s = _resolve_idle_ttl_s()
        self._last_activity = time.monotonic()

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        if scope["type"] == "lifespan":
            return await self._handle_lifespan(scope, receive, send)
        if scope["type"] != "http":
            return await self._app(scope, receive, send)

        path = str(scope.get("path", ""))
        if path == IDLE_STATUS_PATH:
            self._resolve_engine(scope.get("app"))
            await self._send_json(send, 200, await self._status())
            return
        if not self._idle_ttl_s or _is_management_path(path):
            return await self._app(scope, receive, send)

        engine = self._resolve_engine(scope.get("app"))
        if engine is None:
            # 引擎状态还没就绪，或这个引擎根本没有 sleep 能力：直通，不接管生命周期。
            return await self._app(scope, receive, send)

        self._ensure_reaper()
        self._touch()
        self._in_flight += 1
        try:
            try:
                sleeping = bool(await engine.is_sleeping())
            except Exception:
                # 读不到状态时按「醒着」处理：多一次直通好过把请求扣在手里。
                logger.debug("VLM idle-sleep: is_sleeping failed", exc_info=True)
                sleeping = False
            if sleeping:
                try:
                    await asyncio.wait_for(engine.wake_up(), timeout=_WAKE_TIMEOUT_S)
                    logger.info(
                        "VLM engine woke up for a request after {:.0f}s idle",
                        time.monotonic() - self._last_activity,
                    )
                except Exception:
                    logger.exception("VLM engine could not be woken up before a request")
                    await self._send_json(
                        send,
                        503,
                        {
                            "object": "error",
                            "error": {
                                "type": "server_error",
                                "code": "vlm_wake_failed",
                                "message": "The VLM engine is parked to release GPU memory and could not be woken up.",
                            },
                        },
                    )
                    return
            await self._app(scope, receive, send)
        finally:
            self._in_flight -= 1
            self._touch()

    # ── 引擎与后台任务 ──────────────────────────────────────────────

    def _resolve_engine(self, owner: Any) -> Any | None:
        """从 app state 取 vLLM 的引擎客户端；缺少 sleep 协议时返回 ``None``。"""
        if self._engine is not None:
            return self._engine
        if owner is not None:
            self._owner = owner
        state = getattr(self._owner, "state", None)
        engine = getattr(state, "engine_client", None)
        if engine is None:
            return None
        if not all(callable(getattr(engine, name, None)) for name in ("is_sleeping", "sleep", "wake_up")):
            return None
        self._engine = engine
        return engine

    def _ensure_reaper(self) -> None:
        """在首个真正需要休眠的请求上起后台任务；此前的 ``__init__`` 不创建任务。"""
        if self._reaper is not None and not self._reaper.done():
            return
        if self._reaper is not None:
            logger.warning("VLM idle-sleep task ended unexpectedly; restarting it")
        self._reaper = asyncio.create_task(self._reap(), name="mineru-vlm-idle-sleep")

    def _cancel_reaper(self) -> None:
        reaper = self._reaper
        self._reaper = None
        if reaper is not None and not reaper.done():
            reaper.cancel()

    async def _reap(self) -> None:
        """空闲满 TTL 且没有在飞推理时休眠；失败等下一个空闲窗口，连错三次就收手。"""
        while True:
            await asyncio.sleep(_POLL_INTERVAL_S)
            engine = self._engine or self._resolve_engine(None)
            if engine is None or self._transitioning or self._in_flight:
                continue
            if time.monotonic() - self._last_activity < self._idle_ttl_s:
                continue
            self._transitioning = True
            try:
                if not await engine.is_sleeping():
                    # mode=wait 让在飞请求收尾，不用 abort 把它们打断。
                    await engine.sleep(_SLEEP_LEVEL, _SLEEP_MODE)
                    self._failures = 0
                    logger.info("VLM engine parked after {:.0f}s idle to release GPU memory", self._idle_ttl_s)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._failures += 1
                if self._failures >= _MAX_SLEEP_FAILURES:
                    logger.warning(
                        "VLM idle sleep is unavailable on this engine ({} consecutive failures); "
                        "keeping the model resident",
                        self._failures,
                    )
                    return
                logger.exception("VLM idle sleep failed; retrying after the next idle window")
                # 失败就再等一整个空闲窗口，避免每秒重试刷日志。
                self._touch()
            finally:
                self._transitioning = False

    async def _handle_lifespan(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        """启动时就挂好休眠循环，退出前收掉它。

        在 startup 完成处装配而不是等首个请求：服务空转时一个推理请求都不会有，拿请求当触发
        条件恰好会让最该归还显存的场景永不休眠。
        """
        self._owner = scope.get("app", self._owner)

        async def send_wrapper(message: Any) -> None:
            message_type = message.get("type")
            if message_type == "lifespan.startup.complete":
                self._resolve_engine(self._owner)
                # 引擎没就绪或没有 sleep 协议时不接管；首个推理请求会再试一次。
                if self._idle_ttl_s and self._engine is not None:
                    self._ensure_reaper()
                    logger.info(
                        "VLM idle sleep armed: 空闲 {:.0f}s 后归还显存（model.idle_ttl_s）", self._idle_ttl_s
                    )
                else:
                    logger.info("VLM idle sleep is off: model.idle_ttl_s=0 表示模型常驻")
            elif message_type == "lifespan.shutdown.complete":
                self._cancel_reaper()
            await send(message)

        return await self._app(scope, receive, send_wrapper)

    # ── 状态与响应 ─────────────────────────────────────────────────

    async def _status(self) -> dict[str, Any]:
        """`GET /v1/idle_status` 的只读快照，供 api-server 的监控页区分「常驻」与「休眠」。"""
        sleeping: bool | None = None
        if self._engine is not None:
            try:
                sleeping = bool(await self._engine.is_sleeping())
            except Exception:
                logger.debug("VLM idle-sleep: status probe failed", exc_info=True)
        return {
            "object": "vlm_idle_status",
            "supported": self._engine is not None,
            "sleeping": sleeping,
            "idle_for_s": round(time.monotonic() - self._last_activity, 3),
            "idle_ttl_s": self._idle_ttl_s,
            "in_flight": self._in_flight,
        }

    def _touch(self) -> None:
        self._last_activity = time.monotonic()

    async def _send_json(self, send: "Send", status_code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": body})


def _resolve_idle_ttl_s() -> float:
    """空闲窗口取 ``model.idle_ttl_s``；配置读不到时退回默认值，不让 VLM 服务起不来。"""
    from ...config import DEFAULT_MODEL_IDLE_TTL_S, get_config

    try:
        return max(0.0, float(get_config().model.idle_ttl_s))
    except Exception:
        logger.warning("VLM idle sleep cannot read model.idle_ttl_s; falling back to {}s", DEFAULT_MODEL_IDLE_TTL_S)
        return float(DEFAULT_MODEL_IDLE_TTL_S)
