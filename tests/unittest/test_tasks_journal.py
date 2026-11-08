# Copyright (c) Opendatalab. All rights reserved.
"""TaskJournal 的三项保证（ADR-0041 D1-d 选项 B）。

journal 只被单向写入：这里验证的是「跨重启可查」「准入 429」「排队可见性」，
以及重启恢复只把 running 标成中断记录、不做续跑。不加载模型。
"""

from __future__ import annotations

import hashlib
import time
import time as time_module
from pathlib import Path

import pytest
from mineru.queue import QueueFullError
from mineru.tasks.contracts import TaskFileInput, UploadTaskOptions
from mineru.tasks.journal import RESTART_ERROR_CODE, JOB_TASK_TYPE, TaskJournal
from mineru.tasks.service import TaskRecord


def _admit(journal: TaskJournal, record: TaskRecord) -> None:
    journal.reserve(record.id, record.options, record.inputs)


def _finished_iso(offset_seconds: int = 0) -> str:
    """相对当前时刻的终态时间戳，测试不依赖日历。"""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time_module.time() + offset_seconds))


def _record(task_id: str, *, status: str = "pending", finished: bool = False, finished_at: str | None = None) -> TaskRecord:
    options = UploadTaskOptions.model_validate({"tier": "flash", "output_formats": ["default"]})
    record = TaskRecord(
        id=task_id,
        backend=None,
        options=options,
        inputs=[TaskFileInput(file_name="a.pdf", sha256sum=hashlib.sha256(task_id.encode()).hexdigest(), bytes=10)],
        directory=Path("/tmp"),
        expires_at=0,
        file_states=[],
    )
    record.status = status
    if finished:
        record.finished_at = finished_at or _finished_iso()
    return record


@pytest.fixture
def journal(tmp_path: Path) -> TaskJournal:
    store = TaskJournal(tmp_path / "queue.db")
    try:
        yield store
    finally:
        store.close()


def test_admit_then_update_keeps_one_terminal_record(journal: TaskJournal) -> None:
    record = _record("job_a", status="pending")
    _admit(journal, record)
    assert journal.get("job_a") is not None
    assert journal.get("job_a").status == "pending"

    record.status = "running"
    journal.update(record)
    assert journal.get("job_a").status == "running"

    record.status = "completed"
    journal.update(record)
    done = journal.get("job_a")
    assert done is not None and done.is_terminal
    assert done.payload["file_names"] == ["a.pdf"]
    # 迟到的非终态镜像不能把终态往回带。
    record.status = "running"
    journal.update(record)
    assert journal.get("job_a").status == "completed"
    assert journal.get("job_a").payload["tier"] == "flash"


def test_failure_records_error_code(journal: TaskJournal) -> None:
    record = _record("job_b", status="pending")
    _admit(journal, record)
    record.status = "failed"
    record.error = {"code": "parse_failed", "message": "boom", "type": "api_error"}
    journal.update(record)
    stored = journal.get("job_b")
    assert stored is not None
    assert stored.status == "failed" and stored.error_code == "parse_failed"


def test_cancel_terminates_the_mirror(journal: TaskJournal) -> None:
    record = _record("job_c", status="pending")
    _admit(journal, record)
    record.status = "canceled"
    journal.update(record)
    assert journal.get("job_c").status == "canceled"


def test_abandon_removes_pending_row(journal: TaskJournal) -> None:
    record = _record("job_d", status="pending")
    _admit(journal, record)
    journal.release(record.id)
    assert journal.counts()["pending"] == 0


def test_admission_cap_is_enforced(tmp_path: Path) -> None:
    store = TaskJournal(tmp_path / "queue.db", max_pending=2)
    try:
        _admit(store, _record("cap_1"))
        _admit(store, _record("cap_2"))
        with pytest.raises(QueueFullError):
            _admit(store, _record("cap_3"))
    finally:
        store.close()


def test_queued_ahead_counts_records_strictly_in_front(journal: TaskJournal) -> None:
    first = _record("ahead_1")
    second = _record("ahead_2")
    _admit(journal, first)
    _admit(journal, second)
    assert journal.queued_ahead(first.id) == 0
    assert journal.queued_ahead(second.id) == 1


