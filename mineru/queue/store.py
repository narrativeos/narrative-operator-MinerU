"""SQLite-backed persistent task queue (single source of truth).

Any number of processes may open the same database file: task claiming is
one atomic ``UPDATE ... RETURNING`` statement, so each task is claimed by
exactly one worker.  The module is frontend-agnostic — API servers, the
doclib server, standalone worker processes and the CLI all interact through
:class:`QueueStore` only.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, cast

from .types import CANCELED, DONE, FAILED, PENDING, RECORD_TYPE, RUNNING, TERMINAL_STATUSES, QueueFullError, QueueTask, TaskStatus

SCHEMA_VERSION = 2

DEFAULT_MAX_PENDING = 100
DEFAULT_LOCK_TIMEOUT_MS = 30_000
DEFAULT_BUSY_TIMEOUT_MS = 5000
DEFAULT_RESULT_TTL_S = 86_400

# Explicit, in-code schema steps (deterministic; no dynamic loading).
_MIGRATIONS: dict[int, list[str]] = {
    1: [
        """CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            priority INTEGER NOT NULL DEFAULT 0,
            payload TEXT NOT NULL,
            result TEXT,
            error_code TEXT,
            error_msg TEXT,
            created_at INTEGER NOT NULL,
            started_at INTEGER,
            done_at INTEGER,
            locked_at INTEGER,
            lock_owner TEXT
        )""",
        "CREATE INDEX IF NOT EXISTS idx_tasks_claim ON tasks(status, priority DESC, created_at ASC)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)",
    ],
    # jobs 镜像行曾一律落到默认行类型 `record`（旧 `update_payload` 把 type 写死），而
    # `TaskJournal` 的每一处读取都按 `parse_job` 过滤：准入上限、启动恢复、过期回收、列表与
    # queued_ahead 全部对不上自写的行。这里把带 jobs 镜像载荷（payload.job_id）的历史行补
    # 成正确类型；不带这个键的行（其他写入方）一律不动。
    2: ["UPDATE tasks SET type='parse_job' WHERE type='record' AND json_extract(payload, '$.job_id') IS NOT NULL"],
}


def now_ms() -> int:
    """Current time as epoch milliseconds."""
    return int(time.time() * 1000)


def default_db_path(base_dir: str | Path) -> Path:
    """Default queue database location under a base directory."""
    return Path(base_dir) / "queue.db"


def default_queue_db_path() -> Path:
    """Canonical shared queue database: ``$MINERU_QUEUE_DB`` or ``~/.mineru/queue.db``.

    The ``MINERU_HOME`` convention (as used by the rest of MinerU) relocates
    the base directory.  Read at call time, never at import time.
    """
    configured = os.getenv("MINERU_QUEUE_DB")
    if configured not in (None, ""):
        return Path(os.path.expanduser(configured))
    home = os.getenv("MINERU_HOME")
    base = os.path.expanduser(home) if home not in (None, "") else os.path.join(os.path.expanduser("~"), ".mineru")
    return Path(base) / "queue.db"


class QueueStore:
    """Thread- and process-safe SQLite task queue (WAL, per-operation connections).

    The store is a thin, synchronous wrapper: async callers should invoke it
    through ``asyncio.to_thread``.  ``close()`` is a compatibility no-op
    because no connection is cached.
    """

    def __init__(
        self,
        db_path: str | Path,
        *,
        max_pending: int = DEFAULT_MAX_PENDING,
        lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS,
    ) -> None:
        self.db_path = str(db_path)
        self.max_pending = max_pending
        self.lock_timeout_ms = lock_timeout_ms
        parent = os.path.dirname(os.path.abspath(self.db_path))
        os.makedirs(parent, exist_ok=True)
        self._init_schema()

    # ── lifecycle ──────────────────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA busy_timeout={DEFAULT_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS _migrations (version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL)")
            for version in sorted(_MIGRATIONS):
                cursor = conn.execute("SELECT 1 FROM _migrations WHERE version=?", (version,))
                if cursor.fetchone() is None:
                    for sql in _MIGRATIONS[version]:
                        conn.execute(sql)
                    conn.execute("INSERT INTO _migrations (version, applied_at) VALUES (?, ?)", (version, now_ms()))
            conn.commit()
        finally:
            conn.close()

    def close(self) -> None:
        """Compatibility no-op: connections are per-operation."""

    # ── submit / claim ─────────────────────────────────────────────

    def submit(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        task_id: str | None = None,
        priority: int = 0,
    ) -> str:
        """Enqueue a task and return its id.

        Raises :class:`QueueFullError` when the pending count has reached
        ``max_pending``.  The check-then-insert is not atomic across
        processes, so the cap is a soft limit.
        """
        task_id = task_id or f"task_{uuid.uuid4().hex[:24]}"
        now = now_ms()
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM tasks WHERE status=?", (PENDING,)).fetchone()
            if row["cnt"] >= self.max_pending:
                raise QueueFullError(row["cnt"], self.max_pending)
            conn.execute(
                "INSERT INTO tasks (id, type, status, priority, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, task_type, PENDING, priority, json.dumps(payload, ensure_ascii=False), now),
            )
            conn.commit()
        finally:
            conn.close()
        return task_id

    def claim(self, owner: str, task_type: str | None = None) -> QueueTask | None:
        """Atomically claim the highest-priority pending task for ``owner``.

        ``task_type`` restricts the claim to one task type (shared queues hold
        several types; each consumer only claims its own).  Ordering is
        ``priority DESC, created_at ASC``.  The single ``UPDATE ... RETURNING``
        statement is exclusive across processes: exactly one claimer wins each
        row.
        """
        now = now_ms()
        conn = self._connect()
        try:
            if task_type is None:
                cursor = conn.execute(
                    "UPDATE tasks SET status=?, started_at=?, locked_at=?, lock_owner=? "
                    "WHERE id = (SELECT id FROM tasks WHERE status=? ORDER BY priority DESC, created_at ASC LIMIT 1) "
                    "RETURNING *",
                    (RUNNING, now, now, owner, PENDING),
                )
            else:
                cursor = conn.execute(
                    "UPDATE tasks SET status=?, started_at=?, locked_at=?, lock_owner=? "
                    "WHERE id = (SELECT id FROM tasks WHERE status=? AND type=? "
                    "ORDER BY priority DESC, created_at ASC LIMIT 1) "
                    "RETURNING *",
                    (RUNNING, now, now, owner, PENDING, task_type),
                )
            row = cursor.fetchone()
            conn.commit()
        finally:
            conn.close()
        return self._row_to_task(row) if row is not None else None


    def update_payload(
        self, task_id: str, payload: dict[str, Any], *, status: str | None = None, task_type: str = RECORD_TYPE
    ) -> None:
        """Replace a task's payload (and optionally its queue status).

        For long-running owners that mutate task state over time.  The row is
        created when missing so a late update never loses data.  Terminal
        statuses are sticky: a non-terminal status never overwrites them, and
        a terminal status always wins.

        ``task_type`` only matters when the row is missing: callers that read
        rows back through a type filter must pass the same type here, otherwise
        the rows they write are invisible to their own queries.
        """
        now = now_ms()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO tasks (id, type, status, priority, payload, created_at) VALUES (?, ?, 'pending', 0, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                (task_id, task_type, json.dumps(payload, ensure_ascii=False), now),
            )
            if status is not None:
                terminal = 1 if status in (DONE, FAILED, CANCELED) else 0
                conn.execute(
                    "UPDATE tasks SET status=? WHERE id=? AND (status NOT IN (?, ?, ?) OR ?)",
                    (status, task_id, DONE, FAILED, CANCELED, terminal),
                )
            conn.commit()
        finally:
            conn.close()

    def pending_count(self, task_type: str | None = None) -> int:
        """Number of pending tasks, optionally restricted to one task type."""
        conn = self._connect()
        try:
            if task_type is None:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM tasks WHERE status=?", (PENDING,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM tasks WHERE status=? AND type=?", (PENDING, task_type)
                ).fetchone()
        finally:
            conn.close()
        return row["cnt"]

    def bump_priority(self, task_id: str, priority: int) -> bool:
        """Raise a pending task's priority.  Returns True when the task was updated."""
        conn = self._connect()
        try:
            cursor = conn.execute(
                "UPDATE tasks SET priority=? WHERE id=? AND status=? AND priority < ? RETURNING id",
                (priority, task_id, PENDING, priority),
            )
            changed = cursor.fetchone() is not None
            conn.commit()
        finally:
            conn.close()
        return changed

    # ── terminal transitions ───────────────────────────────────────

    def complete(self, task_id: str, result: dict[str, Any] | None = None) -> None:
        """Mark a running task done.  No-op if the task was canceled meanwhile."""
        self._finish(task_id, DONE, result=result)

    def fail(self, task_id: str, *, error_code: str, error_msg: str | None = None) -> None:
        """Mark a running task failed.  No-op if the task was canceled meanwhile."""
        self._finish(task_id, FAILED, error_code=error_code, error_msg=error_msg)

    def _finish(
        self,
        task_id: str,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_msg: str | None = None,
    ) -> None:
        now = now_ms()
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE tasks SET status=?, done_at=?, locked_at=NULL, lock_owner=NULL, result=?, error_code=?, error_msg=? "
                "WHERE id=? AND status=?",
                (
                    status,
                    now,
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    error_code,
                    error_msg,
                    task_id,
                    RUNNING,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def cancel(self, task_id: str) -> bool:
        """Cancel a pending or running task.  Returns True when canceled."""
        now = now_ms()
        conn = self._connect()
        try:
            cursor = conn.execute(
                "UPDATE tasks SET status=?, done_at=?, locked_at=NULL, lock_owner=NULL "
                "WHERE id=? AND status IN (?, ?) RETURNING id",
                (CANCELED, now, task_id, PENDING, RUNNING),
            )
            changed = cursor.fetchone() is not None
            conn.commit()
        finally:
            conn.close()
        return changed

    # ── observation ────────────────────────────────────────────────

    def delete(self, task_id: str) -> bool:
        """Delete one task row.  Returns True when a row was removed."""
        conn = self._connect()
        try:
            cursor = conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()

    def get(self, task_id: str) -> QueueTask | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        finally:
            conn.close()
        return self._row_to_task(row) if row is not None else None

    def list(self, *, status: str | None = None, limit: int = 100, task_type: str | None = None) -> list[QueueTask]:
        """List tasks, newest first, optionally filtered by status and task type."""
        conn = self._connect()
        try:
            if task_type is None and status is None:
                rows = conn.execute("SELECT * FROM tasks ORDER BY created_at DESC, id ASC LIMIT ?", (limit,)).fetchall()
            elif task_type is None:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status=? ORDER BY created_at DESC, id ASC LIMIT ?", (status, limit)
                ).fetchall()
            elif status is None:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE type=? ORDER BY created_at DESC, id ASC LIMIT ?", (task_type, limit)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status=? AND type=? ORDER BY created_at DESC, id ASC LIMIT ?",
                    (status, task_type, limit),
                ).fetchall()
        finally:
            conn.close()
        return [self._row_to_task(row) for row in rows]

    def counts(self) -> dict[str, int]:
        """Per-status task counts plus a ``total`` key."""
        conn = self._connect()
        try:
            rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM tasks GROUP BY status").fetchall()
        finally:
            conn.close()
        out: dict[str, int] = {PENDING: 0, RUNNING: 0, DONE: 0, FAILED: 0, CANCELED: 0}
        for row in rows:
            out[row["status"]] = row["cnt"]
        out["total"] = sum(out.values())
        return out

    def queued_ahead(self, task_id: str) -> int:
        """Number of pending tasks of the same type strictly ahead of ``task_id`` (priority, then age)."""
        task = self.get(task_id)
        if task is None or task.status != PENDING:
            return 0
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM tasks WHERE status=? AND type=? "
                "AND (priority > ? OR (priority = ? AND created_at < ?))",
                (PENDING, task.type, task.priority, task.priority, task.created_at),
            ).fetchone()
        finally:
            conn.close()
        return row["cnt"]

    # ── maintenance ────────────────────────────────────────────────

    def reclaim_stale(self) -> int:
        """Reset running tasks whose lock is older than ``lock_timeout_ms`` back to pending."""
        cutoff = now_ms() - self.lock_timeout_ms
        conn = self._connect()
        try:
            cursor = conn.execute(
                "UPDATE tasks SET status=?, locked_at=NULL, lock_owner=NULL "
                "WHERE status=? AND locked_at IS NOT NULL AND locked_at < ? RETURNING id",
                (PENDING, RUNNING, cutoff),
            )
            rows = cursor.fetchall()
            conn.commit()
            return len(rows)
        finally:
            conn.close()

    def cleanup(self, ttl_s: int = DEFAULT_RESULT_TTL_S) -> int:
        """Delete terminal tasks whose ``done_at`` is older than ``ttl_s`` seconds."""
        cutoff = now_ms() - ttl_s * 1000
        placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
        conn = self._connect()
        try:
            cursor = conn.execute(
                f"DELETE FROM tasks WHERE status IN ({placeholders}) AND done_at < ? RETURNING id",
                (*sorted(TERMINAL_STATUSES), cutoff),
            )
            rows = cursor.fetchall()
            conn.commit()
            return len(rows)
        finally:
            conn.close()

    # ── row mapping ────────────────────────────────────────────────

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> QueueTask:
        def _json(value: str | None) -> dict[str, Any] | None:
            if value is None:
                return None
            try:
                loaded = json.loads(value)
            except json.JSONDecodeError:
                return None
            return loaded if isinstance(loaded, dict) else {}

        return QueueTask(
            id=row["id"],
            type=row["type"],
            status=cast(TaskStatus, row["status"]),
            priority=row["priority"],
            payload=_json(row["payload"]) or {},
            result=_json(row["result"]),
            error_code=row["error_code"],
            error_msg=row["error_msg"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            done_at=row["done_at"],
            locked_at=row["locked_at"],
            lock_owner=row["lock_owner"],
        )
