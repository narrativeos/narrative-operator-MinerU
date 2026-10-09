"""Shared types for the MinerU task queue."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

TaskStatus = Literal["pending", "running", "done", "failed", "canceled"]

PENDING: str = "pending"
RUNNING: str = "running"
DONE: str = "done"
FAILED: str = "failed"
CANCELED: str = "canceled"

TERMINAL_STATUSES: frozenset[str] = frozenset({DONE, FAILED, CANCELED})


class QueueFullError(RuntimeError):
    """Raised by ``QueueStore.submit`` when the pending queue has reached ``max_pending``."""

    def __init__(self, pending: int, max_pending: int) -> None:
        self.pending = pending
        self.max_pending = max_pending
        super().__init__(f"queue is full: {pending} pending task(s), max_pending={max_pending}")


@dataclass
class QueueTask:
    """One task row in the queue database.

    ``payload`` is the submitter's opaque JSON object; ``result`` is the
    handler's JSON result once the task is done.  Timestamps are epoch
    milliseconds.
    """

    id: str
    type: str
    status: TaskStatus
    priority: int
    payload: dict[str, Any]
    result: dict[str, Any] | None
    error_code: str | None
    error_msg: str | None
    created_at: int
    started_at: int | None
    done_at: int | None
    locked_at: int | None
    lock_owner: str | None
