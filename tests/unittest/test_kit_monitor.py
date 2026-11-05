"""mineru/kit/monitor.py 的快照、渲染与守卫。

监控页是只读的：这些测试不起服务、不联网，把 probe / HTTP / nvidia-smi / 队列库
四类外部信息源都替换成固定数据，因此 Linux / macOS / Windows 上结果一致。
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mineru.kit import launch, monitor
from mineru.kit.monitor import collect_snapshot, render_view, run

# 一份完全确定的快照，等价于「api 在跑、router 没跑、一张卡、两条任务」。
SNAPSHOT: dict[str, Any] = {
    "schema_version": 1,
    "ok": True,
    "generated_at": "2026-11-05T08:00:00+00:00",
    "gpu": {
        "pinned": "0",
        "source": "nvidia-smi",
        "devices": [{"index": "0", "name": "RTX 3090", "memory_used_mib": 9346, "memory_total_mib": 24576, "util_percent": 43}],
    },
    "services": [
        {
            "name": "webui",
            "port": 8400,
            "listening": False,
            "status": None,
            "url": "http://127.0.0.1:8400/",
            "detail": "无监听",
            "ok": False,
        },
        {
            "name": "api",
            "port": 8401,
            "listening": True,
            "status": 200,
            "url": "http://127.0.0.1:8401/v1/health",
            "detail": "HTTP 200",
            "ok": True,
        },
        {
            "name": "vlm",
            "port": 8402,
            "listening": True,
            "status": 200,
            "url": "http://127.0.0.1:8402/v1/models",
            "detail": "HTTP 200",
            "ok": True,
        },
        {
            "name": "router",
            "port": 8403,
            "listening": False,
            "status": None,
            "url": "http://127.0.0.1:8403/v1/health",
            "detail": "无监听",
            "ok": False,
        },
    ],
    "api": {
        "source": "api",
        "port": 8401,
        "version": "4.0.1",
        "features": {"sources": ["file_id", "url", "inline"], "output_formats": ["markdown", "middle_json"]},
        "tiers": ["flash", "basic", "standard", "advanced"],
    },
    "queue": {
        "path": "/tmp/queue.db",
        "exists": True,
        "counts": {"pending": 1, "running": 2, "done": 3, "failed": 0, "canceled": 0, "total": 6},
        "recent": [
            {"id": "job_abc", "type": "parse_job", "status": "running", "age_s": 12.0, "duration_s": None, "error": None},
            {"id": "job_def", "type": "parse_job", "status": "failed", "age_s": 90.0, "duration_s": 4.5, "error": "boom"},
        ],
    },
    "warnings": [],
}


@pytest.fixture
def static_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """把四类信息源固定成 SNAPSHOT，避免测试碰真实端口、GPU 和队列库。"""
    monkeypatch.setattr(monitor, "collect_services", lambda: [dict(item) for item in SNAPSHOT["services"]])
    monkeypatch.setattr(monitor, "collect_api", lambda ports=None: dict(SNAPSHOT["api"]))
    monkeypatch.setattr(
        monitor, "collect_gpu", lambda: {"source": "nvidia-smi", "devices": [dict(SNAPSHOT["gpu"]["devices"][0])]}
    )
    monkeypatch.setattr(monitor, "collect_queue", lambda limit=8: dict(SNAPSHOT["queue"]))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")


# ── 快照 ──────────────────────────────────────────────────────────────


def test_snapshot_shape_is_stable(static_sources: None) -> None:
    snapshot = collect_snapshot()
    assert snapshot["schema_version"] == 1 and snapshot["ok"] is True
    assert [item["name"] for item in snapshot["services"]] == list(launch.DEFAULT_PORTS)
    assert snapshot["api"]["version"] == "4.0.1"
    assert snapshot["queue"]["counts"]["total"] == 6
    assert json.dumps(snapshot, ensure_ascii=False)  # 必须可序列化


def test_snapshot_reports_only_warnings_without_failing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        monitor,
        "collect_services",
        lambda: [
            {
                "name": name,
                "port": port,
                "listening": False,
                "status": None,
                "url": "",
                "detail": "无监听",
                "ok": False,
            }
            for name, port in launch.DEFAULT_PORTS.items()
        ],
    )
    monkeypatch.setattr(
        monitor, "collect_api", lambda ports=None: {"source": None, "port": None, "version": None, "features": {}, "tiers": []}
    )
    monkeypatch.setattr(monitor, "collect_gpu", lambda: {"source": None, "devices": [], "warning": "nvidia-smi 不可用"})
    monkeypatch.setattr(
        monitor,
        "collect_queue",
        lambda limit=8: {"path": "x", "exists": False, "counts": {}, "recent": [], "warning": "队列库不可读"},
    )
    snapshot = collect_snapshot()
    assert snapshot["ok"] is False
    # 服务没起不算“页面缺信息”，只保留数据源级别的 warning。
    assert snapshot["warnings"] == ["nvidia-smi 不可用", "队列库不可读"]


def test_down_services_do_not_generate_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    down = [
        {"name": name, "port": port, "listening": False, "status": None, "url": "", "detail": "无监听", "ok": False}
        for name, port in launch.DEFAULT_PORTS.items()
    ]
    monkeypatch.setattr(monitor, "collect_services", lambda: down)
    monkeypatch.setattr(
        monitor, "collect_api", lambda ports=None: {"source": None, "port": None, "version": None, "features": {}, "tiers": []}
    )
    monkeypatch.setattr(monitor, "collect_gpu", lambda: {"source": "nvidia-smi", "devices": []})
    monkeypatch.setattr(monitor, "collect_queue", lambda limit=8: {"path": "x", "exists": False, "counts": {}, "recent": []})
    assert collect_snapshot()["warnings"] == []


def test_gpu_probe_falls_back_without_nvidia_smi(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor.shutil, "which", lambda _name: None)
    result = monitor.collect_gpu()
    assert result["devices"] == [] and result["warning"]


def test_gpu_probe_parses_nvidia_smi_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor.shutil, "which", lambda _name: "/usr/bin/nvidia-smi")

    def fake_run(_cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(_cmd, 0, "0, RTX 3090, 9346, 24576, 43\n1, RTX 3090, 15, 24576, 0\n", "")

    monkeypatch.setattr(monitor.subprocess, "run", fake_run)
    devices = monitor.collect_gpu()["devices"]
    assert [item["index"] for item in devices] == ["0", "1"]
    assert devices[0]["memory_used_mib"] == 9346 and devices[1]["util_percent"] == 0


def test_queue_reads_counts_and_recent_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "queue.db"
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
    monkeypatch.setattr(monitor, "queue_db_path", lambda: db)
    queue = monitor.collect_queue(limit=3)
    assert queue["counts"] == {"pending": 0, "running": 1, "done": 1, "failed": 1, "canceled": 0, "total": 3}
    assert [item["id"] for item in queue["recent"]] == ["c", "b", "a"]
    # 未完成的任务没有 duration；完成的可从 started_at/done_at 算出。
    assert [item["duration_s"] for item in queue["recent"]] == [None, None, 1.0]
    assert queue["recent"][0]["error"] == "boom"


def test_queue_missing_file_is_not_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "absent.db"
    monkeypatch.setattr(monitor, "queue_db_path", lambda: missing)
    assert monitor.collect_queue()["exists"] is False
    assert not missing.exists(), "只读 URI 不能创建队列库"


# ── 渲染 ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("view", monitor.VIEWS)
def test_every_view_renders_deterministically(view: str) -> None:
    first = render_view(SNAPSHOT, view)
    assert first == render_view(SNAPSHOT, view)
    assert "MinerU monitor" in first and "2026-11-05" in first
    assert "\033[" not in first, "渲染层不应带颜色控制码"


def test_overview_shows_services_api_and_queue() -> None:
    page = render_view(SNAPSHOT, "overview")
    assert "api" in page and "8401" in page and "HTTP 200" in page
    assert "router" in page and "无监听" in page
    assert "queue:" in page and "running=2" in page
    assert "job_def" in page and "boom" in page
    assert "RTX 3090" in page


def test_services_view_omits_queue_and_gpu() -> None:
    page = render_view(SNAPSHOT, "services")
    assert "queue:" not in page and "RTX 3090" not in page


def test_gpu_and_jobs_views_focus_on_their_table() -> None:
    assert "queue:" not in render_view(SNAPSHOT, "gpu")
    assert "RTX 3090" not in render_view(SNAPSHOT, "jobs") and "job_abc" in render_view(SNAPSHOT, "jobs")


def test_views_survive_an_empty_snapshot() -> None:
    empty = {
        "schema_version": 1,
        "ok": False,
        "generated_at": "",
        "gpu": {"pinned": "-", "devices": []},
        "services": [],
        "api": {},
        "queue": {},
        "warnings": [],
    }
    for view in monitor.VIEWS:
        assert isinstance(render_view(empty, view), str)


def test_unknown_view_is_a_value_error() -> None:
    with pytest.raises(ValueError):
        render_view(SNAPSHOT, "banana")


def test_long_lines_are_truncated_to_width() -> None:
    snapshot = json.loads(json.dumps(SNAPSHOT))
    snapshot["api"]["features"]["output_formats"] = ["x" * 200]
    assert max(len(line) for line in render_view(snapshot, "overview", width=60).splitlines()) <= 60


# ── 入口守卫 ──────────────────────────────────────────────────────────


def test_interval_and_tasks_bounds_are_usage_errors(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["--interval", "0.1"], ["--interval", "600"], ["--tasks", "0"], ["--tasks", "999"]):
        assert run(argv) == 2, argv
        assert "monitor:" in capsys.readouterr().err


def test_json_output_is_one_shot_only(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["--json", "--watch"]) == 2
    assert "--once" in capsys.readouterr().err


def test_watch_needs_a_terminal(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(monitor, "stdout_is_tty", lambda: False)
    assert run(["--watch"]) == 2
    assert "--once" in capsys.readouterr().err


def test_watch_rerenders_the_same_page(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    frames = iter([SNAPSHOT, SNAPSHOT])
    monkeypatch.setattr(monitor, "collect_snapshot", lambda queue_limit=8: next(frames))
    monkeypatch.setattr(monitor, "stdout_is_tty", lambda: True)
    monkeypatch.setattr(monitor.time, "sleep", lambda _seconds: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(monitor, "_clear_screen", lambda: None)
    assert run(["--watch", "--interval", "0.5"]) == 130
    assert capsys.readouterr().out.count("MinerU monitor") == 1


def test_once_human_output(static_sources: None, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["--once"]) == 0
    assert "MinerU monitor" in capsys.readouterr().out


def test_once_json_output_is_machine_readable(static_sources: None, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["--once", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1 and payload["ok"] is True
    assert payload["snapshot"]["queue"]["counts"]["total"] == 6


def test_exit_code_reflects_reachability(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(monitor, "collect_services", lambda: [])
    monkeypatch.setattr(
        monitor, "collect_api", lambda ports=None: {"source": None, "port": None, "version": None, "features": {}, "tiers": []}
    )
    monkeypatch.setattr(monitor, "collect_gpu", lambda: {"source": None, "devices": []})
    monkeypatch.setattr(monitor, "collect_queue", lambda limit=8: {"path": "", "exists": False, "counts": {}, "recent": []})
    assert run(["--once"]) == 1
    capsys.readouterr()  # 监控页会打印一帧，吃掉以免污染测试输出


# ── 与启动器的接线 ────────────────────────────────────────────────────


def test_setup_entry_passes_monitor_arguments_through(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_call(cmd: list[str], **_kwargs: Any) -> int:
        calls.append(cmd)
        return 0

    monkeypatch.setattr(launch.subprocess, "call", fake_call)
    assert launch.main(["monitor", "--view", "jobs"]) == 0
    assert calls == [[sys.executable, "-m", "mineru.kit.main", "monitor", "--view", "jobs"]]


def test_monitor_mode_is_not_a_service_launcher() -> None:
    assert "monitor" not in launch.MODE_SERVICES and "monitor" in launch.MODE_HELP
    assert "monitor" in launch.PASS_THROUGH_MODES
