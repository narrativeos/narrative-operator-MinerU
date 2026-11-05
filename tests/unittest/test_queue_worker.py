"""Unit tests for mineru.queue.WorkerPool."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mineru.queue import QueueStore, WorkerPool
from mineru.queue.types import CANCELED, DONE, FAILED, PENDING, RUNNING, QueueTask


def _store(tmp_path: Path) -> QueueStore:
    return QueueStore(str(tmp_path / "queue.db"))


async def _wait_until(predicate: Callable[[], bool], timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met within timeout")
        await asyncio.sleep(0.01)


def test_worker_executes_handlers_and_completes(tmp_path: Path) -> None:
    async def _run() -> None:
        store = _store(tmp_path)
        seen: list[str] = []

        async def handle(task: QueueTask) -> dict[str, Any] | None:
            seen.append(task.id)
            return {"echo": task.payload}

        pool = WorkerPool(store, {"demo": handle}, num_workers=2, idle_poll_s=0.01)
        store.submit("demo", {"n": 1}, task_id="a")
        store.submit("demo", {"n": 2}, task_id="b")
        await pool.run()
        await _wait_until(lambda: store.counts()[PENDING] == 0 and store.counts()[DONE] == 2)
        await pool.stop()
        assert sorted(seen) == ["a", "b"]
        for task in store.list():
            assert task.status == DONE
            assert task.result is not None and "echo" in task.result

    asyncio.run(_run())


def test_worker_failure_marks_failed(tmp_path: Path) -> None:
    async def _run() -> None:
        store = _store(tmp_path)

        async def handle(task: QueueTask) -> dict[str, Any] | None:
            raise ValueError("boom")

        pool = WorkerPool(store, {"demo": handle}, idle_poll_s=0.01)
        store.submit("demo", {}, task_id="t1")
        await pool.run()
        await _wait_until(lambda: store.counts()[FAILED] == 1)
        await pool.stop()
        task = store.get("t1")
        assert task is not None
        assert task.status == FAILED
        assert task.error_code == "ValueError"
        assert task.error_msg == "boom"

    asyncio.run(_run())


def test_worker_does_not_claim_unknown_types(tmp_path: Path) -> None:
    async def _run() -> None:
        store = _store(tmp_path)

        async def handle(task: QueueTask) -> dict[str, Any] | None:
            return None

        pool = WorkerPool(store, {"known": handle}, idle_poll_s=0.01)
        store.submit("unknown-type", {}, task_id="t1")
        store.submit("known", {}, task_id="t2")
        await pool.run()
        await _wait_until(lambda: store.counts()[DONE] == 1)
        # Give the pool several idle cycles; it must never touch foreign types.
        await asyncio.sleep(0.2)
        await pool.stop()
        foreign = store.get("t1")
        assert foreign is not None
        assert foreign.status == PENDING
        assert foreign.lock_owner is None
        assert store.counts()[FAILED] == 0

    asyncio.run(_run())


def test_worker_dispatches_by_type(tmp_path: Path) -> None:
    async def _run() -> None:
        store = _store(tmp_path)
        calls: dict[str, int] = {}

        async def handle_one(task: QueueTask) -> dict[str, Any] | None:
            calls["one"] = calls.get("one", 0) + 1
            return {"tag": "one"}

        async def handle_two(task: QueueTask) -> dict[str, Any] | None:
            calls["two"] = calls.get("two", 0) + 1
            return {"tag": "two"}

        pool = WorkerPool(store, {"one": handle_one, "two": handle_two}, idle_poll_s=0.01)
        store.submit("one", {}, task_id="a")
        store.submit("two", {}, task_id="b")
        await pool.run()
        await _wait_until(lambda: store.counts()[DONE] == 2)
        await pool.stop()
        assert calls == {"one": 1, "two": 1}
        assert store.get("a").result == {"tag": "one"}
        assert store.get("b").result == {"tag": "two"}

    asyncio.run(_run())


def test_cancel_wins_over_late_complete(tmp_path: Path) -> None:
    async def _run() -> None:
        store = _store(tmp_path)

        async def handle(task: QueueTask) -> dict[str, Any] | None:
            await asyncio.sleep(0.2)
            return {"late": True}

        pool = WorkerPool(store, {"demo": handle}, idle_poll_s=0.01)
        store.submit("demo", {}, task_id="t1")
        await pool.run()
        await _wait_until(lambda: (lambda t: t is not None and t.status == RUNNING)(store.get("t1")))
        assert store.cancel("t1") is True
        await _wait_until(lambda: (lambda t: t is not None and t.status == CANCELED)(store.get("t1")))
        await pool.stop()
        task = store.get("t1")
        assert task is not None
        assert task.status == CANCELED
        assert task.result is None

    asyncio.run(_run())


def test_stop_cancels_inflight_task(tmp_path: Path) -> None:
    async def _run() -> None:
        store = _store(tmp_path)

        async def handle(task: QueueTask) -> dict[str, Any] | None:
            await asyncio.sleep(30)
            return None

        pool = WorkerPool(store, {"demo": handle}, idle_poll_s=0.01)
        store.submit("demo", {}, task_id="t1")
        await pool.run()
        await _wait_until(lambda: (lambda t: t is not None and t.status == RUNNING)(store.get("t1")))
        started = time.monotonic()
        await pool.stop()
        assert time.monotonic() - started < 5
        task = store.get("t1")
        assert task is not None
        assert task.status == CANCELED

    asyncio.run(_run())


def test_stop_cancels_inflight_task_repeatedly(tmp_path: Path) -> None:
    """被打断的任务必须每轮都把 canceled 落库。

    取消落在哪个 await 上是时机问题，不能在已取消的协程里 await 落库；这里连跑多轮，
    防止退化成“有时能落库”的假绿。
    """

    async def _one(round_dir: Path) -> str:
        store = _store(round_dir)

        async def handle(_task: QueueTask) -> None:
            await asyncio.sleep(30)

        pool = WorkerPool(store, {"demo": handle}, idle_poll_s=0.01)
        store.submit("demo", {}, task_id="t")
        await pool.run()
        await _wait_until(lambda: (lambda t: t is not None and t.status == RUNNING)(store.get("t")))
        await pool.stop()
        task = store.get("t")
        return str(task.status) if task is not None else "missing"

    for index in range(8):
        assert asyncio.run(_one(tmp_path / f"round{index}")) == CANCELED, f"round {index}"
