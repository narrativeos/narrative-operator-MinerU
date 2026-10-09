"""mineru-kit queue 命令组测试:共享队列的 status / cancel。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.main import get_command
from typer.testing import CliRunner, Result

from mineru.kit.main import app
from mineru.queue import CANCELED, DONE, QueueStore, default_queue_db_path

runner = CliRunner()


def _invoke(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *args: str) -> Result:
    monkeypatch.setenv("MINERU_HOME", str(tmp_path))
    monkeypatch.setenv("MINERU_LANG", "en")
    return runner.invoke(app, list(args))


def _store(tmp_path: Path) -> QueueStore:
    return QueueStore(str(tmp_path / "queue.db"))


def test_queue_group_is_registered() -> None:
    assert "queue" in get_command(app).list_commands(None)


def test_status_missing_queue_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _invoke(monkeypatch, tmp_path, "queue", "status")
    assert result.exit_code == 0
    assert "Queue file not created" in result.output


def test_status_missing_queue_file_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _invoke(monkeypatch, tmp_path, "queue", "status", "--json")
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["created"] is False
    assert data["total"] == 0
    assert data["pending"] == []


def test_status_shows_mixed_types(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    store.submit("parse", {"v": 1}, task_id="parse_9")
    store.submit("parse", {"v": 1}, task_id="parse_10")
    store.submit("parse_job", {"v": 1}, task_id="job_1", priority=5)
    store.claim("worker-a", "parse")
    store.claim("worker-b", "parse")
    store.claim("worker-c")
    store.fail("parse_10", error_code="boom")
    store.complete("job_1", {"ok": True})

    result = _invoke(monkeypatch, tmp_path, "queue", "status", "--json")
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["created"] is True
    assert data["total"] == 3
    assert data["by_status"] == {"pending": 0, "running": 1, "done": 1, "failed": 1, "canceled": 0}
    assert [x["id"] for x in data["running"]] == ["parse_9"]
    assert data["running"][0]["lock_owner"] == "worker-a"


def test_status_type_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    store.submit("parse", {"v": 1}, task_id="parse_9")
    store.submit("parse_job", {"v": 1}, task_id="job_1")
    result = _invoke(monkeypatch, tmp_path, "queue", "status", "--type", "parse", "--json")
    data = json.loads(result.output)
    assert data["total"] == 1
    assert [x["id"] for x in data["pending"]] == ["parse_9"]


def test_status_text_lists_pending_and_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    store.submit("parse", {"v": 1}, task_id="parse_9")
    store.claim("worker-a", "parse")
    result = _invoke(monkeypatch, tmp_path, "queue", "status")
    assert result.exit_code == 0
    assert "Total: 1 | pending: 0, running: 1" in result.output
    assert "parse_9" in result.output
    assert "worker-a" in result.output


def test_cancel_pending_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    store.submit("parse", {"v": 1}, task_id="parse_9")
    result = _invoke(monkeypatch, tmp_path, "queue", "cancel", "parse_9")
    assert result.exit_code == 0
    assert "Cancelled task parse_9" in result.output
    assert store.get("parse_9").status == CANCELED


def test_cancel_running_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    store.submit("parse", {"v": 1}, task_id="parse_9")
    store.claim("worker-a", "parse")
    result = _invoke(monkeypatch, tmp_path, "queue", "cancel", "parse_9")
    assert result.exit_code == 0
    assert store.get("parse_9").status == CANCELED


def test_cancel_terminal_task_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    store.submit("parse", {"v": 1}, task_id="parse_9")
    store.claim("worker-a", "parse")
    store.complete("parse_9")
    result = _invoke(monkeypatch, tmp_path, "queue", "cancel", "parse_9")
    assert result.exit_code == 1
    assert "cannot be cancelled" in result.output
    assert store.get("parse_9").status == DONE


def test_cancel_missing_task_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _store(tmp_path)
    result = _invoke(monkeypatch, tmp_path, "queue", "cancel", "nope")
    assert result.exit_code == 1
    assert "Task not found" in result.output


def test_cancel_missing_queue_file_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _invoke(monkeypatch, tmp_path, "queue", "cancel", "parse_9")
    assert result.exit_code == 1
    assert "Queue file not created" in result.output


def test_default_path_respects_mineru_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINERU_HOME", str(tmp_path))
    assert default_queue_db_path() == tmp_path / "queue.db"
