# Copyright (c) Opendatalab. All rights reserved.
"""jobs 面的只读投影（ADR-0041 P1）：把 TaskStore 记录翻译成 fork jobs 响应。

这里**不是第二个状态机**：只读 ``TaskRecord`` 与其执行快照，不写任何状态、不排队、
不持有资源。状态词表与产物槽位的映射全部是静态表，便于静态追踪。

已知的 fork ↔ 上游语义差（都在此显式处理，不藏进投影细节）：

* ``page_range``：jobs 支持逐文件页范围，上游 Tasks 的页范围在任务级
  （``UploadTaskOptions.page_range``）。单文件任务可原样回填；多文件任务只能留空，
  因为上游记录里没有逐文件页范围。
* 文件级 ``canceled``：jobs 的文件状态词表没有该取值，fork 的取消也只改 job 状态、
  不改文件状态。因此这里把未终结的文件按原词表映射（waiting-file/pending → queued，
  running → running），由 job 级状态表达取消。
* 错误信封：上游 Tasks 的 ``ErrorDetail`` 没有 ``type``，jobs 契约要求它。
"""

from __future__ import annotations

from typing import Any

from ..tasks.contracts import ErrorDetail, OutputFiles, TaskProgress, UploadTaskOptions
from ..tasks.execution import TaskExecution
from ..tasks.journal import TERMINAL_TASK_STATUSES
from ..tasks.service import TaskRecord

# 任务状态：jobs 没有 waiting-file，等待上传在 jobs 面就是排队中。
TASK_TO_JOB_STATUS: dict[str, str] = {
    "waiting-file": "queued",
    "pending": "queued",
    "running": "running",
    "completed": "completed",
    "partial": "partial",
    "failed": "failed",
    "canceled": "canceled",
}

# 文件状态：jobs 的文件状态词表里没有 canceled。
TASK_TO_JOB_FILE_STATUS: dict[str, str] = {
    "waiting-file": "queued",
    "pending": "queued",
    "running": "running",
    "completed": "completed",
    "failed": "failed",
    "canceled": "failed",
}

# 取消时文件尚未终结的情况，按 jobs 的既有语义保留“未完成”的样子。
TASK_TO_JOB_UNFINISHED_FILE_STATUS: dict[str, str] = {
    "waiting-file": "queued",
    "pending": "queued",
    "running": "running",
}

# 上游输出格式 → jobs 响应里的产物槽位；artifact_formats 直接就是槽位名。
TASK_FORMAT_TO_OUTPUT_SLOTS: dict[str, tuple[str, ...]] = {
    "default": ("markdown",),
    "docx": ("docx",),
    "html": ("html",),
    "latex": ("latex",),
}

OUTPUT_SLOT_TO_TASK_FORMAT: dict[str, str] = {slot: fmt for fmt, slots in TASK_FORMAT_TO_OUTPUT_SLOTS.items() for slot in slots}

# jobs 错误信封的兜底 type；上游 Tasks 不带 type。
DEFAULT_JOB_ERROR_TYPE = "api_error"


def project_error(detail: ErrorDetail | None) -> dict[str, Any] | None:
    """把 Tasks 的错误翻译成 jobs 的错误信封（补 ``type``）。"""
    if detail is None:
        return None
    payload = detail.model_dump()
    payload.setdefault("type", DEFAULT_JOB_ERROR_TYPE)
    return payload


def project_parse(execution: TaskExecution | None) -> dict[str, Any] | None:
    """jobs 的 ``parse`` 对象；fork 契约里没有 ``tier`` 键，按 P0 快照裁剪。"""
    if execution is None or execution.parse is None:
        return None
    return {
        "model_used": None,
        "duration_ms": execution.parse.duration_ms,
        "parser_version": execution.parse.parser_version,
    }


