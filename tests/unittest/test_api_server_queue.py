"""V1 解析任务 API 与共享任务队列的集成测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from starlette.datastructures import State

from mineru.parser import api_server


def _request(tmp_path: Path, output_formats: list[str] | None = None) -> api_server.CreateJobRequest:
    source = tmp_path / "demo.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    return api_server.CreateJobRequest.model_validate(
        {
            "files": [{"source": {"type": "local", "path": str(source)}}],
            "tier": "standard",
            "output_formats": output_formats or ["middle_json"],
        }
    )


def test_create_rejects_when_queue_full(tmp_path: Path) -> None:
    """pending 队列达到 max_pending 后, create 返回 429 queue_full。"""
    db = str(tmp_path / "queue.db")
    store = api_server.JobStore(concurrency=1, db_path=db, max_pending=2)
    file_store = api_server.FileStore(tmp_path / "files")
    store.create(_request(tmp_path), file_store)
    store.create(_request(tmp_path), file_store)
    with pytest.raises(api_server.ApiServerError) as excinfo:
        store.create(_request(tmp_path), file_store)
    assert excinfo.value.status_code == 429
    assert excinfo.value.error.code == "queue_full"
    assert excinfo.value.error.type == "rate_limit_error"


def test_build_response_reports_queued_ahead(tmp_path: Path) -> None:
    db = str(tmp_path / "queue.db")
    store = api_server.JobStore(concurrency=1, db_path=db)
    file_store = api_server.FileStore(tmp_path / "files")
    first = store.create(_request(tmp_path), file_store)
    second = store.create(_request(tmp_path), file_store)
    assert store.build_response(first, access_level="anonymous").queued_ahead == 0
    assert store.build_response(second, access_level="anonymous").queued_ahead == 1
    second.status = "running"
    assert store.build_response(second, access_level="anonymous").queued_ahead is None


def test_shared_queue_isolates_task_types(tmp_path: Path) -> None:
    """共享队列同时含 doclib parse 任务时, V1 恢复/列表只处理 parse_job。"""
    db = str(tmp_path / "queue.db")
    store = api_server.JobStore(concurrency=1, db_path=db)
    parse_payload = {"v": 1, "parse_id": 9, "sha256": "x" * 64, "tier": "flash", "page_range": "1", "privacy": "local"}
    store._queue.submit("parse", parse_payload, task_id="parse_9")
    store._queue.submit("parse", parse_payload, task_id="parse_10")
    # 模拟 doclib worker 已领取一个 parse 任务后进程退出
    claimed = store._queue.claim("doclib-worker", "parse")
    assert claimed is not None
    assert claimed.status == "running"

    # V1 重启: 恢复逻辑不得触碰其他类型的任务
    store2 = api_server.JobStore(concurrency=1, db_path=db)
    store2.resume_pending()

    for task_id in ("parse_9", "parse_10"):
        assert store2._queue.get(task_id).status in ("pending", "running")
    # 未被领取的保持 pending (不会被 V1 误当作 job 重新入队)
    other = "parse_10" if claimed.id == "parse_9" else "parse_9"
    assert store2._queue.get(other).status == "pending"
    jobs = store2.list_jobs(status_filter=None, limit=100, after=None, created_after=None)
    assert jobs.data == []


def test_pending_jobs_requeued_after_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """重启后 pending 任务重新入队并执行 (payload 保留原始请求)。"""
    db = str(tmp_path / "queue.db")
    file_store = api_server.FileStore(tmp_path / "files")
    state = State()
    state.file_store = file_store
    state.image_analysis = True
    state.url_timeout = 60
    state.allow_local_source = True
    state.max_inline_bytes = 1048576
    state.allow_http_source = False
    state.max_url_bytes = 104857600
    state.flash_enabled = True
    state.vlm_config = None

    ran: list[str] = []

    class Result:
        pages = []

        def to_dict(self, *, skip_defaults: bool = True) -> dict[str, Any]:
            return {"pages": []}

    async def fake_parse(*args: object, **kwargs: object) -> Result:
        ran.append("parse")
        return Result()

    monkeypatch.setattr(api_server, "parse_async", fake_parse)

    async def run() -> str:
        store = api_server.JobStore(concurrency=1, db_path=db)
        store.install(state)
        rec = store.create(_request(tmp_path), file_store)
        # 模拟进程退出: 新进程的 JobStore 恢复队列并重新入队 pending。
        store2 = api_server.JobStore(concurrency=1, db_path=db)
        store2.install(state)
        store2.resume_pending()
        await asyncio.gather(*list(store2._tasks.values()), return_exceptions=True)
        return rec.id

    job_id = asyncio.run(run())
    assert ran == ["parse"]
    restored = api_server.JobStore(concurrency=1, db_path=db).get(job_id)
    assert restored.status == "completed"
    assert api_server.JobStore(concurrency=1, db_path=db)._queue.get(job_id).status == "done"
