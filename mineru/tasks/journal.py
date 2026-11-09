# Copyright (c) Opendatalab. All rights reserved.
"""TaskStore 的记录镜像与准入（ADR-0041 D1-d 选项 B）。

Tasks 内核是内存态，而 fork 的 jobs 一直有三项对外保证：跨重启可查、过载准入、
排队可见性。这一层把这三项补齐，同时**不引入第二套状态机**：

* 唯一的运行状态仍然只在 ``TaskStore``；journal 只被单向写入，任何执行决策都不读它。
* 存储复用 ``mineru.queue.QueueStore``（fork 已有的 SQLite 队列存储），因此不新增存储实现，
  也不再往 ``api_server.py`` 这类上游冲突热点里塞持久化代码。
* 重启恢复的语义与 fork 现状一致：重启前未终结的记录（``running`` 与还没开始的 ``pending``）
  都标成 ``failed(server_restarted)``（无法安全续跑）供查询；**不**做 pending 重排续跑。

准入上限是软限制（与 ``QueueStore.submit`` 一致，检查与写入非跨进程原子）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..queue import QueueFullError, QueueStore, default_queue_db_path
from ..queue.types import CANCELED, DONE, FAILED, PENDING, RUNNING, QueueTask
from .contracts import TaskFileInput, UploadTaskOptions
from .service import TaskRecord

# 与 fork 现有 jobs 队列同名，跨重启记录因此落在同一批行上。
JOB_TASK_TYPE = "parse_job"
RESTART_ERROR_CODE = "server_restarted"
RESTART_ERROR_MESSAGE = "Server restarted while the job was running"
# 还没开始的作业不能写成“was running”；错码同一个，只是描述分开。
RESTART_ERROR_MESSAGE_QUEUED = "Server restarted before the job started"

# Tasks 状态 → 队列状态。终态用队列自身的终态，便于队列侧统计。
TERMINAL_QUEUE_STATUSES = frozenset({DONE, FAILED, CANCELED})

TASK_TO_QUEUE_STATUS: dict[str, str] = {
    "waiting-file": PENDING,
    "pending": PENDING,
    "running": RUNNING,
    "completed": DONE,
    "partial": DONE,
    "failed": FAILED,
    "canceled": CANCELED,
}

TERMINAL_TASK_STATUSES: frozenset[str] = frozenset({"completed", "partial", "failed", "canceled"})


@dataclass(frozen=True)
class JournalRecord:
    """重启后仍可查询到的 jobs 记录（只读，不含运行态）。"""

    task_id: str
    status: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    error_code: str | None
    error_message: str | None
    payload: dict[str, Any]

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_TASK_STATUSES


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_payload(record: TaskRecord) -> dict[str, Any]:
    """把任务记录的可查询部分固化成镜像载荷。"""
    return {
        "job_id": record.id,
        "status": record.status,
        "created_at": record.created_at,
        "started_at": None,
        "finished_at": None,
        "tier": record.options.tier,
        "ocr_mode": record.options.ocr_mode,
        "output_formats": list(record.options.output_formats),
        "artifact_formats": list(record.options.artifact_formats),
        "file_count": len(record.inputs),
        "file_names": [item.file_name for item in record.inputs],
        "error_code": None,
        "error_message": None,
    }


class TaskJournal:
    """jobs 记录的镜像写入、准入与重启恢复。"""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        max_pending: int = 100,
        retention_seconds: int | None = None,
    ) -> None:
        path = Path(db_path) if db_path is not None else default_queue_db_path()
        self._queue = QueueStore(str(path), max_pending=max_pending)
        self._retention_seconds = retention_seconds
        self.max_pending = max_pending
        self.db_path = str(self._queue.db_path)

    def check_capacity(self) -> None:
        """建任务前的准入检查；超限抛 :class:`QueueFullError`（路由侧转 429 queue_full）。

        task_id 由 ``TaskStore.create`` 生成，所以占位只能在建成后写；容量检查因此前置，
        超限时根本不会创建任务。检查与写入非跨进程原子，上限是软限制（与队列一致）。
        """
        if self._queue.pending_count(task_type=JOB_TASK_TYPE) >= self.max_pending:
            raise QueueFullError(self._queue.pending_count(task_type=JOB_TASK_TYPE), self.max_pending)

    def reserve(self, task_id: str, options: UploadTaskOptions, inputs: list[TaskFileInput]) -> None:
        """接单前占位；超过上限抛 :class:`QueueFullError`（路由侧转 429）。

        任务记录此时还不存在，所以载荷由选项与清单就地构造，后续由 :meth:`update` 补写。
        """
        self._queue.submit(
            JOB_TASK_TYPE,
            {
                "job_id": task_id,
                "status": "pending",
                "created_at": _now_iso(),
                "started_at": None,
                "finished_at": None,
                "tier": options.tier,
                "ocr_mode": options.ocr_mode,
                "output_formats": list(options.output_formats),
                "artifact_formats": list(options.artifact_formats),
                "file_count": len(inputs),
                "file_names": [item.file_name for item in inputs],
                "error_code": None,
                "error_message": None,
            },
            task_id=task_id,
        )

    def release(self, task_id: str) -> None:
        """接单后同请求内即失败时回收镜像行，避免留下永不到达终态的 pending。"""
        self._queue.cancel(task_id)

    def update(self, record: TaskRecord) -> None:
        """把 ``TaskStore`` 的当前状态镜像下来；终态先转换、再同步载荷。

        顺序是有意的：先做队列侧的终态转换（此时行仍是 pending/running，才落得到
        ``done_at``），再用 ``update_payload`` 同步载荷——队列的终态是粘性的，载荷同步不会
        把状态往回带，所以重复镜像幂等、迟到的非终态写入也不会覆盖终态。
        """
        payload = dict(record_payload(record))
        payload["status"] = record.status
        payload["started_at"] = _first_started_at(record)
        payload["finished_at"] = record.finished_at
        error = record.error if isinstance(record.error, dict) else {}
        payload["error_code"] = error.get("code")
        payload["error_message"] = error.get("message")

        if record.status == "failed":
            self._queue.fail(
                record.id,
                error_code=str(payload["error_code"] or "parse_failed"),
                error_msg=payload["error_message"],
            )
        elif record.status == "canceled":
            self._queue.cancel(record.id)
        elif record.status in TERMINAL_TASK_STATUSES:
            self._queue.complete(record.id)
        self._queue.update_payload(
            record.id,
            payload,
            status=TASK_TO_QUEUE_STATUS.get(record.status, PENDING),
            task_type=JOB_TASK_TYPE,
        )

    def get(self, task_id: str) -> JournalRecord | None:
        self.collect_expired()
        task = self._queue.get(task_id)
        if task is None or task.type != JOB_TASK_TYPE:
            return None
        payload = dict(task.payload or {})
        return JournalRecord(
            task_id=task.id,
            status=_task_status(task, payload),
            created_at=str(payload.get("created_at") or ""),
            started_at=payload.get("started_at"),
            finished_at=payload.get("finished_at") or _iso_from_ms(task.done_at),
            error_code=payload.get("error_code") or task.error_code,
            error_message=payload.get("error_message") or task.error_msg,
            payload=payload,
        )

    def list_records(self, *, limit: int = 1000) -> list[JournalRecord]:
        self.collect_expired()
        """镜像里的记录，按创建时间倒序；用于列出重启前已结束的 jobs。"""
        return [self.get(task.id) for task in self._queue.list(task_type=JOB_TASK_TYPE, limit=limit) if self.get(task.id)]

    def queued_ahead(self, task_id: str) -> int:
        """与 fork 的 ``queued_ahead`` 同义：同类型中严格排在前面的待排数。"""
        return self._queue.queued_ahead(task_id)

    def counts(self) -> dict[str, int]:
        """监控页用的 ``{pending, running}``；镜像行不代表执行决策。"""
        rows = self._queue.counts()
        return {"pending": int(rows.get(PENDING, 0)), "running": int(rows.get(RUNNING, 0))}

    def recover(self) -> int:
        """启动时把重启前未终结的镜像记录标成 ``failed(server_restarted)``。

        非终态行必须扫干净：``TaskStore`` 是内存态，重启后镜像里没有任何行还有执行体。只扫
        ``running`` 是不够的——留下的 ``pending`` 行在 jobs 面会永远显示 pending，因为不是终态所以
        :meth:`collect_expired` 永不回收，又继续计入 ``pending_count``，于是反复重启会把
        ``max_pending`` 的准入名额越吃越少直至始终 429。两类都标中断而不重排。

        扫描范围是整个队列文件，与上游 ``JobStore._recover_interrupted`` 同形：多进程共用同一份
        jobs 库时，后启动的那个会把先启动者尚未终结的记录一并标断（jobs 默认部署是单进程）。
        """
        changed = 0
        for status, message in ((RUNNING, RESTART_ERROR_MESSAGE), (PENDING, RESTART_ERROR_MESSAGE_QUEUED)):
            for task in self._queue.list(status=status, limit=10_000, task_type=JOB_TASK_TYPE):
                # pending 行没进过 running，队列的 fail 对它是 no-op；靠 update_payload 推终态。
                self._queue.fail(task.id, error_code=RESTART_ERROR_CODE, error_msg=message)
                payload = dict(task.payload or {})
                payload["status"] = "failed"
                payload["error_code"] = RESTART_ERROR_CODE
                payload["error_message"] = message
                payload["finished_at"] = payload.get("finished_at") or _now_iso()
                self._queue.update_payload(task.id, payload, status=FAILED, task_type=JOB_TASK_TYPE)
                changed += 1
        return changed

    def collect_expired(self) -> int:
        """按保留期回收终态镜像行，返回删除条数。

        ``TaskStore`` 的记录会到期，镜像不会自动跟上：不回收的话镜像表无上限增长，
        jobs 面还能查到早已过期的任务（Tasks 面此时已经 404，两个面对外不一致）。
        到期判据优先取镜像 payload 里的 ``finished_at``（TaskStore 写入的任务终态时间），
        没有再退回队列自身的 ``done_at``。只用 ``done_at`` 是不够的：镜像的行不一定被 worker
        领取过，没进入过 running 就没有 done_at，这类终态行会永远留着。未到期或非终态的行原样保留。
        """
        if not self._retention_seconds:
            return 0
        cutoff_ms = int(time.time() * 1000) - self._retention_seconds * 1000
        removed = 0
        for task in self._queue.list(task_type=JOB_TASK_TYPE, limit=10_000):
            finished_ms = _finished_ms(task)
            if task.status in TERMINAL_QUEUE_STATUSES and finished_ms is not None and finished_ms <= cutoff_ms:
                removed += int(self._queue.delete(task.id))
        return removed

    def close(self) -> None:
        self._queue.close()


def _finished_ms(task: QueueTask) -> int | None:
    """终态时刻（epoch 毫秒）：先看镜像写的 finished_at，再退回队列的 done_at。"""
    raw = task.payload.get("finished_at") if isinstance(task.payload, dict) else None
    if isinstance(raw, str):
        try:
            return int(datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() * 1000)
        except ValueError:
            pass
    elif isinstance(raw, (int, float)):
        return int(raw * 1000) if raw < 10**12 else int(raw)
    return task.done_at


def _first_started_at(record: TaskRecord) -> str | None:
    for state in record.file_states:
        if state.execution is not None and state.execution.started_at:
            return state.execution.started_at
    return None


def _task_status(task: QueueTask, payload: dict[str, Any]) -> str:
    """队列行的终态是权威；非终态时取载荷里最后写入的 Tasks 状态。"""
    if task.status in (DONE, FAILED, CANCELED):
        carried = str(payload.get("status") or "")
        if task.status == DONE and carried in {"completed", "partial"}:
            return carried
        if task.status == DONE:
            return "completed"
        if task.status == CANCELED:
            return "canceled"
        return "failed"
    if task.status == RUNNING:
        return "running"
    return str(payload.get("status") or "pending")


def _queue_status_to_task_status(status: str) -> str:
    for task_status, queue_status in TASK_TO_QUEUE_STATUS.items():
        if queue_status == status:
            return task_status
    return "failed"


def default_job_db_path() -> Path:
    """jobs 镜像库的默认位置，与共享队列同源：`$MINERU_QUEUE_DB` / `$MINERU_HOME` / `~/.mineru/queue.db`。

    服务入口与 CLI 都从这里取默认路径，而不是自己去导 `mineru.queue`：jobs 侧因此只有
    journal 这一处引用共享队列，要换后端或抬成可选后端只需改这一个模块。
    """
    return default_queue_db_path()


def _iso_from_ms(value: int | None) -> str | None:
    if not value:
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(value / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = [
    "JOB_TASK_TYPE",
    "RESTART_ERROR_CODE",
    "RESTART_ERROR_MESSAGE",
    "RESTART_ERROR_MESSAGE_QUEUED",
    "TASK_TO_QUEUE_STATUS",
    "JournalRecord",
    "TERMINAL_TASK_STATUSES",
    "QueueFullError",
    "TaskJournal",
    "default_job_db_path",
    "record_payload",
]
