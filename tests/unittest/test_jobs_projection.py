"""jobs 只读投影的契约钉（ADR-0041 P1）。

投影不写状态、不排队，只把 ``TaskRecord`` 翻译成 fork jobs 的响应形状，所以这里全部用
直接构造的记录，不起解析、不加载模型。键集复用 P0 的快照常量：**任何键集漂移都会同时
让两处测试失效**，这正是 P0 存在的理由。
"""

from __future__ import annotations

import importlib.util
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mineru.task_types import TaskFileState, TaskStatus  # noqa: F401  (词表来源)
from mineru.tasks.contracts import (
    ErrorDetail,
    FileParseInfo,
    OutputFileRef,
    OutputFiles,
    TaskFileItem,
    TaskPagesProgress,
    TaskProgress,
    UploadTaskOptions,
)
from mineru.tasks.execution import TaskExecution
from mineru.tasks.service import TaskFileRecord, TaskRecord

from mineru.parser import jobs_projection

def _p0_constants() -> dict[str, frozenset[str]]:
    """取 P0 快照测试里的同一批键集常量。

    用文件定位导入而不是 import 包内模块：tests 目录不是包，且这里要显式表达
    「投影与真实响应共用一份键集定义」，漂移会同时让两处失败。
    """
    spec = importlib.util.spec_from_file_location(
        "_p0_snapshot_constants", Path(__file__).with_name("test_api_jobs_contract_snapshot.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {
        "JOB_DETAIL_KEYS": module.JOB_DETAIL_KEYS,
        "JOB_FILE_KEYS": module.JOB_FILE_KEYS,
        "JOB_PROGRESS_KEYS": module.JOB_PROGRESS_KEYS,
        "FILE_PROGRESS_KEYS": module.FILE_PROGRESS_KEYS,
        "OUTPUT_FILE_KEYS": module.OUTPUT_FILE_KEYS,
    }


_P0 = _p0_constants()
JOB_DETAIL_KEYS = _P0["JOB_DETAIL_KEYS"]
JOB_FILE_KEYS = _P0["JOB_FILE_KEYS"]
JOB_PROGRESS_KEYS = _P0["JOB_PROGRESS_KEYS"]
FILE_PROGRESS_KEYS = _P0["FILE_PROGRESS_KEYS"]
OUTPUT_FILE_KEYS = _P0["OUTPUT_FILE_KEYS"]


def _execution(
    status: str,
    *,
    started_at: str | None = "2026-01-01T00:00:01Z",
    page_range: str = "1",
    pages: TaskPagesProgress | None = None,
    output_files: OutputFiles | None = None,
    error: ErrorDetail | None = None,
) -> TaskExecution:
    return TaskExecution(
        execution_id=f"exec_{status}",
        file_id="file-public-1",
        file_name="demo1.pdf",
        status=status,  # type: ignore[assignment]
        created_at="2026-01-01T00:00:00Z",
        started_at=started_at,
        finished_at="2026-01-01T00:00:09Z" if status in {"completed", "failed", "canceled"} else None,
        page_range=page_range,
        parse=FileParseInfo(tier="standard", duration_ms=900, parser_version="4.1.7+narrative")
        if status == "completed"
        else None,
        result_file_id="file-public-1" if status == "completed" else None,
        error=error,
        progress=TaskProgress(completed=1, failed=0, total=1, pages=pages) if pages is not None else None,
        output_files=output_files,
    )


def _record(
    status: str,
    *,
    file_states: list[str],
    executions: list[TaskExecution | None] | None = None,
    page_range: str = "",
    output_formats: list[str] | None = None,
    artifact_formats: list[str] | None = None,
    tier: str | None = "standard",
    files: int = 1,
) -> TaskRecord:
    directory = Path(tempfile.mkdtemp())
    options = UploadTaskOptions.model_validate(
        {
            "tier": tier,
            "output_formats": output_formats or ["default"],
            "page_range": page_range,
            "artifact_formats": artifact_formats or [],
        }
    )
    inputs = [
        TaskFileItem(file_name=f"demo{i + 1}.pdf", file_id=f"file-public-{i + 1}", bytes=1024) for i in range(files)
    ]
    states = [
        TaskFileRecord(
            backend=SimpleNamespace(owner_scope="local"),  # type: ignore[arg-type]
            file_id=item.file_id,
            file_name=item.file_name,
            status=file_states[i],  # type: ignore[assignment]
            execution=(executions[i] if executions is not None else None),
        )
        for i, item in enumerate(inputs)
    ]
    return TaskRecord(
        id="task_abc",
        backend=SimpleNamespace(owner_scope="local"),  # type: ignore[arg-type]
        options=options,
        inputs=inputs,
        directory=directory,
        expires_at=1_800_000_000,
        file_states=states,
        created_at="2026-01-01T00:00:00Z",
        status=status,  # type: ignore[assignment]
    )


def test_projected_detail_key_set_matches_p0_snapshot() -> None:
    record = _record(
        "completed",
        file_states=["completed"],
        executions=[_execution("completed", output_files=OutputFiles(markdown=OutputFileRef(file_id="file-out-1", bytes=11)))],
        artifact_formats=["markdown"],
    )
    detail = jobs_projection.project_job(record, access_level="anonymous", queued_ahead=0)
    assert set(detail) == JOB_DETAIL_KEYS
    assert detail["job_id"] == "task_abc"
    assert detail["status"] == "completed"
    assert detail["links"] == {"self": "/v1/parse/jobs/task_abc", "cancel": "/v1/parse/jobs/task_abc"}
    assert set(detail["progress"]) == JOB_PROGRESS_KEYS
    entry = detail["files"][0]
    assert set(entry) == JOB_FILE_KEYS
    assert entry["status"] == "completed"
    assert set(entry["parse"]) == {"model_used", "duration_ms", "parser_version"}
    assert entry["parse"]["parser_version"] == "4.1.7+narrative"
    # 产物槽位全集都在，未请求的保持 null。
    assert set(entry["output_files"]) == OUTPUT_FILE_KEYS
    assert entry["output_files"]["markdown"] == {"file_id": "file-out-1", "bytes": 11}
    assert entry["output_files"]["zip"] is None


def test_status_vocabulary_is_fully_mapped() -> None:
    """上游每个状态词都必须有显式映射，不允许悄悄落到兜底值。"""
    for status in TaskStatus.__args__:  # type: ignore[attr-defined]
        assert status in jobs_projection.TASK_TO_JOB_STATUS, status
    for state in TaskFileState.__args__:  # type: ignore[attr-defined]
        assert state in jobs_projection.TASK_TO_JOB_FILE_STATUS, state
    # 已定语义：jobs 没有 waiting-file；文件级 canceled 在 jobs 面表现为 failed。
    assert jobs_projection.TASK_TO_JOB_STATUS["waiting-file"] == "queued"
    assert jobs_projection.TASK_TO_JOB_STATUS["pending"] == "queued"
    assert jobs_projection.TASK_TO_JOB_FILE_STATUS["canceled"] == "failed"


@pytest.mark.parametrize(
    ("task_status", "job_status"),
    [
        ("waiting-file", "queued"),
        ("pending", "queued"),
        ("running", "running"),
        ("partial", "partial"),
        ("failed", "failed"),
        ("canceled", "canceled"),
    ],
)
def test_task_status_projects_to_job_status(task_status: str, job_status: str) -> None:
    detail = jobs_projection.project_job(_record(task_status, file_states=[task_status]), access_level="api_key")
    assert detail["status"] == job_status


def test_canceled_job_keeps_files_unfinished_like_fork_jobs() -> None:
    """fork 的取消只改 job 状态，文件保持未完成的样子，而不是伪造成 canceled。"""
    record = _record("canceled", file_states=["running"], executions=[_execution("running", started_at=None)])
    detail = jobs_projection.project_job(record, access_level="anonymous")
    assert detail["status"] == "canceled"
    assert detail["files"][0]["status"] == "running"
    assert detail["files"][0]["error"] is None


def test_page_progress_matches_the_single_source() -> None:
    """jobs↔tasks 进度一致性：页级字段逐项等于执行记录里的 TaskProgress.pages。"""
    pages = TaskPagesProgress(current_page=7, total_pages=13, stage="ocr")
    record = _record("running", file_states=["running"], executions=[_execution("running", pages=pages)])
    detail = jobs_projection.project_job(record, access_level="anonymous")
    progress = detail["files"][0]["progress"]
    assert progress is not None
    assert set(progress) == FILE_PROGRESS_KEYS
    assert progress == {"current_page": 7, "total_pages": 13, "stage": "ocr"}
    execution = record.file_states[0].execution
    assert execution is not None and execution.progress is not None and execution.progress.pages is not None
    assert (progress["current_page"], progress["total_pages"], progress["stage"]) == (
        execution.progress.pages.current_page,
        execution.progress.pages.total_pages,
        execution.progress.pages.stage,
    )
    # 任务级聚合与 Tasks 详情同一套规则。
    assert detail["progress"] == {"completed": 0, "failed": 0, "total": 1}


def test_file_progress_is_cleared_once_file_is_terminal() -> None:
    pages = TaskPagesProgress(current_page=13, total_pages=13, stage="postprocess")
    record = _record(
        "completed",
        file_states=["completed"],
        executions=[_execution("completed", pages=pages, output_files=OutputFiles())],
    )
    detail = jobs_projection.project_job(record, access_level="anonymous")
    assert detail["files"][0]["progress"] is None


def test_output_format_vocabulary_round_trip() -> None:
    """上游格式 + artifact_formats 翻回 jobs 词汇，且顺序稳定。"""
    record = _record(
        "completed",
        file_states=["completed"],
        output_formats=["default", "docx"],
        artifact_formats=["middle_json", "layout_pdf"],
    )
    assert jobs_projection.output_slots_for(record) == ["markdown", "docx", "middle_json", "layout_pdf"]
    detail = jobs_projection.project_job(record, access_level="anonymous")
    assert detail["output_formats"] == ["markdown", "docx", "middle_json", "layout_pdf"]


def test_page_range_delta_is_explicit() -> None:
    """已知语义差：单文件回填任务级页范围，多文件留空。"""
    single = jobs_projection.project_job(
        _record("running", file_states=["running"], page_range="1-5"), access_level="anonymous"
    )
    assert single["files"][0]["page_range"] == "1-5"
    multi = jobs_projection.project_job(
        _record("running", file_states=["running", "pending"], page_range="1-5", files=2),
        access_level="anonymous",
    )
    assert [entry["page_range"] for entry in multi["files"]] == ["", ""]


def test_error_envelope_gains_type() -> None:
    detail = jobs_projection.project_job(
        _record(
            "failed",
            file_states=["failed"],
            executions=[_execution("failed", error=ErrorDetail(code="parse_failed", message="boom"))],
        ),
        access_level="anonymous",
    )
    error: dict[str, Any] = detail["files"][0]["error"]
    assert set(error) == {"type", "code", "message", "param"}
    assert error["type"] == jobs_projection.DEFAULT_JOB_ERROR_TYPE
    assert error["code"] == "parse_failed"


def test_list_item_shape() -> None:
    item = jobs_projection.project_job_list_item(_record("completed", file_states=["completed", "completed"], files=2))
    assert set(item) == {"job_id", "status", "created_at", "file_count"}
    assert item["file_count"] == 2


def _mirror(status: str = "failed", *, names: list[str] | None = None, count: int = 2, code: str | None = "server_restarted") -> SimpleNamespace:
    """构造一条只存在于镜像里的 jobs 记录。"""
    payload: dict[str, Any] = {
        "job_id": "job_mirror0001",
        "status": status,
        "created_at": "2026-11-10T00:00:00Z",
        "started_at": "2026-11-10T00:00:01Z",
        "finished_at": "2026-11-10T00:02:00Z",
        "tier": "standard",
        "ocr_mode": "auto",
        "output_formats": ["markdown"],
        "artifact_formats": [],
        "file_count": count,
        "file_names": names if names is not None else [f"file{index}.pdf" for index in range(count)],
        "error_code": code,
        "error_message": "The job was interrupted by a server restart." if code else None,
    }
    return SimpleNamespace(task_id="job_mirror0001", status=status, payload=payload, **{key: payload[key] for key in ("created_at", "started_at", "finished_at")})


def test_journal_mirror_exposes_interruption_reason() -> None:
    """D-19：只在镜像里的记录也要在 HTTP 上看得到中断原因，且错误位置与 live 记录一致。"""
    detail = jobs_projection.project_journal_job(_mirror(), access_level="anonymous")

    assert detail["status"] == "failed"
    assert detail["progress"] is None
    assert len(detail["files"]) == 2
    for entry, name in zip(detail["files"], ["file0.pdf", "file1.pdf"]):
        assert entry["name"] == name
        # 镜像记录没有可下载产物，编造 file_id 只会指向不存在的东西。
        assert entry["file_id"] is None
        assert entry["status"] == "failed"
        assert entry["output_files"] is None
        error: dict[str, Any] = entry["error"]
        assert set(error) == {"type", "code", "message", "param"}
        assert error["type"] == jobs_projection.DEFAULT_JOB_ERROR_TYPE
        assert error["code"] == "server_restarted"


def test_journal_mirror_keys_match_live_projection() -> None:
    """镜像详情的键集必须与 live 投影一致，否则两个表面的读法会分叉。"""
    mirror_keys = set(jobs_projection.project_journal_job(_mirror("canceled"), access_level="anonymous"))
    live_keys = set(jobs_projection.project_job(_record("canceled", file_states=["canceled"]), access_level="anonymous"))
    assert mirror_keys == live_keys


def test_journal_mirror_falls_back_to_file_count() -> None:
    """载荷里没有文件名单时，按 file_count 给条目占位，仍不丢错误位置。"""
    detail = jobs_projection.project_journal_job(_mirror("canceled", count=1, names=[], code=None), access_level="anonymous")

    assert len(detail["files"]) == 1
    assert detail["files"][0]["name"] == ""
    assert detail["files"][0]["error"] is None
