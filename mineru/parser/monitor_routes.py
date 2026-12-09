# Copyright (c) Opendatalab. All rights reserved.
"""内置监控页的路由（fork 独有表面）。

`/monitor`、`/monitor/state`、`/monitor/unload` 在上游里不存在，代码单独放这个文件：上游
重写 `api_server.py` 时不会碰到它们，同步冲突只剩 `create_app` 里的一行
``include_router``。采集与判定仍然只有 `mineru.monitor` 一套，本模块不复制逻辑。

api-server 与 store 的耦合通过 :class:`MonitorDeps` 显式注入：D1 把内核换成 Tasks 时，
只需换 :class:`MonitorStore` 的适配器，路由与响应契约不动（ADR-0041 D1-c）。
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, NoReturn, Protocol, Sequence

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ..monitor import (
    SnapshotCache,
    SnapshotSources,
    collect_gpu,
    collect_services,
    collect_snapshot,
    model_status,
    normalize_queue_counts,
    server_state,
)
from ..utils.async_utils import run_sync
from .monitor_page import MONITOR_HTML


class MonitorStore(Protocol):
    """监控页需要的最小 store 视图；换异步内核时只改这个适配器。"""

    @property
    def db_path(self) -> str: ...

    @property
    def concurrency(self) -> int: ...

    def monitor_counts(self) -> Mapping[str, int]: ...

    def is_idle(self) -> bool: ...


class _FailHook(Protocol):
    """api-server 的错误构造函数，避免在路由里另建一套错误形状。"""

    def __call__(
        self,
        status_code: int,
        *,
        error_type: str,
        code: str | None,
        message: str,
        param: str | None = None,
    ) -> NoReturn: ...


class MonitorDeps:
    """监控路由的显式依赖；全部由 api-server 在启动期算好后传入。"""

    def __init__(
        self,
        *,
        store: Callable[[Request], MonitorStore],
        warm: Callable[[], bool],
        unload_idle: Callable[[], dict[str, int]],
        fail: _FailHook,
        tier_ids: Sequence[str],
        feature_sources: Sequence[str],
        output_formats: Sequence[str],
        version: str,
        model_idle_ttl_s: float,
        snapshot_ttl_s: float,
        probe_timeout_s: float,
        gpu_timeout_s: float,
        vlm_idle: Callable[[], dict[str, Any] | None] | None = None,
        model_tiers: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        self.store = store
        self.warm = warm
        self.unload_idle = unload_idle
        self.fail = fail
        self.tier_ids = tuple(tier_ids)
        self.feature_sources = tuple(feature_sources)
        self.output_formats = tuple(output_formats)
        self.version = version
        self.model_idle_ttl_s = model_idle_ttl_s
        self.snapshot_ttl_s = snapshot_ttl_s
        self.probe_timeout_s = probe_timeout_s
        self.gpu_timeout_s = gpu_timeout_s
        # 远端 VLM 的显存不在本进程，只能问握它的服务；None = 没配远端 VLM。
        self.vlm_idle = vlm_idle
        # 模型档位决策（OCR / 公式）的显式参数；None = 不上报。
        self.model_tiers = model_tiers


def build_monitor_router(deps: MonitorDeps) -> APIRouter:
    """构造监控路由；页面本身公开，数据接口沿用 api-server 的鉴权中间件。"""

    router = APIRouter()
    cache = SnapshotCache(deps.snapshot_ttl_s)

    @router.get("/monitor", include_in_schema=False)
    async def monitor_page() -> HTMLResponse:
        """内置监控页；只渲染静态 HTML，数据由页面自己拉 /monitor/state。"""
        return HTMLResponse(MONITOR_HTML)

    @router.get("/monitor/state", include_in_schema=False)
    async def monitor_state(request: Request) -> dict[str, Any]:
        """监控快照：模型暖机状态、队列计数、服务可达性与 GPU。

        模型与队列的数取自**本进程**（store 与生命周期回调），服务与 GPU 用只读探测；
        响应里既有的契约字段由 :func:`server_state` 从快照折算，其余段落原样附上。
        """
        store = deps.store(request)

        def build() -> dict[str, Any]:
            counts = normalize_queue_counts(store.monitor_counts())

            def models() -> dict[str, Any]:
                warm = deps.warm()
                section: dict[str, Any] = {
                    "status": model_status(running=counts["running"], warm=warm),
                    "warm": warm,
                    "idle_ttl_s": deps.model_idle_ttl_s,
                    "source": "process",
                }
                # 独立 VLM 服务自己那份显存：只能问它自己。读不到就不写，页面退回只说本进程。
                if deps.vlm_idle is not None:
                    remote = deps.vlm_idle()
                    if remote is not None:
                        section["vlm"] = remote
                # 模型档位是纯配置读取，无远端依赖；直接随快照上报。
                if deps.model_tiers is not None:
                    section["tiers"] = deps.model_tiers()
                return section

            return collect_snapshot(
                sources=SnapshotSources(
                    services=lambda: collect_services(timeout=deps.probe_timeout_s),
                    api=lambda: {
                        "source": "api",
                        "port": request.url.port,
                        "version": deps.version,
                        "features": {
                            "sources": list(deps.feature_sources),
                            "output_formats": list(deps.output_formats),
                        },
                        "tiers": list(deps.tier_ids),
                    },
                    # 任务列表页面自己读 /v1/parse/jobs；这里只给计数，不再读一遍 SQLite。
                    queue=lambda: {
                        "path": store.db_path,
                        "exists": True,
                        "source": "job_store",
                        "counts": counts,
                        "recent": [],
                    },
                    gpu=lambda: collect_gpu(timeout=deps.gpu_timeout_s),
                    models=models,
                )
            )

        snapshot = await run_sync(cache.get, build)
        # 手动卸载后快照里的模型状态已失效，下一次轮询重新采集。
        cache.invalidate()
        return server_state(
            snapshot,
            version=deps.version,
            tiers=list(deps.tier_ids),
            max_concurrent_jobs=store.concurrency,
        )

    @router.post("/monitor/unload", include_in_schema=False)
    async def monitor_unload(request: Request) -> dict[str, int]:
        """手动触发一次空闲卸载；有任务在飞或排队时返回 409。"""
        if not deps.store(request).is_idle():
            deps.fail(
                409,
                error_type="invalid_request_error",
                code="jobs_active",
                message="Parse jobs are still running or queued",
            )
        return await run_sync(deps.unload_idle)

    return router


__all__ = ["MonitorDeps", "MonitorStore", "build_monitor_router"]
