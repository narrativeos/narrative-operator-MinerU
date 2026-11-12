"""ADR-0041 P0 契约基线：fork jobs 面的对外响应快照。

目的不是验证解析质量，而是在换上游 Tasks 内核之前把**对外可见的形状与用词**钉死：
字段名、状态词表、错误信封、分页形状、上传三段式、页级进度。D1 每个阶段的退出条件
就是这些测试继续全绿，因此这里只写公开响应，不写内部对象。

同时用 ``test_status_vocabulary_delta`` 把 fork jobs 词表与上游 Tasks 词表的差异写进
代码：想让两边统一必须改这个测试，而不是在投影层悄悄改名。
"""

from __future__ import annotations

import asyncio
import base64
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from docvortex.schema import BlockType, DocumentMetadata, MiddleJson, PageInfo, Producer, TextBlock, TextSpan
from fastapi.testclient import TestClient

from mineru.integrations.docvortex import build_metadata
from mineru.parser import ParseResult
from mineru.parser import api_server as api_server_module
from mineru.parser.api_server import create_app
from mineru.task_types import TaskFileState, TaskStatus

# ---------------------------------------------------------------- 词表（两侧同时钉住）

JOBS_JOB_STATUS: frozenset[str] = frozenset({"queued", "running", "completed", "partial", "failed", "canceled"})
JOBS_FILE_STATUS: frozenset[str] = frozenset({"queued", "running", "completed", "failed"})
JOBS_UPLOAD_STATUS: frozenset[str] = frozenset({"pending", "completed", "cancelled"})
TASKS_TASK_STATUS: frozenset[str] = frozenset(
    {"waiting-file", "pending", "running", "completed", "partial", "failed", "canceled"}
)
TASKS_FILE_STATE: frozenset[str] = frozenset(
    {"waiting-file", "pending", "running", "completed", "failed", "canceled"}
)

# ---------------------------------------------------------------- 响应形状常量

JOB_CREATE_KEYS: frozenset[str] = frozenset(
    {
        "job_id",
        "status",
        "created_at",
        "started_at",
        "finished_at",
        "tier",
        "output_formats",
        "access_level",
        "progress",
        "files",
        "links",
        "queued_ahead",
        "model_status",
    }
)
JOB_DETAIL_KEYS: frozenset[str] = JOB_CREATE_KEYS | {"links"}
JOB_FILE_KEYS: frozenset[str] = frozenset(
    {"file_id", "name", "page_range", "status", "parse", "output_files", "progress", "error"}
)
JOB_PROGRESS_KEYS: frozenset[str] = frozenset({"completed", "failed", "total"})
FILE_PROGRESS_KEYS: frozenset[str] = frozenset({"current_page", "total_pages", "stage"})
FILE_PARSE_KEYS: frozenset[str] = frozenset({"model_used", "duration_ms", "parser_version"})
OUTPUT_FILE_KEYS: frozenset[str] = frozenset(
    {
        "markdown",
        "markdown_source",
        "middle_json",
        "structured_content",
        "layout_quality",
        "layout_pdf",
        "layout_pdf_translated",
        "html",
        "latex",
        "docx",
        "zip",
    }
)
OUTPUT_REF_KEYS: frozenset[str] = frozenset({"file_id", "bytes"})
JOB_LINKS_KEYS: frozenset[str] = frozenset({"self", "cancel"})
LIST_KEYS: frozenset[str] = frozenset({"object", "data", "first_id", "last_id", "has_more"})
JOB_LIST_ITEM_KEYS: frozenset[str] = frozenset({"job_id", "status", "created_at", "file_count"})
UPLOAD_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "object",
        "bytes",
        "created_at",
        "expires_at",
        "filename",
        "purpose",
        "mime_type",
        "sha256sum",
        "status",
        "upload_url",
        "upload_method",
        "upload_headers",
        "file",
    }
)
# 名称键跟上游：公共文件对象用 file_name（上传对象仍是 filename，上游也一样）。
FILE_KEYS: frozenset[str] = frozenset(
    {"id", "object", "bytes", "created_at", "expires_at", "file_name", "purpose", "sha256sum"}
)
ERROR_ENVELOPE_KEYS: frozenset[str] = frozenset({"type", "code", "message", "param"})
MONITOR_STATE_KEYS: frozenset[str] = frozenset(
    {
        "version",
        "model_status",
        "queue",
        "limits",
        "model_idle_ttl_s",
        "tiers",
        "schema_version",
        "generated_at",
        "ok",
        "services",
        "api",
        "gpu",
        "warnings",
    }
)
USAGE_KEYS: frozenset[str] = frozenset({"object", "access_level", "billing_period", "current", "limits"})
TIERS_KEYS: frozenset[str] = frozenset({"object", "data"})

PDF_BYTES = b"%PDF-1.7\n%\xf6\xe4\xfc\xdf\n%%EOF\n"


def _app(tmp_path: Path, **kwargs: Any) -> Any:
    return create_app(
        upload_dir=str(tmp_path / "api"),
        tiers=("flash",),
        job_db_path=str(tmp_path / "queue.db"),
        **kwargs,
    )


def _middle_json() -> MiddleJson:
    return MiddleJson(
        pages=[
            PageInfo(
                page_idx=0,
                blocks=[
                    TextBlock(
                        type=BlockType.TEXT,
                        index=0,
                        bbox=(0.1, 0.1, 0.5, 0.3),
                        content=[TextSpan(type="text", content="Hello world")],
                    )
                ],
            )
        ],
        is_full_document=True,
        metadata=DocumentMetadata(file_suffix="pdf", producer=Producer(name="mineru", version="test")),
        extensions=build_metadata(effort="medium", parse_mode="txt"),
    )


def _stub_parse(
    monkeypatch: pytest.MonkeyPatch,
    *,
    started: threading.Event | None = None,
    release: threading.Event | None = None,
) -> dict[str, Any]:
    """替换 api-server 的解析入口，避免契约测试加载模型。"""
    seen: dict[str, Any] = {}

    async def fake_parse_async(path: str, **kwargs: Any) -> ParseResult:
        seen["path"] = path
        seen.update(kwargs)
        callback = kwargs.get("progress_callback")
        if callback is not None:
            callback(3, 13, "ocr")
        if started is not None:
            started.set()
        while release is not None and not release.is_set():
            await asyncio.sleep(0.02)
        return ParseResult(middle_json=_middle_json())

    monkeypatch.setattr(api_server_module, "parse_async", fake_parse_async)
    return seen


def _inline_payload(name: str = "demo1.pdf", **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "files": [
            {
                "source": {
                    "type": "inline",
                    "name": name,
                    "data": base64.b64encode(PDF_BYTES).decode(),
                }
            }
        ],
        "tier": "flash",
        "output_formats": ["markdown", "middle_json"],
    }
    payload.update(overrides)
    return payload


def _wait_terminal(client: TestClient, job_id: str, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = client.get(f"/v1/parse/jobs/{job_id}").json()
        if state["status"] in {"completed", "partial", "failed", "canceled"}:
            return state
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} 未在 {timeout}s 内进入终态")


def _wait_running(client: TestClient, job_id: str, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = client.get(f"/v1/parse/jobs/{job_id}").json()
        if state["status"] == "running":
            return state
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} 未在 {timeout}s 内进入 running")


# ---------------------------------------------------------------- jobs 面


def test_create_job_response_shape_is_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_parse(monkeypatch)
    with TestClient(_app(tmp_path)) as client:
        created = client.post("/v1/parse/jobs", json=_inline_payload())
        assert created.status_code == 202
        body = created.json()
        assert set(body) == JOB_CREATE_KEYS
        assert body["status"] == "queued"
        assert body["tier"] == "flash"
        assert body["access_level"] == "anonymous"
        assert body["output_formats"] == ["markdown", "middle_json"]
        assert set(body["progress"]) == JOB_PROGRESS_KEYS
        assert body["progress"] == {"completed": 0, "failed": 0, "total": 1}
        assert set(body["links"]) == JOB_LINKS_KEYS
        assert body["links"]["self"] == f"/v1/parse/jobs/{body['job_id']}"
        assert body["queued_ahead"] == 0
        assert len(body["files"]) == 1
        entry = body["files"][0]
        assert set(entry) == JOB_FILE_KEYS
        assert entry["status"] == "queued"
        assert entry["name"] == "demo1.pdf"
        assert entry["page_range"] == ""
        assert entry["progress"] is None


def test_completed_job_carries_outputs_and_parser_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_parse(monkeypatch)
    with TestClient(_app(tmp_path)) as client:
        job_id = client.post("/v1/parse/jobs", json=_inline_payload()).json()["job_id"]
        state = _wait_terminal(client, job_id)
        assert set(state) == JOB_DETAIL_KEYS
        assert state["status"] == "completed"
        assert state["started_at"] is not None and state["finished_at"] is not None
        assert state["progress"] == {"completed": 1, "failed": 0, "total": 1}
        entry = state["files"][0]
        assert set(entry) == JOB_FILE_KEYS
        assert entry["status"] == "completed"
        assert entry["page_range"] == "1"
        assert set(entry["parse"]) == FILE_PARSE_KEYS
        # ADR-0040：fork 版本号是 job 结果里可归因的字段，不是缓存键。
        assert entry["parse"]["parser_version"] == api_server_module.__version__
        assert set(entry["output_files"]) == OUTPUT_FILE_KEYS
        for name in ("markdown", "middle_json"):
            assert set(entry["output_files"][name]) == OUTPUT_REF_KEYS
            assert entry["output_files"][name]["bytes"] > 0
        assert entry["output_files"]["layout_pdf_translated"] is None
        assert entry["error"] is None