def project_file_progress(progress: TaskProgress | None) -> dict[str, int | str] | None:
    """页级进度：从 ``TaskProgress.pages`` 投影成 jobs 的 ``FileProgress``。"""
    if progress is None or progress.pages is None:
        return None
    pages = progress.pages
    return {"current_page": pages.current_page, "total_pages": pages.total_pages, "stage": pages.stage}


def project_output_files(execution: TaskExecution | None) -> dict[str, Any] | None:
    """产物槽位；未请求的槽位保留为 null，消费端不必做条件判断。"""
    if execution is None or execution.output_files is None:
        return None
    return execution.output_files.model_dump()


def output_slots_from_options(options: UploadTaskOptions) -> list[str]:
    """把任务级输出声明翻译回 jobs 词汇。"""
    slots: list[str] = []
    for fmt in options.output_formats:
        for slot in TASK_FORMAT_TO_OUTPUT_SLOTS.get(fmt, ()):
            if slot not in slots:
                slots.append(slot)
    for slot in options.artifact_formats:
        if slot not in slots:
            slots.append(slot)
    return slots


def output_slots_for(record: TaskRecord) -> list[str]:
    """把执行侧的输出格式声明翻译回 jobs 词汇。"""
    return output_slots_from_options(record.options)


def output_formats_for_jobs(record: TaskRecord) -> list[str]:
    """jobs 响应里的 ``output_formats``：与创建时同一份 jobs 词汇。"""
    return output_slots_for(record)


def project_file_entries(record: TaskRecord) -> list[dict[str, Any]]:
    """逐文件条目；字段名与 fork 现有 jobs 契约一致。"""
    entries: list[dict[str, Any]] = []
    for index, item in enumerate(record.inputs):
        state = record.file_states[index]
        execution = state.execution
        finished = state.status in {"completed", "failed"}
        if record.status == "canceled" and not finished:
            file_status = TASK_TO_JOB_UNFINISHED_FILE_STATUS.get(state.status, "queued")
        else:
            file_status = TASK_TO_JOB_FILE_STATUS.get(state.status, "queued")
        error = project_error(state.error or (execution.error if execution is not None else None))
        entries.append(
            {
                "file_id": item.file_id,
                "name": item.file_name,
                # 已执行的条目以上游快照里“实际解析页范围”为准（多文件同样正确）；
                # 仅排队中的条目回落到任务级声明。
                "page_range": (execution.page_range if execution is not None else "")
                or (record.options.page_range if len(record.inputs) == 1 else ""),
                "status": file_status,
                "parse": project_parse(execution) if state.status == "completed" else None,
                "output_files": project_output_files(execution) if state.status == "completed" else None,
                "progress": None if finished else project_file_progress(execution.progress if execution is not None else None),
                "error": error if state.status in {"failed", "canceled"} else None,
            }
        )
    return entries


def project_progress(record: TaskRecord) -> dict[str, int]:
    """与 Tasks 详情同一套聚合规则，保证两个表面的进度可逐项对照。"""
    return {
        "completed": sum(state.status == "completed" for state in record.file_states),
        "failed": sum(state.status == "failed" for state in record.file_states),
        "total": len(record.inputs),
    }


def project_job(
    record: TaskRecord,
    *,
    access_level: str,
    queued_ahead: int | None = None,
    model_status: str | None = None,
) -> dict[str, Any]:
    """jobs 详情响应。字段集与 ``tests/unittest/test_api_jobs_contract_snapshot.py`` 一致。"""
    starts = [
        state.execution.started_at
        for state in record.file_states
        if state.execution is not None and state.execution.started_at
    ]
    return {
        "job_id": record.id,
        "status": TASK_TO_JOB_STATUS.get(record.status, "queued"),
        "created_at": record.created_at,
        "started_at": min(starts) if starts else None,
        "finished_at": record.finished_at,
        "tier": record.options.tier,
        "output_formats": output_formats_for_jobs(record),
        "access_level": access_level,
        "progress": project_progress(record),
        "files": project_file_entries(record),
        "links": {"self": f"/v1/parse/jobs/{record.id}", "cancel": f"/v1/parse/jobs/{record.id}"},
        "queued_ahead": queued_ahead,
        "model_status": model_status,
    }


