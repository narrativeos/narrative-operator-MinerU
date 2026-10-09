"""mineru-kit queue 命令组 — 共享任务队列查看与管理。"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

import typer

from ...queue import CANCELED, DONE, FAILED, PENDING, RUNNING, QueueStore, QueueTask, default_queue_db_path
from ...utils.i18n import t
from ..errors import exit_with_message
from ..output import print_info, print_json, print_success

app = typer.Typer(help=t("Inspect and manage the shared MinerU task queue."), no_args_is_help=True)


def _format_ms(value: int | None) -> str:
    if value is None:
        return "-"
    return datetime.fromtimestamp(value / 1000).strftime("%Y-%m-%d %H:%M:%S")


def _task_brief(task: QueueTask) -> dict[str, Any]:
    return {
        "id": task.id,
        "type": task.type,
        "status": task.status,
        "priority": task.priority,
        "lock_owner": task.lock_owner,
        "error_code": task.error_code,
        "created_at": task.created_at,
        "locked_at": task.locked_at,
        "done_at": task.done_at,
    }


def _open_store_or_report_missing(json_mode: bool) -> QueueStore | None:
    path = default_queue_db_path()
    if not os.path.exists(path):
        if json_mode:
            print_json({"path": str(path), "created": False, "total": 0, "by_status": {}, "pending": [], "running": []})
        else:
            print_info(t("Queue file not created: {path}. The queue is empty.", path=path))
        return None
    return QueueStore(path)


@app.command("status", help=t("Show queue depth and pending/running tasks."))
def status_cmd(
    task_type: str | None = typer.Option(None, "--type", help=t("Only show tasks of this type (e.g. parse, parse_job).")),
    json_mode: bool = typer.Option(False, "--json", help=t("JSON output")),
) -> None:
    """显示共享队列的深度与待处理/运行中任务。"""
    path = default_queue_db_path()
    store = _open_store_or_report_missing(json_mode)
    if store is None:
        return
    if task_type is None:
        by_status = store.counts()
        tasks = store.list(limit=10_000)
    else:
        tasks = store.list(limit=10_000, task_type=task_type)
        by_status = {
            status: sum(1 for x in tasks if x.status == status) for status in (PENDING, RUNNING, DONE, FAILED, CANCELED)
        }
        by_status["total"] = len(tasks)
    pending = [x for x in tasks if x.status == PENDING]
    running = [x for x in tasks if x.status == RUNNING]
    if json_mode:
        print_json(
            {
                "path": str(path),
                "created": True,
                "total": by_status["total"],
                "by_status": {k: v for k, v in by_status.items() if k != "total"},
                "pending": [_task_brief(x) for x in pending],
                "running": [_task_brief(x) for x in running],
            }
        )
        return
    print_info(t("Queue: {path}", path=path))
    print_info(
        t(
            "Total: {total} | pending: {pending}, running: {running}, done: {done}, canceled: {canceled}, failed: {failed}",
            total=by_status["total"],
            pending=by_status[PENDING],
            running=by_status[RUNNING],
            done=by_status[DONE],
            canceled=by_status[CANCELED],
            failed=by_status[FAILED],
        )
    )
    if not pending and not running:
        print_info(t("No pending or running tasks."))
        return
    if pending:
        print_info(t("Pending ({count}):", count=len(pending)))
        print_info(f"  {'ID':<24} {'TYPE':<10} {'PRIORITY':<8} {'CREATED'}")
        for x in pending:
            print_info(f"  {x.id:<24} {x.type:<10} {x.priority:<8} {_format_ms(x.created_at)}")
    if running:
        print_info(t("Running ({count}):", count=len(running)))
        print_info(f"  {'ID':<24} {'TYPE':<10} {'OWNER':<16} {'LOCKED'}")
        for x in running:
            print_info(f"  {x.id:<24} {x.type:<10} {(x.lock_owner or '-'):<16} {_format_ms(x.locked_at)}")


@app.command("cancel", help=t("Cancel a pending or running task by id."))
def cancel_cmd(task_id: str = typer.Argument(..., help=t("Task id to cancel"))) -> None:
    """取消共享队列中的任务。"""
    path = default_queue_db_path()
    if not os.path.exists(path):
        exit_with_message("invalid_request", t("Queue file not created: {path}. The queue is empty.", path=path), "task")
    store = QueueStore(path)
    if store.cancel(task_id):
        print_success(t("Cancelled task {id}.", id=task_id))
        return
    task = store.get(task_id)
    if task is None:
        exit_with_message("invalid_request", t("Task not found: {id}", id=task_id), "task")
    exit_with_message(
        "invalid_request",
        t("Task {id} is already {status}; it cannot be cancelled.", id=task_id, status=task.status),
        "task",
    )


__all__ = ["app", "status_cmd", "cancel_cmd"]
