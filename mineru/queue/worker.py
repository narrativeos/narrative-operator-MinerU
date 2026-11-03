"""Async worker pool executing claimed queue tasks."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from .store import QueueStore
from .types import QueueTask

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
        except asyncio.CancelledError:
            await asyncio.to_thread(self.store.cancel, task.id)
            raise
        except Exception as exc:
            logger.exception("Queue worker %s failed task %s", worker_id, task.id)
            await asyncio.to_thread(self.store.fail, task.id, error_code=type(exc).__name__, error_msg=str(exc)[:500])
            return
        await asyncio.to_thread(self.store.complete, task.id, result)

    async def stop(self) -> None:
        """Cancel all workers and wait until they finish draining."""
        self._running = False
        tasks = list(self._tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []
