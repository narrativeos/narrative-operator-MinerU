"""Doclib parse queue integration: the shared QueueStore is the lifecycle authority.

The parses table mirrors queue state (pending/parsing/done/failed); claim,
cancel and terminal transitions go through the queue so any process can
observe and drive the same work.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from mineru.doclib.core.db import DatabaseManager
from mineru.doclib.core.fts import FTSManager
from mineru.doclib.services.parse_svc import ParseService
from mineru.errors import MineruError
from mineru.queue import DONE, FAILED, PENDING, RUNNING, QueueStore


class _NoRulesConfig:
    """关闭解析规则, 使测试只覆盖默认本地 flash 路径。"""

    async def match_rules(self, path: str, rule_type: str) -> list[dict[str, Any]]:
        return []


def _write_csv(tmp_path: Path, name: str, content: str = "name,score\nAlice,001\nBob,002\n") -> Path:
    source = tmp_path / name
    source.write_text(content, encoding="utf-8")
    return source


async def _make_service(tmp_path: Path, queue: QueueStore, name: str) -> ParseService:
    db = DatabaseManager(str(tmp_path / f"doclib_{name}.db"))
    await db.initialize()
    return ParseService(
        db=db,
        fts=FTSManager(db),
        config_svc=_NoRulesConfig(),
        data_dir=str(tmp_path / f"data_{name}"),
        parse_lock_timeout_sec=1800,
        queue_store=queue,
    )


def test_request_parse_submits_queue_task(tmp_path: Path) -> None:
    """request_parse 在共享队列创建 parse 任务, 队列长度随之变化。"""

    async def _run() -> None:
        queue = QueueStore(str(tmp_path / "queue.db"))
        service = await _make_service(tmp_path, queue, "a")
        try:
            source = _write_csv(tmp_path, "a.csv")
            response = await service.request_parse(str(source), tier="flash")
            assert response.status == "pending"
            assert response.wait_parse_ids

            parse_id = response.wait_parse_ids[0]
            task = queue.get(ParseService.task_id_for_parse(parse_id))
            assert task is not None
            assert task.status == PENDING
            assert task.type == "parse"
            assert task.payload["parse_id"] == parse_id
            assert task.payload["tier"] == "flash"
            assert await service.get_queue_length() == 1
        finally:
            await service.db.close()

    asyncio.run(_run())


def test_acquire_task_claims_from_queue_and_mirrors_row(tmp_path: Path) -> None:
    """acquire_task 从队列领取并把 parses 行镜像为 parsing; 每任务仅一次。"""

    async def _run() -> None:
        queue = QueueStore(str(tmp_path / "queue.db"))
        service = await _make_service(tmp_path, queue, "b")
        try:
            source = _write_csv(tmp_path, "b.csv")
            response = await service.request_parse(str(source), tier="flash")
            parse_id = response.wait_parse_ids[0]

            task = await service.acquire_task()
            assert task is not None
            assert task["id"] == parse_id
            assert task["status"] == "parsing"
            assert task["locked_at"] is not None

            queued = queue.get(ParseService.task_id_for_parse(parse_id))
            assert queued is not None
            assert queued.status == RUNNING
            assert queued.lock_owner is not None

            row = await service.db.fetchone("SELECT status, locked_at FROM parses WHERE id=?", (parse_id,))
            assert row is not None
            assert row["status"] == "parsing"
            assert row["locked_at"] == queued.locked_at

            assert await service.acquire_task() is None  # 无剩余 pending
        finally:
            await service.db.close()

def test_process_doc_success_completes_queue_task(tmp_path: Path) -> None:
    """完整生命周期: 成功后队列任务 done, parses 行镜像 done。"""

    async def _run() -> None:
        queue = QueueStore(str(tmp_path / "queue.db"))
        service = await _make_service(tmp_path, queue, "c")
        try:
            source = _write_csv(tmp_path, "c.csv")
            response = await service.request_parse(str(source), tier="flash")
            parse_id = response.wait_parse_ids[0]

            task = await service.acquire_task()
            assert task is not None
            assert await service.process_doc(task)

            done = queue.get(ParseService.task_id_for_parse(parse_id))
            assert done is not None
            assert done.status == DONE
            assert done.result is not None
            assert done.result["via"] == "local"

            row = await service.db.fetchone("SELECT status, error_code FROM parses WHERE id=?", (parse_id,))
            assert row is not None
            assert row["status"] == "done"
            assert await service.get_queue_length() == 0
        finally:
            await service.db.close()

    asyncio.run(_run())


def test_process_doc_failure_fails_queue_task(tmp_path: Path) -> None:
    """执行失败(源文件消失)时队列任务 failed, 错误码透传。"""

    async def _run() -> None:
        queue = QueueStore(str(tmp_path / "queue.db"))
        service = await _make_service(tmp_path, queue, "d")
        try:
            source = _write_csv(tmp_path, "d.csv")
            response = await service.request_parse(str(source), tier="flash")
            parse_id = response.wait_parse_ids[0]
            source.unlink()  # 文件消失 -> no_accessible_file

            task = await service.acquire_task()
            assert task is not None
            assert await service.process_doc(task) is False

            failed = queue.get(ParseService.task_id_for_parse(parse_id))
            assert failed is not None
            assert failed.status == FAILED
            assert failed.error_code == "no_accessible_file"

            row = await service.db.fetchone("SELECT status, error_code FROM parses WHERE id=?", (parse_id,))
            assert row is not None
            assert row["status"] == "failed"
            assert row["error_code"] == "no_accessible_file"
        finally:
            await service.db.close()

    asyncio.run(_run())


def test_queue_full_fails_row_and_raises(tmp_path: Path) -> None:
    """队列达到 max_pending 上限: 行标记 failed(queue_full), 请求抛出 MineruError。"""

    async def _run() -> None:
        queue = QueueStore(str(tmp_path / "queue.db"), max_pending=1)
        service = await _make_service(tmp_path, queue, "e")
        try:
            first = _write_csv(tmp_path, "e1.csv")
            response = await service.request_parse(str(first), tier="flash")
            assert response.status == "pending"

            second = _write_csv(tmp_path, "e2.csv", "name,score\nCarol,003\nDan,004\n")
            with pytest.raises(MineruError) as excinfo:
                await service.request_parse(str(second), tier="flash")
            assert excinfo.value.code == "queue_full"

            failed_rows = await service.db.fetchall("SELECT id FROM parses WHERE error_code=?", ("queue_full",))
            # 入库路径与请求路径各产生一条 queue_full 失败行
            assert len(failed_rows) == 2
            row = await service.db.fetchone("SELECT status, error_code FROM parses WHERE id=?", (failed_rows[0]["id"],))
            assert row is not None
            assert row["status"] == "failed"
            assert row["error_code"] == "queue_full"
            assert await service.get_queue_length() == 1
        finally:
            await service.db.close()

    asyncio.run(_run())


def test_backfill_queue_mirrors_legacy_pending_rows(tmp_path: Path) -> None:
    """一次性迁移: 队列化之前遗留的 pending 行被补入队列, 且幂等。"""

    async def _run() -> None:
        queue = QueueStore(str(tmp_path / "queue.db"))
        service = await _make_service(tmp_path, queue, "f")
        now = 1_000_000
        try:
            # 直接插行模拟旧库遗留 pending 行 (绕过 request_parse)
            await service.db.execute(
                "INSERT INTO docs (sha256, short_id, size_bytes, first_seen_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("e" * 64, "eeeeeeee", 1, now, now),
            )
            await service.db.execute_insert(
                "INSERT INTO parses (sha256, tier, page_range, status, privacy, priority, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                ("e" * 64, "flash", "1", "pending", "local", now, now),
            )
            assert await service.get_queue_length() == 0

            assert await service.backfill_queue() == 1
            assert await service.backfill_queue() == 0  # 幂等
            assert await service.get_queue_length() == 1

            task = await service.acquire_task()
            assert task is not None
            assert task["status"] == "parsing"
        finally:
            await service.db.close()

    asyncio.run(_run())


def test_services_without_shared_path_use_isolated_queues(tmp_path: Path) -> None:
    """未指定共享队列路径时, 每个服务实例使用独立临时队列, 互不可见。"""

    async def _run() -> None:
        db = DatabaseManager(str(tmp_path / "doclib_iso.db"))
        await db.initialize()
        fts = FTSManager(db)
        service_a = ParseService(
            db=db,
            fts=fts,
            config_svc=_NoRulesConfig(),
            data_dir=str(tmp_path / "data_a"),
            parse_lock_timeout_sec=1800,
        )
        service_b = ParseService(
            db=db,
            fts=fts,
            config_svc=_NoRulesConfig(),
            data_dir=str(tmp_path / "data_b"),
            parse_lock_timeout_sec=1800,
        )
        try:
            assert service_a.queue.db_path != service_b.queue.db_path
            source = _write_csv(tmp_path, "iso.csv")
            response = await service_a.request_parse(str(source), tier="flash")
            parse_id = response.wait_parse_ids[0]
            assert service_a.queue.get(ParseService.task_id_for_parse(parse_id)) is not None
            assert service_b.queue.get(ParseService.task_id_for_parse(parse_id)) is None
            assert await service_b.get_queue_length() == 0
        finally:
            await db.close()

    asyncio.run(_run())
