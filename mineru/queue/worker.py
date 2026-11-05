"""Async worker pool executing claimed queue tasks."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from .store import QueueStore
from .types import QueueTask, RUNNING

logger = logging.getLogger("mineru.queue.worker")

TaskHandler = Callable[[QueueTask], Awaitable[dict[str, Any] | None]]


class WorkerPool:
    """Runs ``num_workers`` async workers claiming tasks from a shared store.

    ``handlers`` is an explicit task-type to handler mapping (deterministic;
    no runtime registration).  Tasks whose type has no registered handler are
    failed with ``error_code="no_handler"`` instead of crashing the loop.
    """

    def __init__(
        self,
        store: QueueStore,
        handlers: dict[str, TaskHandler],
        *,
        num_workers: int = 1,
        owner: str | None = None,
        idle_poll_s: float = 0.5,
    ) -> None:
        self.store = store
        self.handlers = dict(handlers)
        self.num_workers = max(1, num_workers)
        self.owner = owner or f"worker-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.idle_poll_s = idle_poll_s
        self._tasks: list[asyncio.Task[None]] = []
        self._running = False

    async def run(self) -> None:
        """Start the worker loops (non-blocking)."""
        if self._running:
            return
        self._running = True
        self._tasks = []
        for index in range(self.num_workers):
            self._tasks.append(asyncio.create_task(self._worker(index), name=f"queue-worker-{index}"))

    async def _worker(self, worker_id: int) -> None:
        while self._running:
            task = await self._claim_any(worker_id)
            if task is None:
                await asyncio.sleep(self.idle_poll_s)
                continue
            await self._execute(worker_id, task)

    async def _claim_any(self, worker_id: int) -> QueueTask | None:
        """Claim the next task of a registered type only.

        The shared queue holds several task types; claiming without a type
        filter would let this pool steal tasks it cannot handle and fail
        them with ``no_handler``, violating the queue's type-isolation
        invariant.  Each registered type is claimed in turn.
        """
        try:
            await asyncio.to_thread(self.store.reclaim_stale)
            for task_type in self.handlers:
                task = await asyncio.to_thread(self.store.claim, self.owner, task_type)
                if task is not None:
                    return task
            return None
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Queue worker %s claim error", worker_id)
            return None

    async def _execute(self, worker_id: int, task: QueueTask) -> None:
        handler = self.handlers.get(task.type)
        if handler is None:
            error_msg = f"No handler registered for task type {task.type!r}"
            await asyncio.to_thread(self.store.fail, task.id, error_code="no_handler", error_msg=error_msg)
            return
        try:
            result = await handler(task)
        except Exception as exc:
            logger.exception("Queue worker %s failed task %s", worker_id, task.id)
            await asyncio.to_thread(self.store.fail, task.id, error_code=type(exc).__name__, error_msg=str(exc)[:500])
            return
        await asyncio.to_thread(self.store.complete, task.id, result)

    def _cancel_orphan_claims(self) -> int:
        """把本 pool 已 claim 但未跑完的任务标为 canceled（同步，给 stop() 用）。

        被取消的 worker 无法自己落库：在已取消的协程里再次 await 只会立刻再抛一次
        CancelledError。取消落在“刚 claim 到 / 还没进 handler”的窗口时尤其容易丢，
        任务会停在 running 直到 reclaim_stale 才回队，因此由未取消的 stop() 扫一遍 owner。
        """
        canceled = 0
        for task in self.store.list(status=RUNNING, limit=10_000):
            if task.lock_owner != self.owner:
                continue
            if self.store.cancel(task.id):
                canceled += 1
        return canceled

    async def stop(self) -> None:
        """Cancel all workers, mark interrupted tasks canceled and drain.

        Marking happens here rather than in the cancelled worker: that coroutine
        is being cancelled and cannot await the write, and a cancellation that
        lands between claim and handler would otherwise leave the row ``running``
        until :meth:`QueueStore.reclaim_stale` puts it back.
        """
        self._running = False
        tasks = list(self._tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []
        await asyncio.to_thread(self._cancel_orphan_claims)