def project_job_list_item(record: TaskRecord) -> dict[str, Any]:
    """jobs 列表项；分页外壳由路由层负责。"""
    return {
        "job_id": record.id,
        "status": TASK_TO_JOB_STATUS.get(record.status, "queued"),
        "created_at": record.created_at,
        "file_count": len(record.inputs),
    }


def _mirror_file_entries(payload: dict[str, Any], *, status: str) -> list[dict[str, Any]]:
    """重启镜像记录的逐文件条目。

    镜像只固化了接单时可固化的部分，没有执行记录。但中断原因得让客户端看得到，因此仍按
    jobs 契约把错误挂在既有的 ``files[].error`` 上——不新增顶层字段，与 live 记录形状一致。

    ``file_id`` 为 ``null``：镜像记录没有可下载的产物，编造一个 id 只会指向不存在的东西。
    """
    names = [str(name) for name in payload.get("file_names") or []]
    if not names:
        names = [""] * int(payload.get("file_count") or 0)
    file_status = "failed" if status == "failed" else "canceled" if status == "canceled" else "queued"
    recorded_code = payload.get("error_code")
    error: dict[str, Any] | None = None
    if file_status == "failed" or recorded_code:
        error = project_error(
            ErrorDetail(
                code=str(recorded_code or "job_interrupted"),
                message=str(payload.get("error_message") or "The job ended before the server restarted."),
            )
        )
    return [
        {
            "file_id": None,
            "name": name,
            "page_range": "",
            "status": file_status,
            "parse": None,
            "output_files": None,
            "progress": None,
            "error": error,
        }
        for name in names
    ]


def project_journal_job(mirror: Any, *, access_level: str) -> dict[str, Any]:
    """重启镜像记录的 jobs 详情；键集与 :func:`project_job` 一致，运行期字段为空。

    镜像只保留接单时可固化的部分，因此 ``progress`` 为空，``status`` 已是终态；
    ``files`` 由载荷里的文件名单合成，使跨重启的中断原因在 HTTP 上可见（D-19）。
    """
    payload = mirror.payload
    slots: list[str] = []
    for fmt in payload.get("output_formats") or []:
        for slot in TASK_FORMAT_TO_OUTPUT_SLOTS.get(str(fmt), ()):
            if slot not in slots:
                slots.append(slot)
    for slot in payload.get("artifact_formats") or []:
        if slot not in slots:
            slots.append(slot)
    return {
        "job_id": mirror.task_id,
        "status": mirror.status,
        "created_at": mirror.created_at,
        "started_at": mirror.started_at,
        "finished_at": mirror.finished_at,
        "tier": payload.get("tier"),
        "output_formats": slots,
        "access_level": access_level,
        "progress": None,
        "files": _mirror_file_entries(payload, status=str(mirror.status)),
        "links": {"self": f"/v1/parse/jobs/{mirror.task_id}", "cancel": f"/v1/parse/jobs/{mirror.task_id}"},
        "queued_ahead": None,
        "model_status": None,
    }


def empty_output_files() -> OutputFiles:
    """空产物集合，供创建回执在没有产物时使用。"""
    return OutputFiles()


__all__ = [
    "DEFAULT_JOB_ERROR_TYPE",
    "OUTPUT_SLOT_TO_TASK_FORMAT",
    "TASK_FORMAT_TO_OUTPUT_SLOTS",
    "TASK_TO_JOB_FILE_STATUS",
    "TASK_TO_JOB_STATUS",
    "empty_output_files",
    "TERMINAL_TASK_STATUSES",
    "project_journal_job",
    "output_slots_for",
    "output_slots_from_options",
    "project_error",
    "project_file_entries",
    "project_file_progress",
    "project_job",
    "project_job_list_item",
    "project_output_files",
    "project_parse",
    "project_progress",
]