def test_restart_marks_interrupted_records_as_failed(tmp_path: Path) -> None:
    db = tmp_path / "queue.db"
    first = TaskJournal(db)
    running = _record("rst_running", status="pending")
    done = _record("rst_done", status="pending")
    _admit(first, running)
    _admit(first, done)
    running.status = "running"
    first.update(running)
    done.status = "completed"
    first.update(done)
    first.close()

    # 新进程：没有任何执行逻辑读 journal，只有查询与恢复。
    second = TaskJournal(db)
    try:
        assert second.recover() == 1
        interrupted = second.get("rst_running")
        assert interrupted is not None
        assert interrupted.status == "failed"
        assert interrupted.error_code == RESTART_ERROR_CODE
        assert interrupted.is_terminal
        # 终态记录不受影响。
        assert second.get("rst_done").status == "completed"
        assert second.recover() == 0
    finally:
        second.close()


def test_restart_marks_queued_records_as_failed(tmp_path: Path) -> None:
    """重启前还没开始的作业不能无人认领：镜像行必须入终态。

    只扫 running 是不够的：TaskStore 是内存态，留下的 pending 镜像行既不会被执行，又因为不是
    终态而不会被 retention 回收，还会一直占 max_pending 的准入名额——反复重启能把 429 吃死。
    """
    db = tmp_path / "queue.db"
    first = TaskJournal(db, max_pending=2)
    for task_id in ("queued_1", "queued_2"):
        _admit(first, _record(task_id))
    first.close()

    second = TaskJournal(db, max_pending=2)
    try:
        assert second.recover() == 2
        for task_id in ("queued_1", "queued_2"):
            record = second.get(task_id)
            assert record is not None
            assert record.status == "failed"
            assert record.error_code == RESTART_ERROR_CODE
            assert record.is_terminal
            assert record.finished_at  # 终态时间已写上，retention 才能收到
        assert second.counts() == {"pending": 0, "running": 0}
        # 准入名额回到可用状态：两条旧镜像行不再把新作业顶回 429。
        second.check_capacity()
        assert second.recover() == 0
    finally:
        second.close()


def test_journal_stays_out_of_the_execution_path() -> None:
    """journal 只做单向镜像：状态机与执行链都不许读它，否则就是第二套状态机。"""
    import inspect

    import mineru.parser.task_backend as task_backend
    import mineru.tasks.service as service

    assert "journal" not in inspect.getsource(service).lower()
    assert "journal" not in inspect.getsource(task_backend).lower()
    assert JOB_TASK_TYPE == "parse_job"


def test_expired_terminal_mirror_is_collected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """镜像必须跟 TaskStore 一起到期，否则 jobs 面能查到早已过期的任务。"""
    import time as time_module


    journal = TaskJournal(tmp_path / "queue.db", retention_seconds=60)
    record = _record("job-expired", status="completed", finished=True)
    _admit(journal, record)
    journal.update(record)
    assert journal.get(record.id) is not None

    real_time = time_module.time
    monkeypatch.setattr(time_module, "time", lambda: real_time() + 61)

    assert journal.collect_expired() == 1
    assert journal.get(record.id) is None
    assert journal.list_records() == []
    journal.close()


def test_unexpired_and_unfinished_mirrors_survive(tmp_path: Path) -> None:
    """未到期终态与未终态的行都不能被回收——回收只在队列侧终态时间戳越界时发生。"""
    journal = TaskJournal(tmp_path / "queue.db", retention_seconds=3600)
    fresh = _record("job-fresh", status="completed", finished=True, finished_at=_finished_iso(300))
    running = _record("job-running", status="running")
    for record in (fresh, running):
        _admit(journal, record)
        journal.update(record)

    assert journal.collect_expired() == 0
    assert {item.task_id for item in journal.list_records()} == {"job-fresh", "job-running"}
    journal.close()


def test_without_retention_journal_keeps_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """不配保留期就等于不回收（与 TaskStore 的 retention_seconds=0 语义一致）。"""
    from mineru.tasks import journal as journal_module

    journal = TaskJournal(tmp_path / "queue.db")
    record = _record("job-keep", status="failed", finished=True, finished_at=_finished_iso(-10**6))
    _admit(journal, record)
    journal.update(record)

    real_time = journal_module.time.time
    monkeypatch.setattr(journal_module.time, "time", lambda: real_time() + 10**9)
    assert journal.collect_expired() == 0
    assert journal.get(record.id) is not None
    journal.close()
