# Copyright (c) Opendatalab. All rights reserved.
"""监控快照 —— CLI 监控页与 api-server `/monitor` 的共用数据源。

为什么要共享：CLI 的 `mineru-kit monitor` 与 api-server 内置的 `/monitor` 页展示的是同一批
事实（服务是否可达、队列积压、GPU、模型状态）。两套各自采集就会各自判定，早晚漂移；这里
把采集与判定收在一处：

- :func:`collect_snapshot` 只读采集，返回带 ``schema_version`` 的机器可读快照；渲染层只吃
  快照，自己不发起请求。
- 数据源通过 :class:`SnapshotSources` 注入。CLI 用 :func:`local_sources`（端口探测 + 队列
  SQLite + `nvidia-smi` + 远端 `/monitor/state`）；api-server 注入**进程内**的源
  （JobStore 计数、:func:`models_warm`），于是同一数字只有一条来源。
- 队列计数统一过 :func:`normalize_queue_counts`，模型状态统一由 :func:`model_status` 判定。

采集本身只用标准库；模型生命周期等重依赖在函数体内按需导入。任一数据源缺失只记进
``warnings``，不让整页失败。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .services import DEFAULT_TIMEOUT, HEALTH_PATHS, SERVICE_PORTS, probe

SCHEMA_VERSION = 2

# 快照可渲染的视图；CLI 的 --view 与这里的取值一致。
VIEWS: tuple[str, ...] = ("overview", "services", "jobs", "gpu", "models")

# 队列状态词表，取自 mineru.queue.types，静态列出。
QUEUE_STATUSES: tuple[str, ...] = ("pending", "running", "done", "failed", "canceled")

# /monitor/state 的既有契约只暴露队列的两个即时计数；其余状态仍可在快照里读到。
SERVER_QUEUE_KEYS: tuple[str, ...] = ("pending", "running")

MODEL_STATUS_LOADED = "loaded"
MODEL_STATUS_LOADING = "loading"
MODEL_STATUS_UNLOADED = "unloaded"

GPU_TIMEOUT_SECONDS = 3.0


# ── 判定 ─────────────────────────────────────────────────────────────


def normalize_queue_counts(raw: Mapping[str, Any] | None) -> dict[str, int]:
    """把任意来源的队列计数归一到 :data:`QUEUE_STATUSES` + ``total``。

    队列 SQLite 与 api-server 的 JobStore 计数走的是同一张表、同一套状态词表，这里只补齐
    缺失键并求和，避免两个面各自解释“积压多少”。
    """
    raw = raw or {}
    counts = {status: int(raw.get(status, 0) or 0) for status in QUEUE_STATUSES}
    counts["total"] = int(raw.get("total", sum(counts[status] for status in QUEUE_STATUSES)))
    return counts


def model_status(*, running: int, warm: bool) -> str:
    """模型状态：有任务在飞但运行时还没暖机 = 加载中；否则按是否暖机区分已加载/未加载。"""
    if running and not warm:
        return MODEL_STATUS_LOADING
    return MODEL_STATUS_LOADED if warm else MODEL_STATUS_UNLOADED


# ── 默认（本机）数据源 ───────────────────────────────────────────────


def http_json(port: int, path: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """只读 GET 一个 JSON 端点；异常一律降级为 ``detail``，不抛出。"""
    url = f"http://127.0.0.1:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - 固定 loopback URL
            body = response.read()
        try:
            data = json.loads(body)
        except ValueError:
            data = {}
        return {"ok": True, "status": response.status, "data": data if isinstance(data, dict) else {}, "url": url}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code, "data": {}, "url": url, "detail": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001 - 单个端点失败不能掀翻整页
        return {"ok": False, "status": None, "data": {}, "url": url, "detail": f"{exc.__class__.__name__}"}


def collect_services(ports: Mapping[str, int] | None = None, timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, Any]]:
    """按默认端口表逐个探测；这是 status 与监控页共用的服务表。"""
    ports = ports or SERVICE_PORTS
    return [
        {"name": name, "port": int(ports[name]), **probe(int(ports[name]), HEALTH_PATHS[name], timeout=timeout)}
        for name in SERVICE_PORTS
    ]


def collect_api(ports: Mapping[str, int] | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """api-server / router 的自述信息；两者共用同一形状。"""
    ports = ports or SERVICE_PORTS
    for key in ("api", "router"):
        port = int(ports.get(key, SERVICE_PORTS[key]))
        health = http_json(port, HEALTH_PATHS[key], timeout=timeout)
        if not health["ok"]:
            continue
        tiers = http_json(port, "/v1/tiers", timeout=timeout)
        data = health["data"]
        return {
            "source": key,
            "port": port,
            "version": data.get("version"),
            "features": data.get("features") or {},
            "tiers": [item.get("id") for item in (tiers.get("data") or {}).get("data", []) if isinstance(item, dict)],
        }
    return {"source": None, "port": None, "version": None, "features": {}, "tiers": []}


def collect_gpu(timeout: float = GPU_TIMEOUT_SECONDS) -> dict[str, Any]:
    """只依赖 nvidia-smi；缺失即记 warning，不做跨厂商猜测。"""
    binary = shutil.which("nvidia-smi")
    if binary is None:
        return {"source": None, "devices": [], "warning": "nvidia-smi 不可用（非 NVIDIA 环境或未安装驱动）"}
    try:
        completed = subprocess.run(
            [binary, "--query-gpu=index,name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return {"source": "nvidia-smi", "devices": [], "warning": f"nvidia-smi 调用失败：{exc.__class__.__name__}"}
    devices: list[dict[str, Any]] = []
    for line in completed.stdout.strip().splitlines():
        fields = [item.strip() for item in line.split(",")]
        if len(fields) < 5:
            continue
        index, name, used, total, util = fields[:5]
        devices.append(
            {
                "index": index,
                "name": name,
                "memory_used_mib": _as_int(used),
                "memory_total_mib": _as_int(total),
                "util_percent": _as_int(util),
            }
        )
    return {"source": "nvidia-smi", "devices": devices}


def queue_db_path() -> Path:
    """与 api-server 同源：``MINERU_QUEUE_DB`` / ``MINERU_HOME`` / ``~/.mineru/queue.db``。"""
    from ..queue.store import default_queue_db_path

    return Path(default_queue_db_path())


def collect_queue(limit: int = 8) -> dict[str, Any]:
    """只读打开队列 SQLite；绝不写库，也不会创建缺失文件。"""
    path = queue_db_path()
    result: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "source": "sqlite",
        "counts": normalize_queue_counts({}),
        "recent": [],
    }
    if not result["exists"]:
        return result
    try:
        with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=1.0) as conn:
            counts = dict(conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status"))
            result["counts"] = normalize_queue_counts(counts)
            rows = conn.execute(
                "SELECT id, type, status, created_at, started_at, done_at, error_code "
                "FROM tasks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        result["warning"] = f"队列库不可读：{exc.__class__.__name__}"
        return result
    now_ms = int(time.time() * 1000)
    for task_id, task_type, status, created_at, started_at, done_at, error_code in rows:
        result["recent"].append(
            {
                "id": task_id,
                "type": task_type,
                "status": status,
                "age_s": None if created_at is None else round((now_ms - int(created_at)) / 1000, 1),
                "duration_s": None if not started_at or not done_at else round((int(done_at) - int(started_at)) / 1000, 1),
                "error": error_code,
            }
        )
    return result


def collect_models(ports: Mapping[str, int] | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """CLI 侧的模型状态只能来自 api-server：读它的 `/monitor/state`。

    模型是否暖机是**服务进程内**的事实，CLI 自己猜不出来；因此这里不判定，只转述。
    """
    ports = ports or SERVICE_PORTS
    for key in ("api", "router"):
        state = http_json(int(ports.get(key, SERVICE_PORTS[key])), "/monitor/state", timeout=timeout)
        if not state["ok"]:
            continue
        data = state["data"]
        status = data.get("model_status")
        section: dict[str, Any] = {
            "status": status if status in (MODEL_STATUS_LOADED, MODEL_STATUS_LOADING, MODEL_STATUS_UNLOADED) else None,
            "warm": None,
            "idle_ttl_s": data.get("model_idle_ttl_s"),
            "unloaded": data.get("unloaded"),
            "source": key,
        }
        if section["status"] is None:
            section["warning"] = "服务端未上报模型状态（版本早于模型生命周期上报）"
        # 模型档位决策（OCR / 公式）：服务端显式参数，CLI 只转述。
        if isinstance(data.get("tiers"), dict):
            section["tiers"] = data["tiers"]
        return section
    return {"status": None, "warm": None, "idle_ttl_s": None, "source": None}


def _as_int(value: str) -> int | None:
    try:
        return int(float(value))
    except ValueError:
        return None


# ── 快照 ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SnapshotSources:
    """可注入的数据源；留空的项使用本模块的本机默认实现。"""

    services: Callable[[], list[dict[str, Any]]] | None = None
    api: Callable[[], dict[str, Any]] | None = None
    queue: Callable[[], dict[str, Any]] | None = None
    gpu: Callable[[], dict[str, Any]] | None = None
    models: Callable[[], dict[str, Any]] | None = None


def local_sources(
    *, ports: Mapping[str, int] | None = None, queue_limit: int = 8, timeout: float = DEFAULT_TIMEOUT
) -> SnapshotSources:
    """CLI 用的默认源：端口探测 + 队列 SQLite + nvidia-smi + 远端模型状态。"""
    resolved = dict(ports or SERVICE_PORTS)
    return SnapshotSources(
        services=lambda: collect_services(resolved, timeout=timeout),
        api=lambda: collect_api(resolved, timeout=timeout),
        queue=lambda: collect_queue(limit=queue_limit),
        gpu=lambda: collect_gpu(timeout=timeout),
        models=lambda: collect_models(resolved, timeout=timeout),
    )


def collect_snapshot(
    *,
    ports: Mapping[str, int] | None = None,
    queue_limit: int = 8,
    sources: SnapshotSources | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """采集一页监控快照；同一环境下重复调用只有时间戳会变。"""
    sources = sources or local_sources(ports=ports, queue_limit=queue_limit, timeout=timeout)
    warnings: list[str] = []

    services = _section(sources.services or (lambda: collect_services(ports, timeout=timeout)), warnings, default=[])
    api = _section(
        sources.api or (lambda: collect_api(ports, timeout=timeout)),
        warnings,
        default={"source": None, "port": None, "version": None, "features": {}, "tiers": []},
    )
    queue = _section(
        sources.queue or (lambda: collect_queue(limit=queue_limit)),
        warnings,
        default={"path": "", "exists": False, "source": None, "counts": normalize_queue_counts({}), "recent": []},
    )
    gpu = _section(sources.gpu or (lambda: collect_gpu(timeout=timeout)), warnings, default={"source": None, "devices": []})
    models = _section(
        sources.models or (lambda: collect_models(ports, timeout=timeout)),
        warnings,
        default={"status": None, "warm": None, "idle_ttl_s": None, "source": None},
    )
    # 数据源级别的 warning 按页面段落顺序追加：models → queue → gpu。
    for section in (models, queue, gpu):
        if section.get("warning"):
            warnings.append(str(section["warning"]))

    queue["counts"] = normalize_queue_counts(queue.get("counts"))
    pinned = os.getenv("CUDA_VISIBLE_DEVICES")
    return {
        "schema_version": SCHEMA_VERSION,
        # 服务表里有一个可达，或（服务端自身采集时）api 段落存在，就算这页有活的服务。
        "ok": any(bool(item.get("ok")) for item in services) or api.get("source") is not None,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "gpu": {
            "pinned": pinned if pinned not in (None, "") else "未固定（全部可见）",
            "source": gpu.get("source"),
            "devices": gpu.get("devices") or [],
        },
        "services": services,
        "api": api,
        "models": models,
        "queue": queue,
        "warnings": warnings,
    }


def _section(factory: Callable[[], dict[str, Any] | list[Any]], warnings: list[str], *, default: Any) -> Any:
    """调用一个数据源；抛异常时退回默认值并记 warning。"""
    try:
        value = factory()
    except Exception as exc:  # noqa: BLE001 - 监控页不能因单个数据源崩掉
        warnings.append(f"数据源失败：{exc.__class__.__name__}")
        return default
    return value if value is not None else default


def server_state(
    snapshot: dict[str, Any],
    *,
    version: str,
    tiers: list[str],
    max_concurrent_jobs: int,
) -> dict[str, Any]:
    """把快照折算成 `/monitor/state` 的响应。

    既有的六个键是内置监控页的契约（也是页面 JS 读的字段），全部由快照折算而来；快照里其余
    段落原样带上，页面因此与 CLI 监控页共用同一份服务/GPU/队列事实。
    """
    counts = normalize_queue_counts(snapshot["queue"].get("counts"))
    models = snapshot.get("models") or {}
    state: dict[str, Any] = {
        "version": version,
        "model_status": models.get("status") or MODEL_STATUS_UNLOADED,
        "queue": {key: int(counts.get(key, 0)) for key in SERVER_QUEUE_KEYS},
        "limits": {"max_concurrent_jobs": int(max_concurrent_jobs)},
        "model_idle_ttl_s": int(models.get("idle_ttl_s") or 0),
        "tiers": list(tiers),
        "schema_version": snapshot["schema_version"],
        "generated_at": snapshot["generated_at"],
        "ok": snapshot["ok"],
        "services": snapshot["services"],
        "api": snapshot["api"],
        "gpu": snapshot["gpu"],
        "warnings": snapshot["warnings"],
    }
    if models.get("unloaded") is not None:
        state["unloaded"] = models["unloaded"]
    # 远端 VLM 的休眠状态是 fork 扩展键，只在探测得到时出现，不凭猜测写默认值。
    if isinstance(models.get("vlm"), dict):
        state["vlm"] = models["vlm"]
    return state


class SnapshotCache:
    """按时间戳复用快照；服务端被前端轮询时避免反复起子进程。"""

    def __init__(self, ttl_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._at: float | None = None
        self._snapshot: dict[str, Any] | None = None

    def get(self, builder: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        now = self._clock()
        if self._snapshot is None or now - (self._at or 0.0) >= self.ttl_seconds:
            self._snapshot = builder()
            self._at = now
        return self._snapshot

    def invalidate(self) -> None:
        self._at = None
        self._snapshot = None


__all__ = [
    "HEALTH_PATHS",
    "MODEL_STATUS_LOADED",
    "MODEL_STATUS_LOADING",
    "MODEL_STATUS_UNLOADED",
    "QUEUE_STATUSES",
    "SCHEMA_VERSION",
    "SERVER_QUEUE_KEYS",
    "SERVICE_PORTS",
    "SnapshotCache",
    "SnapshotSources",
    "VIEWS",
    "collect_api",
    "collect_gpu",
    "collect_models",
    "collect_queue",
    "collect_services",
    "collect_snapshot",
    "http_json",
    "local_sources",
    "model_status",
    "normalize_queue_counts",
    "probe",
    "queue_db_path",
    "server_state",
]
