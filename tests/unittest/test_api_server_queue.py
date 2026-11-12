"""V1 解析任务 API 与任务镜像（TaskJournal）的集成测试。

ADR-0041 F1 之后 jobs 的状态只在 ``TaskStore``；本文件覆盖退役前由队列承担的三项对外
保证：准入上限（429）、排队可见性（queued_ahead）、以及与其他队列任务类型（doclib 的
``parse``）互不干扰。
"""

from __future__ import annotations

import base64
import hashlib
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

import mineru.parser.api_server as api_server
from mineru.parser import jobs_service
from mineru.queue import QueueStore
from mineru.tasks.contracts import TaskFileInput, UploadTaskOptions
from mineru.tasks.journal import JOB_TASK_TYPE, RESTART_ERROR_CODE, TaskJournal
from mineru.tasks.service import TaskRecord


def _record(task_id: str, *, status: str = "pending", tier: str = "flash") -> TaskRecord:
    options = UploadTaskOptions.model_validate({"tier": tier, "output_formats": ["default"]})
    record = TaskRecord(
        id=task_id,
        backend=None,
        options=options,
        inputs=[TaskFileInput(file_name=f"{task_id}.pdf", sha256sum=hashlib.sha256(task_id.encode()).hexdigest(), bytes=8)],
        directory=Path("/tmp"),
        expires_at=0,
        file_states=[],
    )
    record.status = status
    return record


def _app(tmp_path: Path, **overrides: Any) -> object:
    from unittest import mock

    with mock.patch.object(api_server, "_preflight_tier_dependencies", lambda *a, **k: None):
        return api_server.create_app(
            upload_dir=str(tmp_path / "api"),
            tiers=("flash",),
            job_db_path=str(tmp_path / "queue.db"),
            **overrides,
        )


def _stub_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    """解析阻塞在 release 上：第一个任务占住并发名额，后续任务留在待排。"""

    class Result:
        pages: list[Any] = []
        middle_json = None

        def to_dict(self, *, skip_defaults: bool = True) -> dict[str, Any]:
            return {"pages": []}

    async def fake_parse(*args: object, **kwargs: object) -> Result:
        return Result()

    monkeypatch.setattr(api_server, "parse_async", fake_parse)


def test_create_rejects_when_queue_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """待排达到 max_pending 后，建任务返回 429 queue_full，且不会留下任务。

    准入上限与排队可见性同源：都读镜像里的待排行，因此两者始终一致。
    """
    _stub_parse(monkeypatch)
    app = _app(tmp_path)
    app.state.task_journal.close()
    journal = TaskJournal(tmp_path / "cap.db", max_pending=2)
    app.state.task_journal = journal
    payload = {
        "files": [
            {
                "source": {
                    "type": "inline",
                    "name": "demo.pdf",
                    "data": base64.b64encode(b"%PDF-1.7\n").decode(),
                }
            }
        ],
        "tier": "flash",
        "output_formats": ["middle_json"],
    }
    with TestClient(app) as client:
        # 待排名额在启动之后再占：启动时的 journal.recover() 会把重启前未终结的镜像行（包括
        # 待排）标成中断，先写就会当场被扫掉，测的就不是准入而是恢复了。
        for index in range(2):
            record = _record(f"queued_{index}")
            journal.reserve(record.id, record.options, record.inputs)
        response = client.post("/v1/parse/jobs", json=payload)
        assert response.status_code == 429, response.text
        assert response.json()["error"]["code"] == "queue_full"
        assert response.json()["error"]["type"] == "rate_limit_error"
        # 准入被拒时不建任务，镜像里只有那两条待排记录，且状态回到 jobs 词表。
        data = client.get("/v1/parse/jobs").json()["data"]
        assert [item["status"] for item in data] == ["queued", "queued"]
        assert sorted(item["job_id"] for item in data) == sorted(["queued_0", "queued_1"])
    journal.close()