def test_running_job_exposes_page_progress_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()
    _stub_parse(monkeypatch, started=started, release=release)
    try:
        with TestClient(_app(tmp_path)) as client:
            job_id = client.post("/v1/parse/jobs", json=_inline_payload()).json()["job_id"]
            assert started.wait(30)
            running = _wait_running(client, job_id)
            assert set(running["files"][0]["progress"]) == FILE_PROGRESS_KEYS
            assert running["files"][0]["progress"]["total_pages"] == 13
            assert running["files"][0]["progress"]["stage"] == "ocr"
    finally:
        release.set()


def test_job_list_uses_object_list_pagination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_parse(monkeypatch)
    with TestClient(_app(tmp_path)) as client:
        job_id = client.post("/v1/parse/jobs", json=_inline_payload()).json()["job_id"]
        _wait_terminal(client, job_id)
        listing = client.get("/v1/parse/jobs?limit=5&offset=0").json()
        assert set(listing) == LIST_KEYS
        assert listing["object"] == "list"
        assert set(listing["data"][0]) == JOB_LIST_ITEM_KEYS
        assert listing["data"][0]["file_count"] == 1
        assert listing["has_more"] is False


def test_job_cancel_verb_is_delete_and_terminal_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_parse(monkeypatch)
    with TestClient(_app(tmp_path)) as client:
        job_id = client.post("/v1/parse/jobs", json=_inline_payload()).json()["job_id"]
        _wait_terminal(client, job_id)
        conflict = client.delete(f"/v1/parse/jobs/{job_id}")
        assert conflict.status_code == 409
        assert set(conflict.json()["error"]) == ERROR_ENVELOPE_KEYS
        assert conflict.json()["error"]["code"] == "job_already_terminal"


