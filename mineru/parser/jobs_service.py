# Copyright (c) Opendatalab. All rights reserved.
"""jobs 面向外的服务层：Tasks 内核之上的唯一读写口（ADR-0041 F1）。

设计约束：

* **只有一个状态机**。运行状态一律来自 ``TaskStore``（其下是 ``ApiTaskBackend`` →
  ``ExecutionStore``）；本模块不保存任务、不排执行队列，只做接单映射、准入、投影与镜像写入。
* 准入、跨重启可查与排队可见性来自 :class:`mineru.tasks.journal.TaskJournal`；
  本模块永远不从 journal 读执行决策，journal 也不能反过来驱动执行。
* 对 ``TaskStore`` 私有登记表的读取集中在 :func:`live_records` 一处，方便上游改名时定位。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from starlette.datastructures import State
from starlette.requests import Request

from ..tasks.errors import ApiServerError as TaskApiServerError
from ..tasks.journal import JournalRecord, TaskJournal
from ..tasks.service import TaskRecord, TaskStore
from . import jobs_bridge, jobs_projection
from .api_errors import _raise_api_error

# 与 ApiTaskBackend.owner_scope 一致：本地服务只有一层调用方作用域。
OWNER_SCOPE = "local"

def task_store(state: State) -> TaskStore:
    return state.task_store


def task_journal(state: State) -> TaskJournal:
    return state.task_journal


def _mirror(state: State, records: list[TaskRecord]) -> None:
    """把观察到的状态写回镜像（只前进不回退）。

    镜像是投影而不是状态机，因此写入发生在“有人观察”时：jobs 详情、列表与监控页都是
    轮询入口，写入有界；队列侧的终态是粘性的，迟到的非终态写不会把状态往回带。
    """
    journal = task_journal(state)
    for record in records:
        journal.update(record)


def live_records(state: State) -> list[TaskRecord]:
    """``TaskStore`` 里的在册任务；集中一处读私有登记表，改名时只需改这里。"""
    return list(task_store(state)._records.values())


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _matches_status(job_status: str, wanted: set[str]) -> bool:
    return not wanted or job_status in wanted


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


async def submit(request: Request, body: Any, *, tier: str) -> TaskRecord:
    """接单：准入 → 写方向映射 → ``TaskStore.create``；失败回收准入占位。

    调用方（路由）负责 jobs 面独有的前置校验：页范围规范化、translate 凭据、输出格式权限、
    tier 归一与来源策略。这里只保证「要么建成功，要么不留占位」。
    """
    state = request.app.state
    store = task_store(state)
    journal = task_journal(state)
    file_store = state.file_store
    options = jobs_bridge.options_from_job_request(body, tier=tier)
    inputs = await jobs_bridge.inputs_from_job_request(
        body,
        file_store,
        allow_local_source=state.allow_local_source,
        max_inline_bytes=state.max_inline_bytes,
    )
    # 准入前置：task_id 由 TaskStore.create 生成，占位只能建成后写，
    # 所以容量在创建前判定，超限时根本不会建任务。
    journal.check_capacity()
    # 导入环：task_backend 需要 api_server 的执行原语，因此后端在接单处按需引入。
    from .task_backend import ApiTaskBackend

    record = await store.create(ApiTaskBackend(request), options, inputs)
    journal.update(record)
    return record


def get_record(state: State, job_id: str) -> tuple[TaskRecord | None, JournalRecord | None]:
    """在册任务优先；只有重启丢失的任务才落到 journal 镜像（跨重启可查）。"""
    try:
        record = task_store(state).lookup(job_id, OWNER_SCOPE)
    except TaskApiServerError as exc:
        if exc.status_code != 404:
            raise
        return None, task_journal(state).get(job_id)
    _mirror(state, [record])
    return record, None


async def cancel(state: State, job_id: str) -> str:
    """取消在册任务；镜像里的终态记录返回 409，未知任务返回 404。"""
    store = task_store(state)
    journal = task_journal(state)
    try:
        record = store.lookup(job_id, OWNER_SCOPE)
    except TaskApiServerError:
        mirror = journal.get(job_id)
        if mirror is not None:
            _raise(409, "job_already_terminal", f"Job {job_id} is already {mirror.status}")
        _raise(404, "job_not_found", f"Job {job_id} not found")
    if record.status in jobs_projection.TERMINAL_TASK_STATUSES:
        _raise(409, "job_already_terminal", f"Job {job_id} is already {record.status}")
    await store.cancel(record)
    journal.update(record)
    return _now_iso()


def live_job_items(state: State) -> list[dict[str, Any]]:
    """在任务与镜像记录上的 jobs 列表项，按创建时间排序由路由层完成。"""
    records = live_records(state)
    _mirror(state, records)
    items = [jobs_projection.project_job_list_item(record) for record in records]
    seen = {item["job_id"] for item in items}
    for mirror in task_journal(state).list_records():
        if mirror.task_id in seen:
            continue
        items.append(
            {
                "job_id": mirror.task_id,
                # 镜像存的是 Tasks 词表，列表项必须翻回 jobs 词表。
                "status": jobs_projection.TASK_TO_JOB_STATUS.get(mirror.status, "queued"),
                "created_at": mirror.created_at,
                "file_count": int(mirror.payload.get("file_count") or 0),
            }
        )
    return items


def list_page(
    state: State,
    *,
    status_filter: str | None,
    limit: int,
    after: str | None,
    created_after: str | None,
    order: str = "desc",
) -> dict[str, Any]:
    """jobs 列表分页；语义与退役前的 ``JobStore.list_jobs`` 保持一致。"""
    items = live_job_items(state)
    if status_filter:
        allowed = {piece.strip() for piece in status_filter.split(",") if piece.strip()}
        items = [item for item in items if item["status"] in allowed]
    if created_after:
        items = [item for item in items if str(item["created_at"]) >= created_after]
    items.sort(key=lambda item: str(item["created_at"]), reverse=order == "desc")
    start = 0
    if after:
        for index, item in enumerate(items):
            if item["job_id"] == after:
                start = index + 1
                break
    page = items[start : start + limit]
    return {
        "data": page,
        "first_id": page[0]["job_id"] if page else None,
        "last_id": page[-1]["job_id"] if page else None,
        "has_more": (start + limit) < len(items),
    }


def queued_ahead(state: State, job_id: str) -> int | None:
    return task_journal(state).queued_ahead(job_id)


def queue_counts(state: State) -> dict[str, int]:
    """监控页的队列计数：待排在 journal，执行中在 ``TaskStore``。"""
    records = live_records(state)
    _mirror(state, records)
    counts = task_journal(state).counts()
    running = sum(1 for record in records if record.status == "running")
    return {"pending": counts["pending"], "running": running}


def is_busy(state: State) -> bool:
    """空闲判定：在册任务未全部终态即视为忙（模型空闲回收用）。"""
    return any(record.status not in jobs_projection.TERMINAL_TASK_STATUSES for record in live_records(state))


def recover(state: State) -> int:
    """启动时把重启前未终结的镜像记录（running 与 pending）标成中断，供查询但不再续跑。"""
    return task_journal(state).recover()


async def shutdown(state: State) -> None:
    await task_store(state).shutdown()
    task_journal(state).close()


class MonitorStoreView:
    """监控页需要的最小 store 视图：队列计数与空闲判定都回到唯一状态机。"""

    def __init__(self, state: State) -> None:
        self._state = state

    def monitor_counts(self) -> dict[str, int]:
        return queue_counts(self._state)

    @property
    def db_path(self) -> str:
        return self._state.task_journal.db_path

    @property
    def concurrency(self) -> int:
        return self._state.concurrency

    def is_idle(self) -> bool:
        return not is_busy(self._state)


# fork 的错误信封对 4xx 一律用 invalid_request_error（与 /v1/files 等一致）。
_ERROR_TYPE_BY_STATUS: dict[int, str] = {}


def _raise(status_code: int, code: str, message: str) -> None:
    _raise_api_error(status_code, error_type=_ERROR_TYPE_BY_STATUS.get(status_code, "api_error"), code=code, message=message)


__all__ = [
    "OWNER_SCOPE",
    "cancel",
    "get_record",
    "is_busy",
    "live_job_items",
    "live_records",
    "queue_counts",
    "queued_ahead",
    "recover",
    "shutdown",
    "submit",
    "MonitorStoreView",
    "list_page",
    "task_journal",
    "task_store",
]
