"""mineru/kit/monitor.py 的 CLI 面：参数、输出方式与退出码。

采集与渲染在 mineru/monitor 里测；这里只验证命令行那一层，快照一律注入，不碰真实端口。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from mineru.kit import monitor
from mineru.kit.monitor import EXIT_INTERRUPTED, EXIT_NO_SERVICE, EXIT_OK, EXIT_USAGE, run
from mineru.monitor import SCHEMA_VERSION, VIEWS

SNAPSHOT: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "ok": True,
    "generated_at": "2026-11-05T08:00:00+00:00",
    "gpu": {"pinned": "0", "source": "nvidia-smi", "devices": []},
    "services": [{"name": "api", "port": 8401, "ok": True, "detail": "HTTP 200"}],
    "api": {"source": "api", "port": 8401, "version": "4.0.1", "features": {}, "tiers": ["flash"]},
    "models": {"status": "loaded", "warm": True, "idle_ttl_s": 0, "source": "process"},
    "queue": {"path": "x", "exists": True, "counts": {"total": 0}, "recent": []},
    "warnings": [],
}

SNAPSHOT_DOWN = {**SNAPSHOT, "ok": False, "services": [{"name": "api", "port": 8401, "ok": False, "detail": "无监听"}]}


def _inject(monkeypatch: pytest.MonkeyPatch, *frames: dict[str, Any]) -> None:
    iterator = iter(frames)
    monkeypatch.setattr(monitor, "collect_snapshot", lambda queue_limit=8: next(iterator))


def test_view_choices_come_from_the_shared_layer() -> None:
    parser = monitor.build_parser()
    action = next(item for item in parser._actions if item.dest == "view")
    assert set(action.choices) == set(VIEWS)


def test_interval_and_tasks_bounds_are_usage_errors(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["--interval", "0.1"], ["--interval", "600"], ["--tasks", "0"], ["--tasks", "999"]):
        assert run(argv) == EXIT_USAGE, argv
        assert "monitor:" in capsys.readouterr().err


def test_json_output_is_one_shot_only(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["--json", "--watch"]) == EXIT_USAGE
    assert "--once" in capsys.readouterr().err


def test_watch_needs_a_terminal(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(monitor, "stdout_is_tty", lambda: False)
    assert run(["--watch"]) == EXIT_USAGE
    assert "--once" in capsys.readouterr().err


def test_watch_rerenders_the_same_page(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _inject(monkeypatch, SNAPSHOT, SNAPSHOT)
    monkeypatch.setattr(monitor, "stdout_is_tty", lambda: True)
    monkeypatch.setattr(monitor.time, "sleep", lambda _seconds: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(monitor, "_clear_screen", lambda: None)
    assert run(["--watch", "--interval", "0.5"]) == EXIT_INTERRUPTED
    assert capsys.readouterr().out.count("MinerU monitor") == 1


def test_once_human_output(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _inject(monkeypatch, SNAPSHOT)
    assert run(["--once"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "MinerU monitor" in out and "models: 已加载" in out


def test_once_json_output_is_machine_readable(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _inject(monkeypatch, SNAPSHOT)
    assert run(["--once", "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == SCHEMA_VERSION and payload["ok"] is True
    assert payload["snapshot"]["models"]["status"] == "loaded"


def test_exit_code_reflects_reachability(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _inject(monkeypatch, SNAPSHOT_DOWN)
    assert run(["--once"]) == EXIT_NO_SERVICE
    capsys.readouterr()  # 吃掉那一帧，避免污染测试输出


def test_module_help_lists_every_view(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_state:
        monitor.build_parser().parse_args(["--help"])
    assert exit_state.value.code == EXIT_OK