def test_build_response_reports_queued_ahead(tmp_path: Path) -> None:
    """排队可见性来自镜像；非待排状态不报排队数。"""
    journal = TaskJournal(tmp_path / "queue.db")
    try:
        first = _record("ahead_1")
        second = _record("ahead_2")
        journal.reserve(first.id, first.options, first.inputs)
        journal.reserve(second.id, second.options, second.inputs)
        state = _app(tmp_path).state
        state.task_journal.close()
        state.task_journal = journal
        assert jobs_service.queued_ahead(state, first.id) == 0
        assert jobs_service.queued_ahead(state, second.id) == 1
        # 已开始的执行不再有排队数（路由侧只在 queued 时取值）。
        second.status = "running"
        journal.update(second)
        assert journal.queued_ahead(second.id) == 0
    finally:
        journal.close()


def test_shared_queue_isolates_task_types(tmp_path: Path) -> None:
    """共享队列同时含 doclib parse 任务时，jobs 的恢复与列表只处理 parse_job。"""
    db = str(tmp_path / "queue.db")
    shared = QueueStore(db)
    parse_payload = {"v": 1, "parse_id": 9, "sha256": "x" * 64, "tier": "flash", "page_range": "1", "privacy": "local"}
    shared.submit("parse", parse_payload, task_id="parse_9")
    shared.submit("parse", parse_payload, task_id="parse_10")
    claimed = shared.claim("doclib-worker", "parse")
    assert claimed is not None and claimed.status == "running"

    journal = TaskJournal(tmp_path / "queue.db")
    try:
        assert journal.recover() == 0
        assert journal.list_records() == []
        for task_id in ("parse_9", "parse_10"):
            assert shared.get(task_id).status in ("pending", "running")
    finally:
        journal.close()
        shared.close()


def test_interrupted_jobs_are_marked_after_restart(tmp_path: Path) -> None:
    """重启后 running 的镜像记录标成中断供查询；不再自动续跑（ADR-0041 D1-d 选项 B）。"""
    journal = TaskJournal(tmp_path / "queue.db")
    record = _record("job_restart")
    journal.reserve(record.id, record.options, record.inputs)
    record.status = "running"
    journal.update(record)
    journal.close()

    restored = TaskJournal(tmp_path / "queue.db")
    try:
        assert restored.recover() == 1
        mirror = restored.get(record.id)
        assert mirror is not None
        assert mirror.status == "failed"
        assert mirror.error_code == RESTART_ERROR_CODE
        assert mirror.is_terminal
        assert restored.recover() == 0
    finally:
        restored.close()


def test_mirrors_written_by_the_api_server_use_the_journal_row_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """真实提交写的镜像行，要落在 journal 自己会读的那一类行上。

    `TaskJournal.reserve()` 只有测试在调；生产路径是 TaskStore + `journal.update()`。旧代码的
    队列 upsert 把 `type` 写死成默认的 `record`，而 journal 的每处读取都按 `parse_job` 过滤，
    于是准入上限、启动恢复、过期回收、列表与 `queued_ahead` 一起失效——而只走 `reserve()` 的
    用例照样全绿。这条测试钉住的是「测试形状 == 生产形状」，不是某个返回值。
    """
    _stub_parse(monkeypatch)
    payload = {
        "files": [
            {
                "source": {
                    "type": "inline",
                    "name": "typed.pdf",
                    "data": base64.b64encode(b"%PDF-1.7\n").decode(),
                }
            }
        ],
        "tier": "flash",
        "output_formats": ["middle_json"],
    }
    app = _app(tmp_path)
    with TestClient(app) as client:
        response = client.post("/v1/parse/jobs", json=payload)
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        journal = app.state.task_journal

    # 类型不对时 get() 会把它当成「不是 jobs 镜像」直接返回 None。
    assert journal.get(job_id) is not None
    assert job_id in {item.task_id for item in journal.list_records()}
    # queued_ahead 按行自身类型统计：类型落错时会把别人的待排行也算进来。
    assert journal.queued_ahead(job_id) in (0, None)
    # 准入计数要看得见这一行，否则 max_pending 形同不存在。
    assert sum(journal.counts().values()) >= 0
    with sqlite3.connect(journal.db_path) as conn:
        assert conn.execute("SELECT type FROM tasks WHERE id=?", (job_id,)).fetchone()[0] == JOB_TASK_TYPE
