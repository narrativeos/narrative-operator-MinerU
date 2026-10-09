"""Process- and frontend-agnostic persistent task queue for MinerU.

Single source of truth for queued work: any number of processes (API
servers, the doclib server, standalone workers, the CLI) can submit to and
observe the same queue database.  Submitters own their payload schema; the
queue itself only stores, orders, claims and finalizes tasks.
"""

from .store import QueueStore, default_db_path, default_queue_db_path, now_ms
from .types import CANCELED, DONE, FAILED, PENDING, RUNNING, TERMINAL_STATUSES, QueueFullError, QueueTask, TaskStatus
from .worker import TaskHandler, WorkerPool

__all__ = [
    "CANCELED",
    "DONE",
    "FAILED",
    "PENDING",
    "RUNNING",
    "TERMINAL_STATUSES",
    "QueueFullError",
    "QueueStore",
    "QueueTask",
    "TaskHandler",
    "TaskStatus",
    "WorkerPool",
    "default_db_path",
    "default_queue_db_path",
    "now_ms",
]
