"""mineru/monitor 的共享快照与文本渲染。

CLI 监控页与 api-server 的 `/monitor` 页都建立在这份快照上，因此采集、判定与渲染都在这一层
测试：不起服务、不联网，把 probe / HTTP / nvidia-smi / 队列库都换成固定数据，Linux / macOS /
Windows 上结果一致。
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest

from mineru.monitor import snapshot
from mineru.monitor.render import DEFAULT_VIEW, render_view
from mineru.monitor.snapshot import (
    SCHEMA_VERSION,
    SnapshotCache,
    SnapshotSources,
    model_status,
    normalize_queue_counts,
    server_state,
)

# 一份完全确定的快照，等价于「api 在跑、router 没跑、模型已加载、一张卡、两条任务」。
SNAPSHOT: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "ok": True,
    "generated_at": "2026-11-05T08:00:00+00:00",
    "gpu": {
        "pinned": "0",
        "source": "nvidia-smi",
        "devices": [{"index": "0", "name": "RTX 3090", "memory_used_mib": 9346, "memory_total_mib": 24576, "util_percent": 43}],
    },
    "services": [
        {"name": "webui", "port": 8400, "listening": False, "status": None, "url": "", "detail": "无监听", "ok": False},
        {"name": "api", "port": 8401, "listening": True, "status": 200, "url": "", "detail": "HTTP 200", "ok": True},
        {"name": "vlm", "port": 8402, "listening": True, "status": 200, "url": "", "detail": "HTTP 200", "ok": True},
        {"name": "router", "port": 8403, "listening": False, "status": None, "url": "", "detail": "无监听", "ok": False},
    ],
    "api": {
        "source": "api",
        "port": 8401,
        "version": "4.0.1",
        "features": {"sources": ["file_id", "url", "inline"], "output_formats": ["markdown", "middle_json"]},
        "tiers": ["flash", "basic", "standard", "advanced"],
    },
    "models": {"status": "loaded", "warm": True, "idle_ttl_s": 300, "source": "api"},
    "queue": {
        "path": "/tmp/queue.db",
        "exists": True,
        "source": "sqlite",
        "counts": {"pending": 1, "running": 2, "done": 3, "failed": 0, "canceled": 0, "total": 6},
        "recent": [
            {"id": "job_abc", "type": "parse_job", "status": "running", "age_s": 12.0, "duration_s": None, "error": None},
            {"id": "job_def", "type": "parse_job", "status": "failed", "age_s": 90.0, "duration_s": 4.5, "error": "boom"},
        ],
    },
    "warnings": [],
}

EMPTY_SNAPSHOT: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "ok": False,
    "generated_at": "",
    "gpu": {"pinned": "-", "source": None, "devices": []},
    "services": [],
    "api": {},
    "models": {"status": None, "warm": None, "idle_ttl_s": None, "source": None},
    "queue": {},
    "warnings": [],
}


def services_down(ports: dict[str, int] | None = None, timeout: float = 2.0) -> list[dict[str, Any]]:
    return [
        {"name": name, "port": port, "listening": False, "status": None, "url": "", "detail": "无监听", "ok": False}
        for name, port in (ports or snapshot.SERVICE_PORTS).items()
    ]


API_ABSENT = {"source": None, "port": None, "version": None, "features": {}, "tiers": []}


@pytest.fixture
def static_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """把五类信息源固定成 SNAPSHOT，避免测试碰真实端口、GPU 和队列库。"""
    monkeypatch.setattr(
        snapshot, "collect_services", lambda ports=None, timeout=2.0: [dict(item) for item in SNAPSHOT["services"]]
    )
    monkeypatch.setattr(snapshot, "collect_api", lambda ports=None, timeout=2.0: dict(SNAPSHOT["api"]))
    monkeypatch.setattr(
        snapshot, "collect_gpu", lambda timeout=2.0: {"source": "nvidia-smi", "devices": [dict(SNAPSHOT["gpu"]["devices"][0])]}
    )
    monkeypatch.setattr(snapshot, "collect_queue", lambda limit=8: dict(SNAPSHOT["queue"]))
    monkeypatch.setattr(snapshot, "collect_models", lambda ports=None, timeout=2.0: dict(SNAPSHOT["models"]))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")


# ── 快照 ──────────────────────────────────────────────────────────────


def test_snapshot_shape_is_stable(static_sources: None) -> None:
    snapshot_data = snapshot.collect_snapshot()
    assert snapshot_data["schema_version"] == SCHEMA_VERSION and snapshot_data["ok"] is True
    assert [item["name"] for item in snapshot_data["services"]] == list(snapshot.SERVICE_PORTS)
    assert snapshot_data["api"]["version"] == "4.0.1"
    assert snapshot_data["models"]["status"] == "loaded"
    assert snapshot_data["queue"]["counts"]["total"] == 6
    assert json.dumps(snapshot_data, ensure_ascii=False)  # 必须可序列化


def test_snapshot_reports_only_warnings_without_failing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "collect_services", services_down)
    monkeypatch.setattr(snapshot, "collect_api", lambda ports=None, timeout=2.0: dict(API_ABSENT))
    monkeypatch.setattr(
        snapshot, "collect_gpu", lambda timeout=2.0: {"source": None, "devices": [], "warning": "nvidia-smi 不可用"}
    )
    monkeypatch.setattr(
        snapshot,
        "collect_queue",
        lambda limit=8: {"path": "x", "exists": False, "counts": {}, "recent": [], "warning": "队列库不可读"},
    )
    monkeypatch.setattr(
        snapshot,
        "collect_models",
        lambda ports=None, timeout=2.0: {"status": None, "warm": None, "idle_ttl_s": None, "source": None},
    )
    snapshot_data = snapshot.collect_snapshot()
    assert snapshot_data["ok"] is False
    # 服务没起不算“页面缺信息”，只保留数据源级别的 warning（按 models → queue → gpu 段落顺序）。
    assert snapshot_data["warnings"] == ["队列库不可读", "nvidia-smi 不可用"]


def test_down_services_do_not_generate_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "collect_services", services_down)
    monkeypatch.setattr(snapshot, "collect_api", lambda ports=None, timeout=2.0: dict(API_ABSENT))
    monkeypatch.setattr(snapshot, "collect_gpu", lambda timeout=2.0: {"source": "nvidia-smi", "devices": []})
    monkeypatch.setattr(snapshot, "collect_queue", lambda limit=8: {"path": "x", "exists": False, "counts": {}, "recent": []})
    monkeypatch.setattr(
        snapshot,
        "collect_models",
        lambda ports=None, timeout=2.0: {"status": None, "warm": None, "idle_ttl_s": None, "source": None},
    )
    assert snapshot.collect_snapshot()["warnings"] == []


def test_failing_source_degrades_to_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> dict[str, Any]:
        raise RuntimeError("nvidia-smi 卡住了")

    monkeypatch.setattr(
        snapshot, "collect_services", lambda ports=None, timeout=2.0: [dict(item) for item in SNAPSHOT["services"]]
    )
    warnings = snapshot.collect_snapshot(
        sources=SnapshotSources(services=lambda: [dict(item) for item in SNAPSHOT["services"]], gpu=boom)
    )["warnings"]
    assert any("RuntimeError" in item for item in warnings)


def test_injected_sources_replace_local_probing() -> None:
    """服务端注入进程内数据源时不应再去探测端口或读 SQLite。"""
    sources = SnapshotSources(
        services=lambda: [{"name": "api", "port": 9999, "ok": True, "detail": "本进程"}],
        api=lambda: {"source": "api", "port": 9999, "version": "4.0.1", "features": {}, "tiers": ["flash"]},
        queue=lambda: {
            "path": ":memory:",
            "exists": True,
            "source": "job_store",
            "counts": {"pending": 2, "running": 1},
            "recent": [],
        },
        gpu=lambda: {"source": None, "devices": []},
        models=lambda: {"status": "loading", "warm": False, "idle_ttl_s": 0, "source": "process"},
    )
    snapshot_data = snapshot.collect_snapshot(sources=sources)
    assert snapshot_data["services"] == [{"name": "api", "port": 9999, "ok": True, "detail": "本进程"}]
    # 注入的计数只给了两个键，仍归一成完整词表。
    assert snapshot_data["queue"]["counts"] == {"pending": 2, "running": 1, "done": 0, "failed": 0, "canceled": 0, "total": 3}
    assert snapshot_data["models"]["status"] == "loading"


def test_gpu_probe_falls_back_without_nvidia_smi(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot.shutil, "which", lambda _name: None)
    result = snapshot.collect_gpu()
    assert result["devices"] == [] and result["warning"]


def test_gpu_probe_parses_nvidia_smi_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot.shutil, "which", lambda _name: "/usr/bin/nvidia-smi")

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, "0, RTX 3090, 9346, 24576, 43\n1, RTX 3090, 15, 24576, 0\n", "")

    monkeypatch.setattr(snapshot.subprocess, "run", fake_run)
    devices = snapshot.collect_gpu()["devices"]
    assert [item["index"] for item in devices] == ["0", "1"]
    assert devices[0]["memory_used_mib"] == 9346 and devices[1]["util_percent"] == 0


def _make_queue_db(db: Path) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, type TEXT NOT NULL, status TEXT NOT NULL,"
            " priority INTEGER NOT NULL DEFAULT 0, payload TEXT NOT NULL, result TEXT, error_code TEXT,"
            " error_msg TEXT, created_at INTEGER NOT NULL, started_at INTEGER, done_at INTEGER,"
            " locked_at INTEGER, lock_owner TEXT)"
        )
        conn.executemany(
            "INSERT INTO tasks (id, type, status, payload, created_at, started_at, done_at, error_code)"
            " VALUES (?, 'parse_job', ?, '{}', ?, ?, ?, ?)",
            [
                ("a", "done", 1_000, 1_500, 2_500, None),
                ("b", "running", 2_000, 2_100, None, None),
                ("c", "failed", 3_000, None, None, "boom"),
            ],
        )


def test_queue_reads_counts_and_recent_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "queue.db"
    _make_queue_db(db)
    monkeypatch.setattr(snapshot, "queue_db_path", lambda: db)
    queue = snapshot.collect_queue(limit=3)
    assert queue["counts"] == {"pending": 0, "running": 1, "done": 1, "failed": 1, "canceled": 0, "total": 3}
    assert [item["id"] for item in queue["recent"]] == ["c", "b", "a"]
    # 未完成的任务没有 duration；完成的可从 started_at/done_at 算出。
    assert [item["duration_s"] for item in queue["recent"]] == [None, None, 1.0]
    assert queue["recent"][0]["error"] == "boom"


def test_queue_missing_file_is_not_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "absent.db"
    monkeypatch.setattr(snapshot, "queue_db_path", lambda: missing)
    assert snapshot.collect_queue()["exists"] is False
    assert not missing.exists(), "只读 URI 不能创建队列库"


def test_normalize_queue_counts_fills_missing_keys() -> None:
    assert normalize_queue_counts(None) == {"pending": 0, "running": 0, "done": 0, "failed": 0, "canceled": 0, "total": 0}
    counts = normalize_queue_counts({"running": 2, "unknown_status": 7, "total": 99})
    assert counts["running"] == 2 and counts["pending"] == 0
    # 显式给出的 total 优先（服务端只统计 parse_job 类型时有意义）。
    assert counts["total"] == 99


@pytest.mark.parametrize(
    ("running", "warm", "status"),
    [(0, True, "loaded"), (0, False, "unloaded"), (2, True, "loaded"), (2, False, "loading")],
)
def test_model_status_is_judged_in_one_place(running: int, warm: bool, status: str) -> None:
    assert model_status(running=running, warm=warm) == status


def test_collect_models_translates_the_server_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_http(port: int, path: str, timeout: float = 2.0) -> dict[str, Any]:
        assert path == "/monitor/state"
        return {"ok": True, "status": 200, "data": {"model_status": "loading", "model_idle_ttl_s": 120}, "url": ""}

    monkeypatch.setattr(snapshot, "http_json", fake_http)
    models = snapshot.collect_models()
    assert models == {"status": "loading", "warm": None, "idle_ttl_s": 120, "unloaded": None, "source": "api"}


def test_collect_models_warns_when_server_omits_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        snapshot, "http_json", lambda port, path, timeout=2.0: {"ok": True, "status": 200, "data": {}, "url": ""}
    )
    models = snapshot.collect_models()
    assert models["status"] is None and "warning" in models


def test_collect_models_is_quiet_when_no_service_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        snapshot,
        "http_json",
        lambda port, path, timeout=2.0: {"ok": False, "status": None, "data": {}, "url": "", "detail": "无监听"},
    )
    assert snapshot.collect_models() == {"status": None, "warm": None, "idle_ttl_s": None, "source": None}


# ── 折算给内置页面 ────────────────────────────────────────────────────


def test_server_state_keeps_the_http_contract(static_sources: None) -> None:
    state = server_state(snapshot.collect_snapshot(), version="4.0.1", tiers=["flash", "basic"], max_concurrent_jobs=3)
    assert state["version"] == "4.0.1"
    assert state["model_status"] == "loaded"
    assert state["queue"] == {"pending": 1, "running": 2}
    assert state["limits"] == {"max_concurrent_jobs": 3}
    assert state["model_idle_ttl_s"] == 300
    assert state["tiers"] == ["flash", "basic"]


def test_server_state_carries_the_same_sections_as_the_cli(static_sources: None) -> None:
    snapshot_data = snapshot.collect_snapshot()
    state = server_state(snapshot_data, version="4.0.1", tiers=["flash"], max_concurrent_jobs=1)
    for key in ("generated_at", "ok", "services", "api", "gpu", "warnings"):
        assert state[key] == snapshot_data[key], key


def test_server_state_defaults_unknown_model_to_unloaded() -> None:
    state = server_state(EMPTY_SNAPSHOT, version="4.0.1", tiers=[], max_concurrent_jobs=1)
    assert state["model_status"] == "unloaded" and state["model_idle_ttl_s"] == 0


def test_server_state_exposes_the_remote_vlm_sleep_state() -> None:
    """独立 VLM 服务自己那份显存：拿到状态就透传，并在 CLI 页面上说清。"""
    data = {
        **SNAPSHOT,
        "models": {
            **SNAPSHOT["models"],
            "vlm": {"status": "sleeping", "idle_for_s": 301.0, "idle_ttl_s": 300, "in_flight": 0},
        },
    }
    state = server_state(data, version="4.0.1", tiers=["standard"], max_concurrent_jobs=1)
    assert state["vlm"]["status"] == "sleeping"
    assert "VLM 服务已休眠" in render_view(data, "overview")


def test_server_state_omits_the_vlm_state_when_it_is_unknown() -> None:
    """探测不到就不写键，不拿默认值冒充「已休眠」。"""
    state = server_state(SNAPSHOT, version="4.0.1", tiers=[], max_concurrent_jobs=1)
    assert "vlm" not in state
    assert "VLM 服务" not in render_view(SNAPSHOT, "overview")


def test_snapshot_cache_reuses_within_ttl() -> None:
    now = [0.0]
    calls: list[int] = []
    cache = SnapshotCache(2.0, clock=lambda: now[0])

    def build() -> dict[str, Any]:
        calls.append(1)
        return {"n": len(calls)}

    assert cache.get(build)["n"] == 1
    now[0] = 1.0
    assert cache.get(build)["n"] == 1, "TTL 内应复用同一份快照"
    now[0] = 2.5
    assert cache.get(build)["n"] == 2
    cache.invalidate()
    assert cache.get(build)["n"] == 3


# ── 渲染 ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("view", snapshot.VIEWS)
def test_every_view_renders_deterministically(view: str) -> None:
    first = render_view(SNAPSHOT, view)
    assert first == render_view(SNAPSHOT, view)
    assert "MinerU monitor" in first and "2026-11-05" in first
    assert "\033[" not in first, "渲染层不应带颜色控制码"


def test_default_view_is_overview() -> None:
    assert render_view(SNAPSHOT) == render_view(SNAPSHOT, DEFAULT_VIEW) == render_view(SNAPSHOT, "overview")


def test_overview_shows_services_models_and_queue() -> None:
    page = render_view(SNAPSHOT, "overview")
    assert "api" in page and "8401" in page and "HTTP 200" in page
    assert "router" in page and "无监听" in page
    assert "queue:" in page and "running=2" in page
    assert "job_def" in page and "boom" in page
    assert "RTX 3090" in page
    assert "models: 已加载" in page and "空闲 300s 后卸载" in page


def test_services_view_omits_queue_and_gpu() -> None:
    page = render_view(SNAPSHOT, "services")
    assert "queue:" not in page and "RTX 3090" not in page


def test_gpu_and_jobs_views_focus_on_their_table() -> None:
    assert "queue:" not in render_view(SNAPSHOT, "gpu")
    assert "RTX 3090" not in render_view(SNAPSHOT, "jobs") and "job_abc" in render_view(SNAPSHOT, "jobs")


def test_models_view_shows_where_the_state_comes_from() -> None:
    loading = json.loads(json.dumps(SNAPSHOT))
    loading["models"] = {"status": "loading", "warm": False, "idle_ttl_s": 0, "source": "process"}
    page = render_view(loading, "models")
    assert "models: 加载中" in page and "本进程" in page and "按需加载" not in page

    unloaded = json.loads(json.dumps(SNAPSHOT))
    unloaded["models"] = {
        "status": "unloaded",
        "warm": False,
        "idle_ttl_s": 0,
        "unloaded": {"vlm": 1, "local": 2},
        "source": "api",
    }
    page = render_view(unloaded, "models")
    assert "models: 未加载" in page and "下个任务按需加载" in page and "local=2" in page


def test_views_survive_an_empty_snapshot() -> None:
    for view in snapshot.VIEWS:
        assert isinstance(render_view(EMPTY_SNAPSHOT, view), str)
    assert "models: 未知" in render_view(EMPTY_SNAPSHOT, "models")


def test_unknown_view_is_a_value_error() -> None:
    with pytest.raises(ValueError):
        render_view(SNAPSHOT, "banana")


def test_long_lines_are_truncated_to_width() -> None:
    data = json.loads(json.dumps(SNAPSHOT))
    data["api"]["features"]["output_formats"] = ["x" * 200]
    assert max(len(line) for line in render_view(data, "overview", width=60).splitlines()) <= 60


# ── 与启动器的一致性 ───────────────────────────────────────────


def test_launcher_and_monitor_share_the_same_facts() -> None:
    """启动器为了能在依赖未装时按文件路径直跑，保留了一份 stdlib-only 的同形表；这组断言钉住它。"""
    from mineru.kit import launch

    assert launch.DEFAULT_PORTS == snapshot.SERVICE_PORTS
    assert launch.HEALTH_PATHS == snapshot.HEALTH_PATHS
    # 探测结果形状一致：status 与监控页靠同一套键位判定可达性。
    assert set(snapshot.probe(1, "/v1/health", timeout=0.2)) == {"url", "listening", "status", "ok", "detail"}