def test_missing_job_error_envelope(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        missing = client.get("/v1/parse/jobs/job_does_not_exist")
        assert missing.status_code == 404
        error = missing.json()["error"]
        assert set(error) == ERROR_ENVELOPE_KEYS
        assert error["type"] == "invalid_request_error"
        assert error["code"] == "job_not_found"


# ---------------------------------------------------------------- uploads / files


def test_uploads_three_stage_flow_shape(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        created = client.post(
            "/v1/uploads",
            json={"filename": "x.pdf", "bytes": len(PDF_BYTES), "mime_type": "application/pdf"},
        )
        assert created.status_code == 200
        upload = created.json()
        assert set(upload) == UPLOAD_KEYS
        assert upload["object"] == "upload"
        assert upload["status"] == "pending"
        assert upload["purpose"] == "parse"
        assert upload["file"] is None
        assert upload["upload_method"] == "PUT"
        assert set(upload["upload_headers"]) == {"Content-Type"}
        upload_id = upload["id"]

        put = client.put(
            f"/v1/uploads/{upload_id}/content",
            content=PDF_BYTES,
            headers={"Content-Type": "application/pdf"},
        )
        assert put.status_code == 200
        assert put.content == b""

        status = client.get(f"/v1/uploads/{upload_id}").json()
        assert set(status) == UPLOAD_KEYS
        assert status["status"] == "pending"
        assert status["upload_url"] is None

        completed = client.post(f"/v1/uploads/{upload_id}/complete", json={}).json()
        assert set(completed) == UPLOAD_KEYS
        assert completed["status"] == "completed"
        assert set(completed["file"]) == FILE_KEYS
        assert completed["file"]["purpose"] == "parse"

        other = client.post(
            "/v1/uploads",
            json={"filename": "y.pdf", "bytes": len(PDF_BYTES), "mime_type": "application/pdf"},
        ).json()
        cancelled = client.post(f"/v1/uploads/{other['id']}/cancel").json()
        # 注意：上传用 cancelled（双 l），任务/文件用 canceled（单 l）。
        assert cancelled["status"] == "cancelled"


def test_files_listing_and_content_access_rules(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        upload = client.post(
            "/v1/uploads",
            json={"filename": "x.pdf", "bytes": len(PDF_BYTES), "mime_type": "application/pdf"},
        ).json()
        client.put(
            f"/v1/uploads/{upload['id']}/content",
            content=PDF_BYTES,
            headers={"Content-Type": "application/pdf"},
        )
        input_file = client.post(f"/v1/uploads/{upload['id']}/complete", json={}).json()["file"]

        single = client.get(f"/v1/files/{input_file['id']}").json()
        assert set(single) == FILE_KEYS
        assert single["purpose"] == "parse"

        # 匿名级别下输入文件不可回读（ADR-0035 持久 token 才开放）。
        blocked = client.get(f"/v1/files/{input_file['id']}/content")
        assert blocked.status_code == 403

        listing = client.get("/v1/files?limit=5&offset=0").json()
        assert set(listing) == LIST_KEYS
        assert set(listing["data"][0]) == FILE_KEYS

        removed = client.delete(f"/v1/files/{input_file['id']}")
        assert removed.status_code in {200, 204}
        assert client.get(f"/v1/files/{input_file['id']}").status_code == 404


# ---------------------------------------------------------------- 只读元数据与监控


def test_health_usage_and_tiers_shape(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        health = client.get("/v1/health").json()
        assert set(health) == {"status", "version", "features"}
        assert health["status"] == "ok"
        # features.sources 与上游同词表（Tasks 输入通道）；jobs 词表在 parse_sources。
        assert set(health["features"]) == {
            "webhook",
            "output_formats",
            "sources",
            "task_output_formats",
            "parse_sources",
        }
        assert "upload" in health["features"]["sources"]
        # P3 依据：能力广告里目前没有 tiers/task_output_formats，客户端无法协商档位。
        assert "tiers" not in health["features"]

        usage = client.get("/v1/usage").json()
        assert set(usage) == USAGE_KEYS
        assert usage["object"] == "usage"
        assert set(usage["current"]) == {"pages_processed", "files_processed", "jobs_created"}
        assert set(usage["limits"]) == {
            "max_pages_per_file",
            "max_file_size_bytes",
            "max_files_per_job",
            "max_concurrent_jobs",
            "max_file_retention_days",
        }

        tiers = client.get("/v1/tiers").json()
        # /v1/tiers 是分页列表的退化形状：没有游标字段。
        assert set(tiers) == TIERS_KEYS
        assert set(tiers["data"][0]) == {"id", "description", "current_model"}


def test_monitor_state_shape_is_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_server_module, "models_warm", lambda: False)
    with TestClient(_app(tmp_path)) as client:
        state = client.get("/monitor/state").json()
        assert set(state) == MONITOR_STATE_KEYS
        assert state["schema_version"] == 2
        assert state["ok"] is True
        assert set(state["queue"]) == {"pending", "running"}
        assert set(state["api"]) == {"source", "port", "version", "features", "tiers"}


# ---------------------------------------------------------------- 词表差异表


def test_status_vocabulary_delta(tmp_path: Path) -> None:
    """jobs ↔ Tasks 状态词表差异；统一它必须改这里。"""
    assert set(api_server_module.JobStatus.__args__) == JOBS_JOB_STATUS  # type: ignore[attr-defined]
    assert set(api_server_module.FileStatus.__args__) == JOBS_FILE_STATUS  # type: ignore[attr-defined]
    assert set(TaskStatus.__args__) == TASKS_TASK_STATUS  # type: ignore[attr-defined]
    assert set(TaskFileState.__args__) == TASKS_FILE_STATE  # type: ignore[attr-defined]

    # fork 的 job 没有 waiting-file：输入必须先存在；Tasks 用 waiting-file 表达等待客户端上传。
    assert "waiting-file" not in JOBS_JOB_STATUS
    assert "waiting-file" in TASKS_TASK_STATUS
    # fork 的文件状态里没有 canceled，取消只在 job 级表达。
    assert "canceled" not in JOBS_FILE_STATUS
    assert "canceled" in TASKS_FILE_STATE
    # 上传用词是 cancelled，和 job/file 的 canceled 不同。
    assert "cancelled" in JOBS_UPLOAD_STATUS
    assert "canceled" not in JOBS_UPLOAD_STATUS


def test_jobs_and_tasks_end_to_end_endpoint_sets_are_disjoint(tmp_path: Path) -> None:
    """两条异步面在路由层完全不相交：Tasks 只有 4 个端点，jobs 只有它自己的 5 个。"""
    with TestClient(_app(tmp_path)) as client:
        paths = set(client.get("/openapi.json").json()["paths"])
    jobs_paths = {path for path in paths if "/parse/jobs" in path}
    assert jobs_paths == {"/v1/parse/jobs", "/v1/parse/jobs/{job_id}"}
    # F1 之后 api-server 直接挂 Tasks 面（ADR-0041），/v1/tasks* 成为 fork 服务的一部分。
    assert {path for path in paths if path.startswith("/v1/tasks")} == {
        "/v1/tasks",
        "/v1/tasks/{task_id}",
        "/v1/tasks/{task_id}/uploads/{file_id}",
        "/v1/tasks/{task_id}/cancel",
    }
