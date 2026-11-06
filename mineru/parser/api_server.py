# Copyright (c) Opendatalab. All rights reserved.
"""MinerU v1 REST API — Pydantic models and FastAPI route definitions.

The API surface defined here matches the NEW-API.md specification.
All route handlers are stubs (raise 501 Not Implemented) — only the
contract (models, path/query params, response schemas, status codes)
is defined.  Business logic belongs in downstream integration modules.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import pathlib
import re
import secrets
import shutil
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Annotated, Any, AsyncIterator, Awaitable, Callable, Literal, NoReturn, TypedDict, cast
from urllib.parse import quote, urlparse

import click
import httpx
import uvicorn
import uvicorn.config
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Path, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import State
from starlette.middleware.cors import CORSMiddleware

from ..config import VlmConfig
from ..config import get_config
from ..errors import MineruError
from ..filetypes import (
    PARSEABLE_EXTENSIONS,
    batch_effective_parse_tier,
    file_type_for_extension,
    is_flash_only_parse_extension,
)
from ..model.ocr.language import PUBLIC_OCR_LANGUAGES, validate_public_ocr_lang
from ..model.runtime.lifecycle import models_warm, unload_idle_models
from ..queue import QueueFullError, QueueStore, QueueTask, default_queue_db_path
from ..types import SERVER_TIERS, TIERS_BY_SERVER_TIER, DeploymentTier, PageInfo, ServerTier, Tier, select_default_quality_tier
from ..utils.async_utils import drain_future, run_sync
from ..model.runtime.ownership import RuntimeOwner, runtime_owner
from ..utils.logger import configure_global_log_level
from ..utils.stdio import configure_standard_streams
from ..version import __version__
from . import parse_async
from .base import ParseResult
from .monitor_routes import MonitorDeps, build_monitor_router
from .page_range import (
    PAGE_RANGE_DESCRIPTION,
    normalize_page_range_input,
)
from .page_range import (
    count_pages_in_range as _count_pages_in_range,
)
from .page_range import (
    format_page_range as _compact_page_numbers,
)
from .process_control import ManagedProcessControlWatcher
from .tier import (
    ParserRuntimeOptions,
    TierDependencyError,
    effort_for_tier,
    ensure_tier_runtime_dependencies,
    runtime_options_for_tier,
)
from ..integrations.docvortex import MinerUMetadata
from ..model.vlm.errors import is_fatal_engine_error
from ..task_types import TaskFileState, TaskOutputFormat
from ..tasks.contracts import TaskPagesProgress, TaskProgress
from ..tasks.errors import raise_api_error
from ..tasks.execution import TaskExecution, TaskInputMetadata, execution_timestamp, new_execution_id
from .jobs_contracts import OutputFileRef, OutputFiles
from .jobs_outputs import (
    OutputDeps,
    build_self_contained_zip_output,
    collect_outputs,
    compute_layout_quality,
    render_layout_pdf_bytes,
    render_translated_layout_pdf_bytes,
)
from .jobs_translate import TranslateRequest, require_translate_credentials, translate_parse_result
from .payload_bytes import (
    json_utf8_bytes,
    sanitize_json_for_utf8,
    sanitize_surrogates,
    text_utf8_bytes,
)

_DEFAULT_API_SERVER_TIER: ServerTier = "standard"
_API_SERVER_LANGUAGES = PUBLIC_OCR_LANGUAGES
_MAX_INLINE_BYTES_DEFAULT = 1024 * 1024
_MAX_FILES_PER_JOB_DEFAULT = 100
_MAX_FILE_SIZE_BYTES_DEFAULT = 209715200
# 上游执行内核用独立名字表达 URL 拉取上限，取值与单文件上限一致。
_MAX_URL_BYTES_DEFAULT = _MAX_FILE_SIZE_BYTES_DEFAULT
_LOCAL_PARSE_OUTPUT_FORMATS: tuple[OutputFormat, ...] = (
    "markdown",
    "middle_json",
    "structured_content",
    "layout_quality",
    "layout_pdf",
    "zip",
)
_BASE_PARSE_SOURCES: tuple[SourceType, ...] = ("file_id", "url", "inline")
logger = logging.getLogger("mineru.parser.api_server")

# fork 扩展的字节编码 helper 已搬到 payload_bytes，这里保留旧名字给内部调用方与测试。
_sanitize_surrogates = sanitize_surrogates
_sanitize_json_for_utf8 = sanitize_json_for_utf8
_text_utf8_bytes = text_utf8_bytes
_json_utf8_bytes = json_utf8_bytes


def _build_self_contained_zip_output(result: ParseResult) -> bytes:
    """fork 扩展：自包含解析 zip（实现在 jobs_outputs，这里保留可替换的调用点）。"""
    return build_self_contained_zip_output(result)


def _render_layout_pdf_bytes(pdf_bytes: bytes, result: ParseResult, page_range: str) -> bytes:
    """fork 扩展：在原始完整 PDF 上绘制版面框（实现在 jobs_outputs）。"""
    return render_layout_pdf_bytes(pdf_bytes, result, page_range)


def _render_translated_layout_pdf_bytes(result: ParseResult) -> bytes:
    """fork 扩展：译文按原始版面渲染为 PDF（实现在 jobs_outputs）。"""
    return render_translated_layout_pdf_bytes(result)


def _compute_layout_quality(result: ParseResult, book_name: str) -> dict:
    """fork 扩展：版面质量评分（实现在 jobs_outputs）。"""
    return compute_layout_quality(result, book_name)


async def _translate_parse_result(result: ParseResult, translate: TranslateRequest) -> ParseResult:
    """fork 扩展：翻译 ParseResult（实现在 jobs_translate）。"""
    return await translate_parse_result(result, translate)


class ParseServerStartupError(RuntimeError):
    """Raised when the parse server cannot start because of local setup."""


# ── literal type aliases ────────────────────────────────────────────

JobStatus = Literal["queued", "running", "completed", "partial", "failed", "canceled"]
"""Job lifecycle states."""

FileStatus = Literal["queued", "running", "completed", "failed"]
"""Per-file status within a job."""

UploadStatus = Literal["pending", "completed", "cancelled", "expired"]
"""Upload lifecycle states."""

OutputFormat = Literal[
    "markdown",
    "middle_json",
    "structured_content",
    "layout_quality",
    "layout_pdf",
    "html",
    "latex",
    "docx",
    "zip",
]
"""Output artifact formats."""

OutputFormatReqToken = Literal["html", "latex", "docx"]
"""Output formats that require a valid API key."""

SourceType = Literal["file_id", "url", "inline", "local"]
"""File source types."""

AccessLevel = Literal["anonymous", "registered"]
"""Account access level determined by API Key."""

FilePurpose = Literal["parse", "parse_output", "input_image"]
"""File purpose: source files, parse artifacts, or chat/response input images."""

# ── helper ───────────────────────────────────────────────────────────


def _env_flag(name: str, default: bool = True) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    val = os.getenv(name)
    if val is None or not val.strip():
        return default
    try:
        return float(val)
    except ValueError:
        return default


# ═══════════════════════════════════════════════════════════════════════
#  MODELS
# ═══════════════════════════════════════════════════════════════════════

_PYDANTIC_CONFIG = ConfigDict(extra="forbid")


# ── Error ────────────────────────────────────────────────────────────


class ErrorDetail(BaseModel):
    model_config = _PYDANTIC_CONFIG
    type: str
    code: str | None = None
    message: str
    param: str | None = None


class ErrorResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    error: ErrorDetail


class ApiServerError(Exception):
    """Structured API error raised by parser API business logic."""

    def __init__(self, status_code: int, error: ErrorDetail) -> None:
        super().__init__(error.message)
        self.status_code = status_code
        self.error = error


def _raise_api_error(
    status_code: int,
    *,
    error_type: str,
    code: str | None,
    message: str,
    param: str | None = None,
) -> NoReturn:
    raise ApiServerError(
        status_code,
        ErrorDetail(
            type=error_type,
            code=code,
            message=message,
            param=param,
        ),
    )


def _error_response(status_code: int, error: ErrorDetail) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(error=error).model_dump(by_alias=True),
    )


def _error_type_for_status(status_code: int) -> str:
    if status_code == 401:
        return "authentication_error"
    if status_code == 403:
        return "permission_error"
    if status_code == 429:
        return "rate_limit_error"
    if 400 <= status_code < 500:
        return "invalid_request_error"
    return "api_error"


def _validation_error_param(exc: RequestValidationError) -> str | None:
    for err in exc.errors():
        loc = err.get("loc", ())
        parts = [str(part) for part in loc if part not in ("body", "query", "path")]
        if parts:
            return ".".join(parts)
    return None


def _validation_error_message(exc: RequestValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return "Invalid request."
    first = errors[0]
    loc = first.get("loc", ())
    parts = [str(part) for part in loc if part not in ("body", "query", "path")]
    field = ".".join(parts)
    msg = str(first.get("msg", "Invalid value"))
    if field:
        return f"Invalid request: {field}: {msg}"
    return f"Invalid request: {msg}"


def _validation_error_code(exc: RequestValidationError) -> str:
    for err in exc.errors():
        loc = tuple(err.get("loc", ()))
        if err.get("type") == "union_tag_invalid" and "source" in loc:
            return "unsupported_source"
    return "invalid_request"


def _http_exception_error(exc: HTTPException) -> ErrorDetail:
    detail = exc.detail
    if isinstance(detail, dict):
        candidate = detail.get("error")
        if isinstance(candidate, dict):
            return ErrorDetail.model_validate(candidate)
        nested = detail.get("detail")
        if isinstance(nested, dict) and isinstance(nested.get("error"), dict):
            return ErrorDetail.model_validate(nested["error"])
    message = str(detail) if detail else "HTTP error"
    return ErrorDetail(
        type=_error_type_for_status(exc.status_code),
        code="api_error" if exc.status_code >= 500 else "invalid_request",
        message=message,
    )


# ── Health ───────────────────────────────────────────────────────────


class HealthFeatures(BaseModel):
    model_config = _PYDANTIC_CONFIG
    webhook: bool = False
    output_formats: list[OutputFormat] = Field(default_factory=lambda: list(_LOCAL_PARSE_OUTPUT_FORMATS))
    sources: list[SourceType] = Field(default_factory=lambda: list(_BASE_PARSE_SOURCES))


class HealthResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    status: str = "ok"
    version: str
    features: HealthFeatures = Field(default_factory=HealthFeatures)


# ── Models API ───────────────────────────────────────────────────────


class ModelInfo(BaseModel):
    model_config = _PYDANTIC_CONFIG
    id: str
    object: Literal["model"] = "model"
    created: int
    owned_by: str = "mineru"
    description: str | None = None


class ModelListResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    object: Literal["list"] = "list"
    data: list[ModelInfo]


# ── Tiers API ────────────────────────────────────────────────────────


class TierInfo(BaseModel):
    model_config = _PYDANTIC_CONFIG
    id: Tier
    description: str
    current_model: str | None = None


class TierListResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    object: Literal["list"] = "list"
    data: list[TierInfo]


class TierInfoData(TypedDict):
    id: Tier
    description: str
    current_model: str


# ── Upload ───────────────────────────────────────────────────────────


class ExpiresAfter(BaseModel):
    model_config = _PYDANTIC_CONFIG
    anchor: Literal["created_at"] = "created_at"
    seconds: int = Field(default=3600, ge=3600, le=2592000)


class CreateUploadRequest(BaseModel):
    model_config = _PYDANTIC_CONFIG
    filename: str = Field(min_length=1)
    bytes: int = Field(gt=0)
    mime_type: str = Field(min_length=1)
    purpose: Literal["parse", "input_image"] = "parse"
    sha256sum: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expires_after: ExpiresAfter | None = None


class CompleteUploadRequest(BaseModel):
    model_config = _PYDANTIC_CONFIG
    sha256sum: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class UploadResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    id: str
    object: Literal["upload"] = "upload"
    bytes: int
    created_at: int
    expires_at: int
    filename: str
    purpose: FilePurpose = "parse"
    mime_type: str
    sha256sum: str | None = None
    status: UploadStatus
    upload_url: str | None = None
    upload_method: Literal["PUT"] | None = None
    upload_headers: dict[str, str] | None = None
    file: FileObjectModel | None = None


# ── File ─────────────────────────────────────────────────────────────


class FileObjectModel(BaseModel):
    """A file resource (source or parse output)."""

    model_config = _PYDANTIC_CONFIG
    id: str
    object: Literal["file"] = "file"
    bytes: int
    created_at: int
    expires_at: int | None = None
    filename: str
    purpose: FilePurpose
    sha256sum: str | None = None


class FileDeletionResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    id: str
    object: Literal["file"] = "file"
    deleted: bool = True


class FileListResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    object: Literal["list"] = "list"
    data: list[FileObjectModel]
    first_id: str | None = None
    last_id: str | None = None
    has_more: bool = False


# ── Job sources ──────────────────────────────────────────────────────


class FileIdSource(BaseModel):
    model_config = _PYDANTIC_CONFIG
    type: Literal["file_id"] = "file_id"
    file_id: str


class UrlSource(BaseModel):
    model_config = _PYDANTIC_CONFIG
    type: Literal["url"] = "url"
    url: str


class InlineSource(BaseModel):
    model_config = _PYDANTIC_CONFIG
    type: Literal["inline"] = "inline"
    name: str = Field(min_length=1)
    data: str = Field(min_length=1)


class LocalSource(BaseModel):
    model_config = _PYDANTIC_CONFIG
    type: Literal["local"] = "local"
    path: str = Field(min_length=1)


FileSource = Annotated[
    FileIdSource | UrlSource | InlineSource | LocalSource,
    Field(discriminator="type"),
]


class JobFileEntry(BaseModel):
    model_config = _PYDANTIC_CONFIG
    source: FileSource
    page_range: str | None = Field(default=None, description=PAGE_RANGE_DESCRIPTION, examples=["1-5,8,r3-r1", "all"])


class CallbackConfig(BaseModel):
    model_config = _PYDANTIC_CONFIG
    url: str
    secret: str | None = None


class CreateJobRequest(BaseModel):
    model_config = _PYDANTIC_CONFIG
    files: list[JobFileEntry] = Field(min_length=1, max_length=_MAX_FILES_PER_JOB_DEFAULT)
    tier: Tier | None = None
    ocr_mode: Literal["auto", "txt", "ocr"] = Field(
        default="auto", description="OCR mode for this parse job: auto-detect, native text, or forced OCR."
    )
    output_formats: list[str] = ["markdown"]
    callback: CallbackConfig | None = None
    translate: TranslateRequest | None = Field(
        default=None, description="fork 扩展：请求翻译时，输出基于译文（含译文版面 layout.pdf）。"
    )


# ── Job responses ────────────────────────────────────────────────────


class JobLinks(BaseModel):
    model_config = _PYDANTIC_CONFIG
    self: str
    cancel: str


class JobProgress(BaseModel):
    model_config = _PYDANTIC_CONFIG
    completed: int = 0
    failed: int = 0
    total: int = 0


class FileParseInfo(BaseModel):
    model_config = _PYDANTIC_CONFIG
    model_used: str | None = None
    duration_ms: int | None = None
    parser_version: str | None = None


class FileProgress(BaseModel):
    """fork 扩展：PDF 页级进度，仅 job running 且文件未达终态期间出现。"""

    model_config = _PYDANTIC_CONFIG
    current_page: int = 0
    total_pages: int = 0
    stage: str = ""


class JobFileResult(BaseModel):
    model_config = _PYDANTIC_CONFIG
    file_id: str | None = None
    name: str
    page_range: str
    status: FileStatus
    parse: FileParseInfo | None = None
    output_files: OutputFiles | None = None
    progress: FileProgress | None = None
    error: ErrorDetail | None = None


class JobAsyncResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    job_id: str
    status: JobStatus
    created_at: str  # ISO-8601 UTC
    started_at: str | None = None
    finished_at: str | None = None
    tier: Tier
    output_formats: list[OutputFormat]
    access_level: AccessLevel
    progress: JobProgress | None = None
    files: list[JobFileResult]
    links: JobLinks
    queued_ahead: int | None = None
    model_status: Literal["loading", "ready"] | None = None


class JobListItem(BaseModel):
    model_config = _PYDANTIC_CONFIG
    job_id: str
    status: JobStatus
    created_at: str
    file_count: int


class JobListResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    object: Literal["list"] = "list"
    data: list[JobListItem]
    first_id: str | None = None
    last_id: str | None = None
    has_more: bool = False


class JobCancelResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    job_id: str
    status: Literal["canceled"] = "canceled"
    canceled_at: str


# ── Usage ────────────────────────────────────────────────────────────


class UsageBillingPeriod(BaseModel):
    model_config = _PYDANTIC_CONFIG
    start: str  # ISO-8601
    end: str | None = None


class UsageCurrent(BaseModel):
    model_config = _PYDANTIC_CONFIG
    pages_processed: int = 0
    files_processed: int = 0
    jobs_created: int = 0


class UsageLimits(BaseModel):
    model_config = _PYDANTIC_CONFIG
    max_pages_per_file: int = 1000
    max_file_size_bytes: int = _MAX_FILE_SIZE_BYTES_DEFAULT
    max_files_per_job: int = _MAX_FILES_PER_JOB_DEFAULT
    max_concurrent_jobs: int = 1
    max_file_retention_days: int | None = None


class UsageResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    object: Literal["usage"] = "usage"
    access_level: AccessLevel
    billing_period: UsageBillingPeriod
    current: UsageCurrent
    limits: UsageLimits


# ═══════════════════════════════════════════════════════════════════════
#  STORE
# ═══════════════════════════════════════════════════════════════════════


@dataclass
class _UploadRecord:
    id: str
    filename: str
    bytes: int
    mime_type: str
    created_at: int
    expires_at: int
    purpose: FilePurpose = "parse"
    sha256sum: str | None = None
    status: UploadStatus = "pending"
    file_id: str | None = None  # set on complete


@dataclass
class _FileRecord:
    id: str
    filename: str
    bytes: int
    created_at: int
    purpose: FilePurpose
    sha256sum: str | None = None
    expires_at: int | None = None
    upload_id: str | None = None
    # Tasks 内核用它记录产物归属的执行，做结果租约；jobs 路径不填。
    job_id: str | None = None


class FileStore:
    """Content-addressed blob storage with in-memory metadata."""

    def __init__(self, root: pathlib.Path, retention_seconds: int = 86400) -> None:
        self._root = root
        self._blobs = root / "blobs"
        self._blobs.mkdir(parents=True, exist_ok=True)
        self._uploads: dict[str, _UploadRecord] = {}
        self._files: dict[str, _FileRecord] = {}
        # Tasks 内核的输入租约与产物索引；jobs 路径不使用。_lock 必须是 RLock：
        # reserve_file_id 持锁期间会调 _allocate_file_id 再取同一把锁。
        self._lock = threading.RLock()
        self._id_lock = self._lock
        self.retention_seconds = retention_seconds
        self._pins: dict[str, int] = {}
        self._job_output_pins: dict[str, set[str]] = {}
        self._allocated_file_ids: set[str] = set()
        self._reserved_output_ids: set[str] = set()
        self._task_file_ids: set[str] = set()

    # ── ID generation ────────────────────────────────────────────────

    @staticmethod
    def _new_upload_id() -> str:
        return "upload_" + secrets.token_hex(12)

    def _allocate_file_id(self) -> str:
        """检查产物、源文件和仍被任务持有的 ID，避免覆盖活跃资源。"""
        with self._id_lock:
            while True:
                file_id = self._new_file_id()
                if file_id not in self._allocated_file_ids and file_id not in self._files:
                    self._allocated_file_ids.add(file_id)
                    return file_id

    def reserve_file_id(self, *, task_owned: bool = True) -> str:
        """只预留公共产物 ID，完成前不建立可查询的 Files 对象。"""
        with self._id_lock:
            file_id = self._allocate_file_id()
            self._reserved_output_ids.add(file_id)
            if task_owned:
                self._task_file_ids.add(file_id)
            return file_id

    def forget_file_id(self, file_id: str) -> None:
        """任务记录过期后回收 ID 索引，仍存在的 Files 资源继续阻止占用。"""
        with self._id_lock:
            self._task_file_ids.discard(file_id)
            self._reserved_output_ids.discard(file_id)
            if file_id not in self._files:
                self._allocated_file_ids.discard(file_id)

    def discard_file_id(self, file_id: str) -> None:
        """取消未发布的产物及其预留，迟到写出不得重新注册该 ID。"""
        with self._id_lock:
            self._reserved_output_ids.discard(file_id)
            record = self._files.get(file_id)
            if record is not None and record.purpose == "parse_output":
                self._files.pop(file_id)

    @staticmethod
    def _new_file_id() -> str:
        return "file-" + secrets.token_hex(12)

    # ── blob helpers ─────────────────────────────────────────────────

    @staticmethod
    def _blob_path(sha256hex: str) -> pathlib.PurePosixPath:
        return pathlib.PurePosixPath(sha256hex[:2]) / sha256hex[2:]

    def _blob_abs(self, sha256hex: str) -> pathlib.Path:
        return self._blobs / self._blob_path(sha256hex)

    def blob_exists(self, sha256hex: str) -> bool:
        return self._blob_abs(sha256hex).is_file()

    def store_blob(self, data: bytes, *, sha256hex: str) -> None:
        p = self._blob_abs(sha256hex)
        if not p.is_file():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

    def read_blob(self, sha256hex: str) -> bytes:
        p = self._blob_abs(sha256hex)
        if not p.is_file():
            raise FileNotFoundError(sha256hex)
        return p.read_bytes()

    # ── uploads ──────────────────────────────────────────────────────

    def create_upload(self, req: CreateUploadRequest, *, base_url: str = "") -> UploadResponse:
        now = int(time.time())
        expires_seconds = req.expires_after.seconds if req.expires_after else 3600

        # sha256sum dedup
        if req.sha256sum and self.blob_exists(req.sha256sum):
            file_id = self._new_file_id()
            self._files[file_id] = _FileRecord(
                id=file_id,
                filename=req.filename,
                bytes=req.bytes,
                created_at=now,
                purpose=req.purpose,
                sha256sum=req.sha256sum,
                expires_at=now + expires_seconds,
            )
            upload_id = self._new_upload_id()
            self._uploads[upload_id] = _UploadRecord(
                id=upload_id,
                filename=req.filename,
                bytes=req.bytes,
                mime_type=req.mime_type,
                created_at=now,
                expires_at=now + expires_seconds,
                purpose=req.purpose,
                sha256sum=req.sha256sum,
                status="completed",
                file_id=file_id,
            )
            return self._make_upload_response(self._uploads[upload_id], base_url=base_url, expose_upload_url=True)

        upload_id = self._new_upload_id()
        self._uploads[upload_id] = _UploadRecord(
            id=upload_id,
            filename=req.filename,
            bytes=req.bytes,
            mime_type=req.mime_type,
            created_at=now,
            expires_at=now + expires_seconds,
            purpose=req.purpose,
            sha256sum=req.sha256sum,
        )
        return self._make_upload_response(self._uploads[upload_id], base_url=base_url, expose_upload_url=True)

    def get_upload(self, upload_id: str) -> _UploadRecord:
        rec = self._uploads.get(upload_id)
        if rec is None:
            _raise_api_error(
                404,
                error_type="invalid_request_error",
                code="upload_not_found",
                message=f"Upload {upload_id} not found",
            )
        if rec.status == "pending" and int(time.time()) >= rec.expires_at:
            # 惰性过期：过期后 pending 记录转为终态并丢弃暂存数据，PUT/complete/cancel 均收到 409。
            rec.status = "expired"
            (self._blobs / "_uploads" / upload_id).unlink(missing_ok=True)
        return rec

    def _read_upload_data(self, upload_id: str) -> bytes:
        p = self._blobs / "_uploads" / upload_id
        if not p.is_file():
            _raise_api_error(
                409,
                error_type="invalid_request_error",
                code="upload_not_ready",
                message="Upload bytes not yet received",
            )
        return p.read_bytes()

    def complete_upload(self, upload_id: str, sha256hex: str | None) -> UploadResponse:
        rec = self.get_upload(upload_id)
        if rec.status == "completed":
            _raise_api_error(
                409,
                error_type="invalid_request_error",
                code="upload_already_terminal",
                message="Upload is already completed",
            )
        if rec.status in ("cancelled", "expired"):
            _raise_api_error(
                409,
                error_type="invalid_request_error",
                code="upload_already_terminal",
                message=f"Upload is {rec.status}",
            )

        # compute sha256 from uploaded data if not provided
        data = self._read_upload_data(upload_id)
        if len(data) != rec.bytes:
            _raise_api_error(
                413,
                error_type="invalid_request_error",
                code="upload_size_mismatch",
                message=f"Upload expects {rec.bytes} bytes, received {len(data)}",
            )
        actual_sha = hashlib.sha256(data).hexdigest()

        if sha256hex and sha256hex != actual_sha:
            _raise_api_error(
                400,
                error_type="invalid_request_error",
                code="file_hash_mismatch",
                message="SHA-256 mismatch",
            )
        if rec.sha256sum and rec.sha256sum != actual_sha:
            _raise_api_error(
                400,
                error_type="invalid_request_error",
                code="file_hash_mismatch",
                message="SHA-256 mismatch",
            )

        # move from upload blob to content-addressed blob
        sha = sha256hex or actual_sha
        if not self.blob_exists(sha):
            self.store_blob(data, sha256hex=sha)
        # remove temp upload blob
        (self._blobs / "_uploads" / upload_id).unlink(missing_ok=True)

        now = int(time.time())
        file_id = self._new_file_id()
        self._files[file_id] = _FileRecord(
            id=file_id,
            filename=rec.filename,
            bytes=rec.bytes,
            created_at=now,
            purpose=rec.purpose,
            sha256sum=sha,
            expires_at=rec.expires_at,
            upload_id=upload_id,
        )
        rec.status = "completed"
        rec.file_id = file_id
        rec.sha256sum = sha
        return self._make_upload_response(rec)

    def cancel_upload(self, upload_id: str) -> UploadResponse:
        rec = self.get_upload(upload_id)
        if rec.status in ("completed", "cancelled", "expired"):
            _raise_api_error(
                409,
                error_type="invalid_request_error",
                code="upload_already_terminal",
                message=f"Upload is {rec.status}",
            )
        rec.status = "cancelled"
        return self._make_upload_response(rec)

    def store_upload_data(self, upload_id: str, data: bytes) -> None:
        """Store raw bytes for an upload (before complete)."""
        rec = self.get_upload(upload_id)
        if rec.status != "pending":
            _raise_api_error(
                409,
                error_type="invalid_request_error",
                code="upload_already_terminal",
                message=f"Upload is {rec.status}",
            )
        if len(data) != rec.bytes:
            _raise_api_error(
                413,
                error_type="invalid_request_error",
                code="upload_size_mismatch",
                message=f"Upload expects {rec.bytes} bytes, received {len(data)}",
            )
        # store temporarily under upload_id in blobs dir
        p = self._blobs / "_uploads" / upload_id
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def _make_upload_response(
        self, rec: _UploadRecord, *, base_url: str = "", expose_upload_url: bool = False
    ) -> UploadResponse:
        resp = UploadResponse(
            id=rec.id,
            bytes=rec.bytes,
            created_at=rec.created_at,
            expires_at=rec.expires_at,
            filename=rec.filename,
            mime_type=rec.mime_type,
            purpose=rec.purpose,
            sha256sum=rec.sha256sum,
            status=rec.status,
        )
        if expose_upload_url and rec.status == "pending":
            resp.upload_url = f"{base_url}/v1/uploads/{rec.id}/content"
            resp.upload_method = "PUT"
            resp.upload_headers = {"Content-Type": rec.mime_type}
        elif rec.status == "completed" and rec.file_id and rec.file_id in self._files:
            resp.file = self._make_file_object(self._files[rec.file_id])
        return resp

    # ── files ────────────────────────────────────────────────────────

    def create_file_for_output(self, filename: str, data: bytes, *, sha256hex: str | None = None) -> str:
        """Store parse-output data and return a file_id."""
        sha = sha256hex or hashlib.sha256(data).hexdigest()
        self.store_blob(data, sha256hex=sha)
        now = int(time.time())
        file_id = self._new_file_id()
        self._files[file_id] = _FileRecord(
            id=file_id,
            filename=filename,
            bytes=len(data),
            created_at=now,
            purpose="parse_output",
            sha256sum=sha,
        )
        return file_id

    def get_file(self, file_id: str) -> _FileRecord:
        rec = self._files.get(file_id)
        if rec is None:
            _raise_api_error(
                404,
                error_type="invalid_request_error",
                code="file_not_found",
                message=f"File {file_id} not found",
            )
        return rec

    @staticmethod
    def _make_file_object(rec: _FileRecord) -> FileObjectModel:
        return FileObjectModel(
            id=rec.id,
            bytes=rec.bytes,
            created_at=rec.created_at,
            expires_at=rec.expires_at,
            filename=rec.filename,
            purpose=rec.purpose,
            sha256sum=rec.sha256sum,
        )

    def read_file_data(self, file_id: str) -> bytes:
        rec = self.get_file(file_id)
        if rec.purpose != "parse_output":
            _raise_api_error(
                403,
                error_type="permission_error",
                code="feature_requires_api_key",
                message="Source files cannot be downloaded",
            )
        if rec.sha256sum is None:
            _raise_api_error(
                500,
                error_type="api_error",
                code="internal_error",
                message="File has no sha256sum",
            )
        return self.read_blob(rec.sha256sum)

    def delete_file(self, file_id: str) -> None:
        if file_id not in self._files:
            _raise_api_error(
                404,
                error_type="invalid_request_error",
                code="file_not_found",
                message=f"File {file_id} not found",
            )
        del self._files[file_id]

    def list_files(
        self,
        *,
        after: str | None,
        limit: int,
        order: str,
        purpose: FilePurpose | None,
    ) -> FileListResponse:
        recs = list(self._files.values())
        # filter
        if purpose is not None:
            recs = [r for r in recs if r.purpose == purpose]
        # sort by created_at
        reverse = order == "desc"
        recs.sort(key=lambda r: r.created_at, reverse=reverse)
        # cursor
        start = 0
        if after is not None:
            for i, r in enumerate(recs):
                if r.id == after:
                    start = i + 1
                    break
        page = recs[start : start + limit]
        return FileListResponse(
            data=[self._make_file_object(r) for r in page],
            first_id=page[0].id if page else None,
            last_id=page[-1].id if page else None,
            has_more=(start + limit) < len(recs),
        )

    # ── defaults → app state ─────────────────────────────────────────

    def install(self, app_state: State) -> None:
        app_state.file_store = self

    # ── Tasks 内核的输入租约与产物 finalize（ADR-0041 P1 切片 1a，来源上游 FileStore）

    def acquire_inputs(self, file_ids: list[str]) -> dict[str, str]:
        """提交时一次性校验输入并取得 blob 租约，文件视图到期不影响排队任务。"""
        with self._lock:
            records = {file_id: self.get_file(file_id) for file_id in file_ids}
            values = {file_id: rec.sha256sum for file_id, rec in records.items() if rec.sha256sum is not None}
            for sha in values.values():
                self._pins[sha] = self._pins.get(sha, 0) + 1
            return values


    def release_inputs(self, values: dict[str, str]) -> None:
        """最后一个排队或运行任务退出后才释放共享输入引用。"""
        with self._lock:
            for sha in values.values():
                self._pins[sha] -= 1
                if not self._pins[sha]:
                    self._pins.pop(sha)
            values.clear()


    def pin_cached_blob(self, sha: str) -> pathlib.Path | None:
        """哈希复用检查和取得传输引用保持原子性，过期视图不能被新请求复用。"""
        with self._lock:
            now = time.time()
            if not any(
                rec.sha256sum == sha and (rec.expires_at is None or rec.expires_at > now) for rec in self._files.values()
            ):
                return None
            path = self._blob_abs(sha)
            if not path.is_file():
                return None
            self._pins[sha] = self._pins.get(sha, 0) + 1
            return path


    def unpin_cached_blob(self, sha: str) -> None:
        """请求提交或校验失败后释放哈希预检的引用。"""
        with self._lock:
            self._pins[sha] -= 1
            if not self._pins[sha]:
                self._pins.pop(sha)


    def finalize_outputs(self, job_id: str, finished: float) -> None:
        """产物从任务清理完成时计时，保留亚秒精度，避免短保留期被向下取整。"""
        with self._lock:
            for rec in self._files.values():
                if rec.job_id == job_id:
                    rec.expires_at = finished + self.retention_seconds if self.retention_seconds else None
            for sha in self._job_output_pins.pop(job_id, set()):
                self._pins[sha] -= 1
                if not self._pins[sha]:
                    self._pins.pop(sha)


    def collect_expired(self) -> None:
        """回收过期视图和无引用受管 blob，启动时也可清理上次遗留的旧文件。"""
        if not self.retention_seconds:
            return
        with self._lock:
            now = time.time()
            for file_id, rec in tuple(self._files.items()):
                if rec.expires_at is not None and rec.expires_at <= now:
                    self._files.pop(file_id)
                    if file_id not in self._task_file_ids:
                        self._allocated_file_ids.discard(file_id)
            referenced = {rec.sha256sum for rec in self._files.values()} | set(self._pins)
            for prefix in self._blobs.iterdir():
                if prefix.is_symlink() or not prefix.is_dir() or not re.fullmatch(r"[0-9a-f]{2}", prefix.name):
                    continue
                for blob in prefix.iterdir():
                    sha = prefix.name + blob.name
                    if (
                        blob.is_symlink()
                        or not blob.is_file()
                        or not re.fullmatch(r"[0-9a-f]{62}(?:\.[0-9a-f]{16})?", blob.name)
                    ):
                        continue
                    if sha in referenced:
                        continue
                    # 刚写入但尚未注册的文件及当前扫描期间的写入受锁和年龄门槛保护。
                    if blob.stat().st_mtime + self.retention_seconds <= now:
                        blob.unlink(missing_ok=True)


    def _store_path(self, path: pathlib.Path, sha256sum: str) -> pathlib.Path:
        """在持有存储锁时物化共享字节，源文件和产物复用相同的原子写入。"""
        target = self._blob_abs(sha256sum)
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + "." + secrets.token_hex(8))
            try:
                shutil.copyfile(path, temporary)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        return target


    def register_source_file(
        self, filename: str, path: pathlib.Path, sha256sum: str, file_id: str | None = None, *, keep_alive: bool = False
    ) -> str:
        """从已校验的暂存文件原子注册源字节及独立的文件名视图。"""
        with self._lock:
            file_id = file_id or self._allocate_file_id()
            existing = self._files.get(file_id)
            if (
                file_id in self._task_file_ids
                or file_id in self._reserved_output_ids
                or (
                    existing is not None
                    and (existing.purpose != "parse" or existing.filename != filename or existing.sha256sum != sha256sum)
                )
            ):
                raise ValueError("File ID already belongs to another resource")
            self._allocated_file_ids.add(file_id)
            target = self._store_path(path, sha256sum)
            now = int(time.time())
            self._files[file_id] = _FileRecord(
                id=file_id,
                filename=filename,
                bytes=target.stat().st_size,
                created_at=now,
                purpose="parse",
                sha256sum=sha256sum,
                expires_at=now + self.retention_seconds if self.retention_seconds and not keep_alive else None,
            )
            return file_id


    def finalize_source_views(self, file_ids: list[str]) -> None:
        """准备完成后恢复源文件视图的正常保留期，执行所需字节另由 Job 租约保护。"""
        with self._lock:
            expires_at = int(time.time()) + self.retention_seconds if self.retention_seconds else None
            for file_id in file_ids:
                record = self._files.get(file_id)
                if record is not None:
                    record.expires_at = expires_at


    def create_file_for_output_path(self, filename: str, path: pathlib.Path, *, job_id: str, file_id: str | None = None) -> str:
        """把完整产物原子登记到预分配 ID，已取消或已消费的预留不能再次写入。"""
        hasher = hashlib.sha256()
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                hasher.update(chunk)
        sha = hasher.hexdigest()
        with self._lock:
            file_id = file_id or self.reserve_file_id(task_owned=False)
            if file_id not in self._reserved_output_ids or file_id in self._files:
                raise ValueError("Output file ID is not reserved or has already been published")
            target = self._store_path(path, sha)
            self._files[file_id] = _FileRecord(
                id=file_id,
                filename=filename,
                bytes=target.stat().st_size,
                created_at=int(time.time()),
                purpose="parse_output",
                sha256sum=sha,
                job_id=job_id,
            )
            self._reserved_output_ids.remove(file_id)
            pins = self._job_output_pins.setdefault(job_id, set())
            if sha not in pins:
                pins.add(sha)
                self._pins[sha] = self._pins.get(sha, 0) + 1
            return file_id


    def pin_output_file(self, file_id: str) -> tuple[pathlib.Path, str, str]:
        """检查产物权限并取得下载租约，防止传输途中被保留策略删除。"""
        with self._lock:
            rec = self.get_file(file_id)
            if rec.purpose != "parse_output":
                raise_api_error(
                    403,
                    code="feature_requires_api_key",
                    message="Source files cannot be downloaded",
                )
            if rec.sha256sum is None or not self._blob_abs(rec.sha256sum).is_file():
                raise_api_error(404, code="file_not_found", message="Output expired")
            self._pins[rec.sha256sum] = self._pins.get(rec.sha256sum, 0) + 1
            return self._blob_abs(rec.sha256sum), rec.filename, rec.sha256sum



# ═══════════════════════════════════════════════════════════════════════
#  DEPENDENCIES
# ═══════════════════════════════════════════════════════════════════════


def _get_store(request: Request) -> FileStore:
    return request.app.state.file_store


def _get_job_store(request: Request) -> JobStore:
    return request.app.state.job_store


def _resolve_access_level(request: Request) -> AccessLevel:
    """Return ``"registered"`` when the server has an API key configured
    (the middleware already validated it), ``"anonymous"`` otherwise."""
    return "registered" if request.app.state.api_key else "anonymous"


# ═══════════════════════════════════════════════════════════════════════
#  JOB STORE
# ═══════════════════════════════════════════════════════════════════════


_OUTPUT_FORMATS_LOCAL = set(_LOCAL_PARSE_OUTPUT_FORMATS)


def _parse_sources_for_server(*, allow_local_source: bool) -> list[SourceType]:
    sources = list(_BASE_PARSE_SOURCES)
    if allow_local_source:
        sources.append("local")
    return sources


def _decode_inline_data(data: str) -> bytes:
    try:
        return base64.b64decode(data, validate=True)
    except Exception as exc:
        raise ValueError("inline source data must be valid base64") from exc


def _validate_source_policy(
    source: FileSource,
    *,
    allow_local_source: bool,
    max_inline_bytes: int,
    allow_http_source: bool,
) -> None:
    if isinstance(source, UrlSource):
        scheme = urlparse(source.url).scheme.lower()
        if scheme == "https":
            return
        if scheme == "http" and allow_http_source:
            return
        if scheme == "http":
            raise ValueError("url source must use https unless --allow-http-source is enabled")
        raise ValueError("url source must use http or https")
    if isinstance(source, InlineSource):
        data = _decode_inline_data(source.data)
        if len(data) > max_inline_bytes:
            raise ValueError(f"inline source exceeds max_inline_bytes ({max_inline_bytes})")
        return
    if isinstance(source, LocalSource):
        if not allow_local_source:
            raise ValueError("local source is disabled; enable --allow-local-source")
        return


def _validate_job_source_policy(
    req: CreateJobRequest,
    *,
    allow_local_source: bool,
    max_inline_bytes: int,
    allow_http_source: bool,
) -> None:
    for index, entry in enumerate(req.files):
        try:
            _validate_source_policy(
                entry.source,
                allow_local_source=allow_local_source,
                max_inline_bytes=max_inline_bytes,
                allow_http_source=allow_http_source,
            )
        except ValueError as exc:
            message = str(exc)
            code = "unsupported_source" if "source" in message else "invalid_request"
            _raise_api_error(
                400,
                error_type="invalid_request_error",
                code=code,
                message=message,
                param=f"files.{index}.source",
            )


@dataclass
class _JobRecord:
    id: str
    status: JobStatus = "queued"
    created_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    tier: Tier = _DEFAULT_API_SERVER_TIER
    output_formats: list[OutputFormat] = None  # type: ignore[assignment]
    translate: TranslateRequest | None = None
    progress: JobProgress = field(default_factory=JobProgress)
    files: list[JobFileResult] = None  # type: ignore[assignment]
    links: JobLinks | None = None

    def __post_init__(self) -> None:
        if self.files is None:
            self.files = []
        if self.output_formats is None:
            self.output_formats = ["markdown"]

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 可存储的 dict (供 SQLite 持久化)。"""
        return {
            "id": self.id,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "tier": self.tier,
            "output_formats": list(self.output_formats),
            "translate": self.translate.model_dump() if self.translate else None,
            "progress": self.progress.model_dump() if self.progress else None,
            "files": [f.model_dump() for f in self.files],
            "links": self.links.model_dump() if self.links else None,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "_JobRecord":
        """从 to_dict() 的 dict 重建 _JobRecord。"""
        return cls(
            id=d["id"],
            status=d["status"],
            created_at=d["created_at"],
            started_at=d.get("started_at"),
            finished_at=d.get("finished_at"),
            tier=d["tier"],
            output_formats=d.get("output_formats") or ["markdown"],
            translate=TranslateRequest(**d["translate"]) if d.get("translate") else None,
            progress=JobProgress(**d["progress"]) if d.get("progress") else JobProgress(),
            files=[JobFileResult(**f) for f in d.get("files", [])],
            links=JobLinks(**d["links"]) if d.get("links") else None,
        )


# 任务状态 → 共享队列状态映射 (completed/partial 均视为 done)。
_JOB_TO_TASK_STATUS: dict[str, str] = {
    "queued": "pending",
    "running": "running",
    "completed": "done",
    "partial": "done",
    "failed": "failed",
    "canceled": "canceled",
}

_TERMINAL_JOB_STATUSES: frozenset[str] = frozenset({"completed", "partial", "failed", "canceled"})


class JobStore:
    """解析任务存储: 进程内执行 + 共享 SQLite 队列持久化。

    队列数据库 (:class:`mineru.queue.QueueStore`) 是任务状态的唯一事实源:
    它提供 pending 上限 (429)、排队可见性, 并允许其他进程 (CLI/doclib)
    观察与取消任务。进程内执行仍走信号量与应用租约 (:meth:`start_task`)。
    """

    def __init__(self, concurrency: int = 1, db_path: str | None = None, *, max_pending: int = 100) -> None:
        self._jobs: dict[str, _JobRecord] = {}
        self._requests: dict[str, CreateJobRequest] = {}
        self._concurrency = max(1, concurrency)
        self._semaphore = asyncio.Semaphore(self._concurrency)
        self._started_at = JobStore._now()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._closing = False
        self.runtime_owner = RuntimeOwner()
        self._app_state: State | None = None
        if db_path:
            self._queue = QueueStore(db_path, max_pending=max_pending)
        else:
            # 未指定队列库时使用临时队列: 进程内语义不变, 无跨进程可见性。
            ephemeral_dir = pathlib.Path(tempfile.mkdtemp(prefix="mineru_jobqueue_"))
            self._queue = QueueStore(ephemeral_dir / "queue.db", max_pending=max_pending)
        self._recover_interrupted()

    def _recover_interrupted(self) -> None:
        """启动时将重启前 running 的任务标记 failed (无法安全续跑); pending 的等待 resume_pending 重新入队。"""
        recovered = 0
        for task in self._queue.list(limit=10_000, task_type="parse_job"):
            if task.status != "running":
                continue
            rec = self._record_from_task(task)
            if rec.status in _TERMINAL_JOB_STATUSES:
                continue
            rec.status = "failed"
            rec.finished_at = rec.finished_at or self._now()
            self._jobs[rec.id] = rec
            self._persist(rec)
            self._queue.fail(task.id, error_code="server_restarted", error_msg="Server restarted while the job was running")
            recovered += 1
        if recovered:
            logger.info("Marked %d interrupted job(s) as failed from %s", recovered, self._queue.db_path)

    def resume_pending(self) -> None:
        """重启后重新入队 pending 任务 (payload 保留原始请求, 可重新执行)。"""
        requeued = 0
        for task in self._queue.list(limit=10_000, task_type="parse_job"):
            if task.status != "pending":
                continue
            rec = self._record_from_task(task)
            if rec.status in _TERMINAL_JOB_STATUSES:
                continue
            request = self._request_from_task(task)
            if request is None:
                rec.status = "failed"
                rec.finished_at = rec.finished_at or self._now()
                self._jobs[rec.id] = rec
                self._persist(rec)
                self._queue.fail(task.id, error_code="no_request", error_msg="Job payload has no request; cannot re-execute")
                continue
            self._jobs[rec.id] = rec
            self._requests[rec.id] = request
            self.start_task(rec, self.operation_for(rec, request))
            requeued += 1
        if requeued:
            logger.info("Requeued %d pending job(s) from %s", requeued, self._queue.db_path)

    def _job_payload(self, rec: _JobRecord) -> dict[str, Any]:
        """任务 payload 信封: 记录 + 原始请求, 使任务在重启后可重新执行。"""
        request = self._requests.get(rec.id)
        return {
            "v": 1,
            "record": rec.to_dict(),
            "request": request.model_dump(mode="json") if request is not None else None,
        }

    def _record_from_task(self, task: QueueTask) -> _JobRecord:
        data = task.result if task.result is not None else task.payload
        record = data.get("record") if isinstance(data, dict) else None
        if not isinstance(record, dict):
            return _JobRecord(id=task.id, status="failed")
        return _JobRecord.from_dict(record)

    def _request_from_task(self, task: QueueTask) -> CreateJobRequest | None:
        data = task.result if task.result is not None else task.payload
        request = data.get("request") if isinstance(data, dict) else None
        if not isinstance(request, dict):
            return None
        return CreateJobRequest.model_validate(request)

    def _persist(self, rec: _JobRecord) -> None:
        self._queue.update_payload(rec.id, self._job_payload(rec), status=_JOB_TO_TASK_STATUS.get(rec.status))

    def operation_for(self, rec: _JobRecord, request: CreateJobRequest) -> Callable[[], Awaitable[None]]:
        """构造任务执行闭包 (create 路由与重启重新入队共用)。"""

        async def run_job() -> None:
            state = self._app_state
            await _run_job(
                rec,
                request,
                state.file_store,
                image_analysis=state.image_analysis,
                url_timeout=state.url_timeout,
                allow_local_source=state.allow_local_source,
                max_inline_bytes=state.max_inline_bytes,
                allow_http_source=state.allow_http_source,
                max_url_bytes=state.max_url_bytes,
                flash_enabled=state.flash_enabled,
                vlm_config=state.vlm_config,
                job_store=self,
            )

        return run_job

    def start_task(self, rec: _JobRecord, operation: Callable[[], Awaitable[None]]) -> None:
        """保存真实后台任务及所属应用租约，排队取消也不会开始解析。"""
        if self._closing:
            _raise_api_error(503, error_type="engine_error", code="server_shutting_down", message="Server is shutting down")

        async def run_owned() -> None:
            """在整个任务期间传播应用租约，并直到清理完成才释放 job 名额。"""
            token = runtime_owner.set(self.runtime_owner)
            try:
                async with self._semaphore:
                    if rec.status != "canceled":
                        await operation()
            except asyncio.CancelledError:
                rec.status = "canceled"
                raise
            finally:
                runtime_owner.reset(token)

        def finished(task: asyncio.Task[None]) -> None:
            """回收句柄并读取异常，覆盖任务首次执行前就被取消的路径。"""
            self._tasks.pop(rec.id, None)
            rec.finished_at = self._now()
            if not task.cancelled():
                error = task.exception()
                if error is not None:
                    logger.error("Parse job task failed: %s", rec.id, exc_info=(type(error), error, error.__traceback__))
                    if rec.status != "canceled":
                        rec.status = "failed"
            self._persist(rec)

        task = asyncio.create_task(run_owned(), name=f"mineru-job-{rec.id}")
        self._tasks[rec.id] = task
        task.add_done_callback(finished)

    async def shutdown(self) -> None:
        """停止接单并等待所有任务清理，再释放应用持有的推理运行时。"""
        self._closing = True
        tasks = list(self._tasks.items())
        for job_id, task in tasks:
            if not task.done():
                rec = self._jobs.get(job_id)
                if rec is None:
                    queued = self._queue.get(job_id)
                    rec = self._record_from_task(queued) if queued is not None else None
                if rec is not None and rec.status != "canceled":
                    rec.status = "canceled"
                    rec.finished_at = self._now()
                    self._persist(rec)
                    self._queue.cancel(job_id)
                    task.cancel()
        try:
            await drain_future(asyncio.gather(*(task for _, task in tasks), return_exceptions=True))
        finally:
            from ..model.vlm.runtime import ModelSingleton

            await run_sync(ModelSingleton().release_owner, self.runtime_owner)

    @staticmethod
    def _new_job_id() -> str:
        return "job_" + secrets.token_hex(12)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def create(self, req: CreateJobRequest, file_store: FileStore) -> _JobRecord:
        if req.tier is None:
            raise ValueError("CreateJobRequest.tier must be resolved before job creation")
        job_id = self._new_job_id()
        now = self._now()
        rec = _JobRecord(
            id=job_id,
            status="queued",
            created_at=now,
            tier=req.tier,
            # create_job 路由已校验所有格式均在 _OUTPUT_FORMATS_LOCAL 内，此处收窄为 OutputFormat。
            output_formats=cast("list[OutputFormat]", list(req.output_formats)),
            translate=req.translate,
            links=JobLinks(
                self=f"/v1/parse/jobs/{job_id}",
                cancel=f"/v1/parse/jobs/{job_id}",
            ),
        )
        for entry in req.files:
            name = _source_name(entry.source, file_store)
            rec.files.append(
                JobFileResult(
                    file_id=entry.source.file_id if isinstance(entry.source, FileIdSource) else None,
                    name=name,
                    page_range=entry.page_range or "",
                    status="queued",
                )
            )
        rec.progress.total = len(rec.files)
        self._requests[job_id] = req
        try:
            self._queue.submit("parse_job", self._job_payload(rec), task_id=job_id)
        except QueueFullError as exc:
            del self._requests[job_id]
            _raise_api_error(429, error_type="rate_limit_error", code="queue_full", message=str(exc))
        self._jobs[job_id] = rec
        return rec

    def get(self, job_id: str) -> _JobRecord:
        rec = self._jobs.get(job_id)
        if rec is None:
            task = self._queue.get(job_id)
            if task is not None:
                rec = self._record_from_task(task)
                self._jobs[job_id] = rec
        if rec is None:
            _raise_api_error(
                404,
                error_type="invalid_request_error",
                code="job_not_found",
                message=f"Job {job_id} not found",
            )
        return rec

    def cancel(self, job_id: str) -> _JobRecord:
        rec = self.get(job_id)
        if rec.status in ("completed", "partial", "failed", "canceled"):
            _raise_api_error(
                409,
                error_type="invalid_request_error",
                code="job_already_terminal",
                message=f"Job is {rec.status}",
            )
        rec.status = "canceled"
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
        self._persist(rec)
        self._queue.cancel(job_id)
        return rec

    def list_jobs(
        self,
        *,
        status_filter: str | None,
        limit: int,
        after: str | None,
        created_after: str | None,
        order: str = "desc",
    ) -> JobListResponse:
        recs = [self._record_from_task(task) for task in self._queue.list(limit=10_000, task_type="parse_job")]
        if status_filter:
            allowed = set(status_filter.split(","))
            recs = [r for r in recs if r.status in allowed]
        if created_after:
            recs = [r for r in recs if r.created_at >= created_after]
        reverse = order == "desc"
        recs.sort(key=lambda r: r.created_at, reverse=reverse)
        start = 0
        if after:
            for i, r in enumerate(recs):
                if r.id == after:
                    start = i + 1
                    break
        page = recs[start : start + limit]
        return JobListResponse(
            data=[
                JobListItem(
                    job_id=r.id,
                    status=r.status,
                    created_at=r.created_at,
                    file_count=len(r.files),
                )
                for r in page
            ],
            first_id=page[0].id if page else None,
            last_id=page[-1].id if page else None,
            has_more=(start + limit) < len(recs),
        )

    def build_response(self, rec: _JobRecord, *, access_level: AccessLevel) -> JobAsyncResponse:
        queued_ahead = self._queue.queued_ahead(rec.id) if rec.status == "queued" else None
        model_status: Literal["loading", "ready"] | None = None
        if rec.status == "running":
            model_status = "ready" if models_warm() else "loading"
        return JobAsyncResponse(
            job_id=rec.id,
            status=rec.status,
            created_at=rec.created_at,
            started_at=rec.started_at,
            finished_at=rec.finished_at,
            tier=rec.tier,
            output_formats=rec.output_formats,
            access_level=access_level,
            progress=rec.progress,
            files=rec.files,
            links=rec.links or JobLinks(self="", cancel=""),
            queued_ahead=queued_ahead,
            model_status=model_status,
        )

    def usage(self, access_level: AccessLevel) -> UsageResponse:
        recs = [self._record_from_task(task) for task in self._queue.list(limit=10_000, task_type="parse_job")]
        files_processed = sum(1 for j in recs for fr in j.files if fr.status == "completed")
        processed_page_count = sum(
            sum(_count_pages_in_range(fr.page_range) for fr in j.files if fr.status == "completed") for j in recs
        )
        return UsageResponse(
            access_level=access_level,
            billing_period=UsageBillingPeriod(start=self._started_at),
            current=UsageCurrent(
                pages_processed=processed_page_count,
                files_processed=files_processed,
                jobs_created=len(recs),
            ),
            limits=UsageLimits(
                max_concurrent_jobs=self._concurrency,
            ),
        )

    def install(self, app_state: State) -> None:
        app_state.job_store = self
        self._app_state = app_state

    @property
    def concurrency(self) -> int:
        return self._concurrency

    @property
    def db_path(self) -> str:
        """队列 SQLite 的路径；监控页据此确认读的是同一个库。"""
        return str(self._queue.db_path)

    def monitor_counts(self) -> dict[str, int]:
        """监控页使用的 pending/running 计数（仅 parse_job 类型）。"""
        pending = self._queue.pending_count("parse_job")
        running = len(self._queue.list(status="running", task_type="parse_job", limit=10_000))
        return {"pending": pending, "running": running}

    def is_idle(self) -> bool:
        """没有执行中或排队中的任务时为真；空闲收割器以此作为卸载前提。"""
        if self._closing:
            return False
        if any(not task.done() for task in self._tasks.values()):
            return False
        if self._queue.pending_count("parse_job"):
            return False
        return not self._queue.list(status="running", task_type="parse_job", limit=1)


# ── source helpers ───────────────────────────────────────────────────


def _source_name(source: FileSource, file_store: FileStore | None = None) -> str:
    if isinstance(source, FileIdSource) and file_store is not None:
        try:
            return file_store.get_file(source.file_id).filename
        except Exception:
            pass
        return source.file_id
    if isinstance(source, UrlSource):
        return source.url.rsplit("/", 1)[-1].split("?")[0] or "unknown"
    if isinstance(source, InlineSource):
        return source.name
    if isinstance(source, LocalSource):
        return pathlib.Path(source.path).name
    return "unknown"


def _job_can_default_to_flash(req: CreateJobRequest, file_store: FileStore) -> bool:
    """判断整批输入是否已知为 Flash-only，或需下载后识别类型的无扩展名 URL。"""
    return all(
        is_flash_only_parse_extension(_source_name(entry.source, file_store))
        or (isinstance(entry.source, UrlSource) and not pathlib.Path(_source_name(entry.source)).suffix)
        for entry in req.files
    )


def _job_has_any_flash_only_inputs(req: CreateJobRequest, file_store: FileStore) -> bool:
    return any(is_flash_only_parse_extension(_source_name(entry.source, file_store)) for entry in req.files)


def _page_range_from_result_pages(pages: list[PageInfo]) -> str:
    page_numbers: list[int] = []
    for i, page in enumerate(pages):
        page_idx = page.page_idx if page.page_idx is not None else i
        if isinstance(page_idx, int):
            page_numbers.append(page_idx + 1)
    return _compact_page_numbers(page_numbers)


@dataclass(frozen=True, slots=True)
class _ExtractedSource:
    """保存 API 输入字节、响应类型及 HTML 来源上下文。"""

    data: bytes
    source_uri: str | None = None
    local_resource_root: pathlib.Path | None = None
    transport_encoding: str | None = None
    media_type: str | None = None


async def _extract_bytes(
    source: FileSource,
    file_store: FileStore,
    *,
    url_timeout: int = 60,
    allow_local_source: bool = False,
    max_inline_bytes: int = _MAX_INLINE_BYTES_DEFAULT,
    allow_http_source: bool = False,
    max_url_bytes: int = _MAX_FILE_SIZE_BYTES_DEFAULT,
) -> _ExtractedSource:
    """按既有来源策略读取字节，并保留不会由临时文件替代的来源上下文。"""
    _validate_source_policy(
        source,
        allow_local_source=allow_local_source,
        max_inline_bytes=max_inline_bytes,
        allow_http_source=allow_http_source,
    )
    if isinstance(source, FileIdSource):
        rec = file_store.get_file(source.file_id)
        if rec.sha256sum is None:
            raise ValueError("File has no content")
        return _ExtractedSource(file_store.read_blob(rec.sha256sum))
    if isinstance(source, UrlSource):
        async with httpx.AsyncClient(timeout=url_timeout) as cli:
            # 流式读取并在超过 max_url_bytes 时中止，避免无上限响应被整包缓冲进内存。
            async with cli.stream("GET", source.url) as r:
                r.raise_for_status()
                chunks: list[bytes] = []
                received = 0
                async for chunk in r.aiter_bytes():
                    received += len(chunk)
                    if received > max_url_bytes:
                        raise ValueError(f"url source exceeds max_url_bytes ({max_url_bytes})")
                    chunks.append(chunk)
                return _ExtractedSource(
                    b"".join(chunks),
                    source_uri=str(r.url),
                    transport_encoding=r.charset_encoding,
                    media_type=(r.headers.get("content-type") or "").partition(";")[0].strip().casefold() or None,
                )
    if isinstance(source, InlineSource):
        return _ExtractedSource(_decode_inline_data(source.data))
    if isinstance(source, LocalSource):
        path = pathlib.Path(source.path).expanduser().resolve(strict=False)
        return _ExtractedSource(path.read_bytes(), source_uri=path.as_uri(), local_resource_root=path.parent)
    raise ValueError(f"Unknown source type: {type(source)}")


def _suffix_type(filename: str) -> str:
    ext = pathlib.Path(filename).suffix.lower().lstrip(".")
    if ext not in PARSEABLE_EXTENSIONS:
        return ""
    file_type = file_type_for_extension(ext)
    return "" if file_type == "unknown" else file_type


async def _run_job(
    rec: _JobRecord,
    req: CreateJobRequest,
    file_store: FileStore,
    *,
    image_analysis: bool,
    url_timeout: int = 60,
    allow_local_source: bool = False,
    max_inline_bytes: int = _MAX_INLINE_BYTES_DEFAULT,
    allow_http_source: bool = False,
    max_url_bytes: int = _MAX_FILE_SIZE_BYTES_DEFAULT,
    flash_enabled: bool = True,
    vlm_config: VlmConfig | None = None,
    job_store: JobStore | None = None,
) -> None:
    """执行解析任务，使用所属服务的 VLM 配置并记录每个文件的成功或失败。"""
    if rec.status == "canceled":
        return
    rec.status = "running"
    rec.started_at = JobStore._now()
    if job_store is not None:
        job_store._persist(rec)

    with tempfile.TemporaryDirectory(prefix="mineru_job_") as tmpdir:
        for i, entry in enumerate(req.files):
            if rec.status == "canceled":
                break
            fr = rec.files[i]
            try:
                file_started = time.monotonic()
                extracted = await _extract_bytes(
                    entry.source,
                    file_store,
                    url_timeout=url_timeout,
                    allow_local_source=allow_local_source,
                    max_inline_bytes=max_inline_bytes,
                    allow_http_source=allow_http_source,
                    max_url_bytes=max_url_bytes,
                )
                data = extracted.data
                suffix = pathlib.Path(fr.name).suffix
                stype = _suffix_type(fr.name)
                if not stype and not suffix and isinstance(entry.source, UrlSource) and extracted.media_type == "text/html":
                    stype = "html"
                    suffix = ".html"
                if not stype:
                    raise ValueError(f"Unsupported file type: {fr.name}")
                if not flash_enabled and is_flash_only_parse_extension(stype):
                    raise ValueError("Flash parsing is disabled in this server, but this input requires the Flash backend")

                # write to temp file for parsers that require a path
                suffix = suffix or ".pdf"
                tmp_path = pathlib.Path(tmpdir) / f"input_{i}{suffix}"
                tmp_path.write_bytes(data)

                page_range = entry.page_range or ""
                effective_tier = batch_effective_parse_tier(rec.tier, suffix)

                source_context = None
                if stype == "html":
                    from docvortex.document.contracts import HtmlSourceContext

                    source_context = HtmlSourceContext(
                        source_uri=extracted.source_uri,
                        local_resource_root=extracted.local_resource_root,
                        transport_encoding=extracted.transport_encoding,
                    )

                # fork 扩展：PDF 页级进度写入文件记录；回调异常由管线侧兜底。
                def _on_page_progress(current_page: int, total_pages: int, stage: str) -> None:
                    fr.progress = FileProgress(current_page=current_page, total_pages=total_pages, stage=stage)
                    if job_store is not None:
                        job_store._persist(rec)

                result = await parse_async(
                    str(tmp_path),
                    tier=effective_tier,
                    ocr_mode=req.ocr_mode,
                    image_analysis=image_analysis,
                    page_range=page_range,
                    source_context=source_context,
                    vlm_config=vlm_config,
                    progress_callback=_on_page_progress,
                )

                if rec.status == "canceled":
                    break

                # fork 扩展：请求翻译时，先将 OCR 结果写入 output_files 供前端即时展示，
                # 再进入翻译阶段。翻译完成后 output_files 会被译文覆盖。
                content_result = result
                if rec.translate is not None:
                    # 先写入 OCR markdown，让前端在翻译期间即可展示解析结果。
                    if "markdown" in set(rec.output_formats):
                        try:
                            ocr_md = await run_sync(result.markdown)
                            ocr_bytes = _text_utf8_bytes(ocr_md or "")
                            ocr_sha = hashlib.sha256(ocr_bytes).hexdigest()
                            file_store.store_blob(ocr_bytes, sha256hex=ocr_sha)
                            ocr_fid = file_store.create_file_for_output(f"{fr.name}.md", ocr_bytes, sha256hex=ocr_sha)
                            if fr.output_files is None:
                                fr.output_files = OutputFiles()
                            fr.output_files.markdown = OutputFileRef(file_id=ocr_fid, bytes=len(ocr_bytes))
                        except Exception:
                            logger.warning(
                                "Failed to store intermediate OCR markdown for job_id=%s file=%r",
                                rec.id,
                                fr.name,
                                exc_info=True,
                            )
                    # 标记进入翻译阶段，前端据此展示翻译进度。
                    if fr.progress is not None:
                        fr.progress.stage = "translating"
                    else:
                        fr.progress = FileProgress(current_page=0, total_pages=0, stage="translating")
                    if job_store is not None:
                        job_store._persist(rec)
                    try:
                        content_result = await _translate_parse_result(result, rec.translate)
                    except ValueError as exc:
                        raise MineruError("invalid_request", str(exc), "translate") from None

                output_files = await collect_outputs(
                    result=result,
                    content_result=content_result,
                    translate_requested=rec.translate is not None,
                    output_formats=rec.output_formats,
                    name=fr.name,
                    job_id=rec.id,
                    source_bytes=data,
                    suffix=suffix,
                    page_range=page_range,
                    deps=OutputDeps(
                        store=file_store,
                        render_layout_pdf=_render_layout_pdf_bytes,
                        render_translated_layout_pdf=_render_translated_layout_pdf_bytes,
                        compute_layout_quality=_compute_layout_quality,
                        build_zip=_build_self_contained_zip_output,
                    ),
                )

                fr.status = "completed"
                fr.page_range = _page_range_from_result_pages(result.pages)
                fr.output_files = output_files
                fr.progress = None

                fr.parse = FileParseInfo(
                    model_used=None,
                    duration_ms=int((time.monotonic() - file_started) * 1000),
                    parser_version=__version__,
                )
                rec.progress.completed += 1
                if job_store is not None:
                    job_store._persist(rec)

            except Exception as exc:
                if rec.status == "canceled":
                    break
                logger.exception(
                    "Parse-server job file failed: job_id=%s file=%r tier=%s page_range=%r",
                    rec.id,
                    fr.name,
                    rec.tier,
                    fr.page_range,
                )
                fr.status = "failed"
                fr.progress = None
                if isinstance(exc, MineruError):
                    fr.error = ErrorDetail(type=exc.type, code=exc.code, message=str(exc), param=exc.param)
                else:
                    fr.error = ErrorDetail(type="engine_error", code="parse_failed", message=str(exc))
                rec.progress.failed += 1
                if job_store is not None:
                    job_store._persist(rec)

    if rec.status != "canceled":
        if rec.progress.failed == rec.progress.total:
            rec.status = "failed"
        elif rec.progress.failed > 0:
            rec.status = "partial"
        else:
            rec.status = "completed"
    rec.finished_at = JobStore._now()
    if job_store is not None:
        job_store._persist(rec)


# ═══════════════════════════════════════════════════════════════════════
#  ROUTER
# ═══════════════════════════════════════════════════════════════════════

_router = APIRouter(prefix="/v1")

# Reusable error response maps
_ErrorResponseMap = dict[int | str, dict[str, type[BaseModel]]]
_ERR_400: _ErrorResponseMap = {400: {"model": ErrorResponse}}
_ERR_401: _ErrorResponseMap = {401: {"model": ErrorResponse}}
_ERR_403: _ErrorResponseMap = {403: {"model": ErrorResponse}}
_ERR_404: _ErrorResponseMap = {404: {"model": ErrorResponse}}
_ERR_409: _ErrorResponseMap = {409: {"model": ErrorResponse}}
_ERR_413: _ErrorResponseMap = {413: {"model": ErrorResponse}}
_ERR_429: _ErrorResponseMap = {429: {"model": ErrorResponse}}
_ERR_503: _ErrorResponseMap = {503: {"model": ErrorResponse}}


# ── Health ───────────────────────────────────────────────────────────


def _require_model_preload_ready(request: Request) -> None:
    preload_error: _ModelPreloadError | None = request.app.state.model_preload_error
    if preload_error is None:
        return
    _raise_api_error(
        503,
        error_type="engine_error",
        code=preload_error.code,
        message=preload_error.message,
    )


@_router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    responses={503: {"model": ErrorResponse}},
    tags=["Health"],
)
async def get_health(request: Request) -> HealthResponse:
    """Health check endpoint."""
    _require_model_preload_ready(request)
    return HealthResponse(
        version=__version__,
        features=HealthFeatures(sources=_parse_sources_for_server(allow_local_source=request.app.state.allow_local_source)),
    )


# ── Models ───────────────────────────────────────────────────────────


@_router.get(
    "/models",
    response_model=ModelListResponse,
    status_code=status.HTTP_200_OK,
    responses=_ERR_503,
    tags=["Models"],
)
async def list_models(request: Request) -> ModelListResponse:
    """List all available parsing models."""
    _require_model_preload_ready(request)
    model_ids: list[str] = request.app.state.model_ids
    now = int(time.time())
    return ModelListResponse(
        data=[ModelInfo(id=mid, created=now) for mid in model_ids],
    )


@_router.get(
    "/models/{model}",
    response_model=ModelInfo,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_404, **_ERR_403, **_ERR_503},
    tags=["Models"],
)
async def get_model(
    request: Request,
    model: str = Path(description="Model ID"),
) -> ModelInfo:
    """Retrieve a single model by ID."""
    _require_model_preload_ready(request)
    model_ids: list[str] = request.app.state.model_ids
    if model not in model_ids:
        _raise_api_error(
            404,
            error_type="invalid_request_error",
            code="model_not_found",
            message=f"Model '{model}' not found",
        )
    now = int(time.time())
    return ModelInfo(id=model, created=now)


# ── Tiers ────────────────────────────────────────────────────────────


@_router.get(
    "/tiers",
    response_model=TierListResponse,
    status_code=status.HTTP_200_OK,
    responses=_ERR_503,
    tags=["Tiers"],
)
async def list_tiers(request: Request) -> TierListResponse:
    """List all available parser tiers."""
    _require_model_preload_ready(request)
    tiers: list[TierInfoData] = request.app.state.tiers
    return TierListResponse(
        data=[TierInfo(**p) for p in tiers],
    )


# ── Uploads ──────────────────────────────────────────────────────────


@_router.post(
    "/uploads",
    response_model=None,
    status_code=status.HTTP_200_OK,
    responses={200: {"model": UploadResponse}, **_ERR_400, **_ERR_413},
    tags=["Uploads"],
)
async def create_upload(
    body: CreateUploadRequest,
    request: Request,
    store: FileStore = Depends(_get_store),
) -> Response:
    """Create an Upload."""
    base = str(request.base_url).rstrip("/")
    resp = store.create_upload(body, base_url=base)
    if resp.status == "completed":
        return JSONResponse(content=resp.model_dump(by_alias=True), status_code=200)
    return JSONResponse(content=resp.model_dump(by_alias=True), status_code=200)


@_router.get(
    "/uploads/{upload_id}",
    response_model=UploadResponse,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_404},
    tags=["Uploads"],
)
async def get_upload(
    upload_id: str = Path(description="Upload ID (upload_...)"),
    store: FileStore = Depends(_get_store),
) -> UploadResponse:
    """Retrieve an Upload by ID."""
    return store._make_upload_response(store.get_upload(upload_id))


@_router.put(
    "/uploads/{upload_id}/content",
    response_model=None,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_404, **_ERR_409, **_ERR_413},
    tags=["Uploads"],
)
async def upload_content(
    upload_id: str = Path(description="Upload ID"),
    data: bytes = Body(media_type="application/octet-stream"),
    store: FileStore = Depends(_get_store),
) -> Response:
    """Upload raw bytes for an upload (OpenAI-compatible)."""
    store.store_upload_data(upload_id, data)
    return Response(status_code=200)


@_router.post(
    "/uploads/{upload_id}/complete",
    response_model=UploadResponse,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_400, **_ERR_404, **_ERR_409, **_ERR_413},
    tags=["Uploads"],
)
async def complete_upload(
    upload_id: str = Path(description="Upload ID"),
    body: CompleteUploadRequest | None = None,
    store: FileStore = Depends(_get_store),
) -> UploadResponse:
    """Complete an upload, creating the File object."""
    return store.complete_upload(upload_id, body.sha256sum if body else None)


@_router.post(
    "/uploads/{upload_id}/cancel",
    response_model=UploadResponse,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_404, **_ERR_409},
    tags=["Uploads"],
)
async def cancel_upload(
    upload_id: str = Path(description="Upload ID"),
    store: FileStore = Depends(_get_store),
) -> UploadResponse:
    """Cancel an in-progress upload."""
    return store.cancel_upload(upload_id)


# ── Files ────────────────────────────────────────────────────────────


@_router.get(
    "/files",
    response_model=FileListResponse,
    status_code=status.HTTP_200_OK,
    tags=["Files"],
)
async def list_files(
    after: str | None = Query(default=None, description="Cursor: last_id from previous page"),
    limit: int = Query(default=100, ge=1, le=1000),
    order: Literal["asc", "desc"] = Query(default="desc"),
    purpose: FilePurpose | None = Query(default=None),
    store: FileStore = Depends(_get_store),
) -> FileListResponse:
    """List files for the current tenant."""
    return store.list_files(after=after, limit=limit, order=order, purpose=purpose)


@_router.get(
    "/files/{file_id}",
    response_model=FileObjectModel,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_404},
    tags=["Files"],
)
async def get_file(
    file_id: str = Path(description="File ID (file-...)"),
    store: FileStore = Depends(_get_store),
) -> FileObjectModel:
    """Retrieve file metadata."""
    return store._make_file_object(store.get_file(file_id))


@_router.get(
    "/files/{file_id}/content",
    response_model=None,
    status_code=status.HTTP_200_OK,
    responses={
        200: {"description": "File content"},
        302: {"description": "Redirect to CDN (cloud mode)"},
        **_ERR_404,
        **_ERR_403,
    },
    tags=["Files"],
)
async def get_file_content(
    file_id: str = Path(description="File ID"),
    store: FileStore = Depends(_get_store),
) -> Response:
    """Download parse-output content."""
    rec = store.get_file(file_id)
    data = store.read_file_data(file_id)
    disposition = f"attachment; filename*=UTF-8''{quote(rec.filename)}"
    return Response(content=data, media_type="application/octet-stream", headers={"Content-Disposition": disposition})


@_router.delete(
    "/files/{file_id}",
    response_model=FileDeletionResponse,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_404},
    tags=["Files"],
)
async def delete_file(
    file_id: str = Path(description="File ID"),
    store: FileStore = Depends(_get_store),
) -> FileDeletionResponse:
    """Delete a file from the current tenant view."""
    store.delete_file(file_id)
    return FileDeletionResponse(id=file_id, deleted=True)


# ── Parse Jobs ───────────────────────────────────────────────────────


@_router.post(
    "/parse/jobs",
    response_model=None,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        202: {"model": JobAsyncResponse},
        **_ERR_400,
        **_ERR_403,
        **_ERR_429,
        **_ERR_503,
    },
    tags=["Jobs"],
)
async def create_job(
    body: CreateJobRequest,
    request: Request,
    file_store: FileStore = Depends(_get_store),
    job_store: JobStore = Depends(_get_job_store),
    access_level: AccessLevel = Depends(_resolve_access_level),
) -> Response:
    """Create a parse job."""
    for index, entry in enumerate(body.files):
        try:
            entry.page_range = normalize_page_range_input(entry.page_range) or None
        except MineruError as exc:
            _raise_api_error(400, error_type=exc.type, code=exc.code, message=str(exc), param=f"files.{index}.page_range")
    _require_model_preload_ready(request)
    if body.callback is not None:
        _raise_api_error(
            400,
            error_type="invalid_request_error",
            code="invalid_request",
            message=(
                "Webhook callback is not supported by this Local Parse Server. Use polling via GET /v1/parse/jobs/{job_id}."
            ),
        )

    # fork 扩展：请求翻译时提前校验服务端 translate 凭据，缺失时在建任务前返回 400。
    if body.translate is not None:
        try:
            require_translate_credentials(body.translate)
        except ValueError as exc:
            _raise_api_error(
                400, error_type="invalid_request_error", code="invalid_request", message=str(exc), param="translate"
            )

    # validate output formats — advanced formats require API key
    for fmt in body.output_formats:
        if fmt in ("html", "latex", "docx") and access_level == "anonymous":
            _raise_api_error(
                403,
                error_type="permission_error",
                code="feature_requires_api_key",
                message=f"Output format '{fmt}' requires an API key",
            )
        if fmt not in _OUTPUT_FORMATS_LOCAL:
            _raise_api_error(
                400,
                error_type="invalid_request_error",
                code="unsupported_output_format",
                message=f"Unknown output format: {fmt}",
            )

    # 按请求 tier 选择启动时预先解析好的 runtime；全轻量输入可按 ADR-0024 直接归一到 flash 执行。
    default_tier: Tier | None = request.app.state.default_tier
    can_default_to_flash = _job_can_default_to_flash(body, file_store)
    if not request.app.state.flash_enabled and _job_has_any_flash_only_inputs(body, file_store):
        _raise_api_error(
            400,
            error_type="invalid_request_error",
            code="invalid_request",
            message="Flash parsing is disabled in this server, but one or more inputs require the Flash backend",
            param="files",
        )
    if body.tier is None and default_tier is None:
        if can_default_to_flash:
            body.tier = "flash"
        else:
            _raise_api_error(
                503,
                error_type="engine_error",
                code="quality_tier_unavailable",
                message=(
                    "No basic, standard, or advanced tier available in this server. "
                    "Pass tier='flash' explicitly for flash parsing."
                ),
            )
    else:
        body.tier = body.tier or default_tier
    if body.tier is None:
        _raise_api_error(
            500,
            error_type="api_error",
            code="internal_error",
            message="Failed to resolve tier for parse job",
        )
    runtime_options: dict[Tier, ParserRuntimeOptions] = request.app.state.tier_runtime_options
    runtime = runtime_options.get(body.tier)
    if runtime is None and can_default_to_flash:
        runtime = runtime_options.get("flash") or runtime_options_for_tier("flash")
    if runtime is None:
        _raise_api_error(
            400,
            error_type="invalid_request_error",
            code="invalid_request",
            message=f"Tier '{body.tier}' not available in this server",
        )

    _validate_job_source_policy(
        body,
        allow_local_source=request.app.state.allow_local_source,
        max_inline_bytes=request.app.state.max_inline_bytes,
        allow_http_source=request.app.state.allow_http_source,
    )

    if job_store._closing:
        _raise_api_error(503, error_type="engine_error", code="server_shutting_down", message="Server is shutting down")
    rec = job_store.create(body, file_store)
    job_store.start_task(rec, job_store.operation_for(rec, body))
    return JSONResponse(
        content=job_store.build_response(rec, access_level=access_level).model_dump(by_alias=True), status_code=202
    )


@_router.get(
    "/parse/jobs/{job_id}",
    response_model=JobAsyncResponse,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_404},
    tags=["Jobs"],
)
async def get_job(
    job_id: str = Path(description="Job ID (job_...)"),
    job_store: JobStore = Depends(_get_job_store),
    access_level: AccessLevel = Depends(_resolve_access_level),
) -> JobAsyncResponse:
    """Retrieve a job's current status and results."""
    return job_store.build_response(job_store.get(job_id), access_level=access_level)


@_router.get(
    "/parse/jobs",
    response_model=JobListResponse,
    status_code=status.HTTP_200_OK,
    tags=["Jobs"],
)
async def list_jobs(
    status_filter: str | None = Query(default=None, alias="status", description="Filter by status (comma-separated)"),
    limit: int = Query(default=20, ge=1, le=100, description="Items per page"),
    after: str | None = Query(default=None, description="Pagination cursor (last_id from previous page)"),
    order: Literal["asc", "desc"] = Query(default="desc", description="Sort by created_at"),
    created_after: str | None = Query(default=None, description="ISO-8601 lower bound for created_at"),
    job_store: JobStore = Depends(_get_job_store),
) -> JobListResponse:
    """List jobs for the current tenant."""
    return job_store.list_jobs(
        status_filter=status_filter,
        limit=limit,
        after=after,
        order=order,
        created_after=created_after,
    )


@_router.delete(
    "/parse/jobs/{job_id}",
    response_model=JobCancelResponse,
    status_code=status.HTTP_200_OK,
    responses={**_ERR_404, **_ERR_409},
    tags=["Jobs"],
)
async def cancel_job(
    job_id: str = Path(description="Job ID"),
    job_store: JobStore = Depends(_get_job_store),
) -> JobCancelResponse:
    """Cancel a queued or running job."""
    rec = job_store.cancel(job_id)
    return JobCancelResponse(job_id=rec.id, status="canceled", canceled_at=JobStore._now())


# ── Usage ─────────────────────────────────────────────────────────────


@_router.get(
    "/usage",
    response_model=UsageResponse,
    status_code=status.HTTP_200_OK,
    tags=["Usage"],
)
async def get_usage(
    request: Request,
    job_store: JobStore = Depends(_get_job_store),
    access_level: AccessLevel = Depends(_resolve_access_level),
) -> UsageResponse:
    """Query current usage and limits."""
    return job_store.usage(access_level)


# ═══════════════════════════════════════════════════════════════════════
#  APP FACTORY
# ═══════════════════════════════════════════════════════════════════════


def _build_v1_router() -> APIRouter:
    """Build and return the /v1 router."""
    return _router


def _normalize_server_tier(tier: str | None) -> ServerTier:
    """规范化 API server 的单个启动能力档位。

    上游 CLI 允许 `auto`（按硬件推荐档位）。本 fork 的 API server 不做硬件推断，`auto` 归一
    为产品默认上限，其余取值与 `SERVER_TIERS` 一致。
    """
    if tier is not None and not isinstance(tier, str):
        raise ValueError("Server tier must be a single value: auto, flash, basic, standard, or advanced")
    normalized = (tier or _DEFAULT_API_SERVER_TIER).strip().lower()
    if normalized == "auto":
        return _DEFAULT_API_SERVER_TIER
    if normalized in SERVER_TIERS:
        return normalized  # type: ignore[return-value]
    supported = ", ".join(("auto", *SERVER_TIERS))
    raise ValueError(f"Unsupported server tier '{tier}'. Supported server tiers: {supported}")


def _request_tiers_for_server_tier(tier: ServerTier, *, no_flash: bool, no_advanced: bool = False) -> list[Tier]:
    """将单个启动档位展开为该进程可接受的请求 tier。"""
    if tier == "flash" and no_flash:
        raise ValueError("--tier flash cannot be combined with --no-flash")
    return [
        request_tier
        for request_tier in TIERS_BY_SERVER_TIER[tier]
        if (not no_flash or request_tier != "flash") and (not no_advanced or request_tier != "advanced")
    ]


def _runtime_options_for_server_tiers(tiers: list[Tier]) -> dict[Tier, ParserRuntimeOptions]:
    """为展开后的请求 tier 生成独立 runtime，API server 只允许 tier 决定 backend/effort。"""
    return {tier: runtime_options_for_tier(tier) for tier in tiers}


def _model_ids_and_tiers_for_server_tier(tier: Tier) -> tuple[list[str], list[TierInfoData]]:
    if tier == "flash":
        return ["MinerU-Flash"], [
            {
                "id": "flash",
                "description": "Fast local text extraction.",
                "current_model": "flash",
            },
        ]
    if tier == "basic":
        return ["Hybrid-Basic", "MinerU-HTML"], [
            {
                "id": "basic",
                "description": "Basic parsing with local lightweight models.",
                "current_model": "hybrid-basic",
            },
        ]
    if tier == "advanced":
        return ["MinerU2.5-Pro-2605-1.2B", "MinerU-HTML"], [
            {
                "id": "advanced",
                "description": "Advanced parsing for difficult documents.",
                "current_model": "MinerU2.5-Pro-2605-1.2B",
            },
        ]

    return ["MinerU2.5-Pro-2605-1.2B", "MinerU-HTML"], [
        {
            "id": "standard",
            "description": "Standard parsing for most documents.",
            "current_model": "MinerU2.5-Pro-2605-1.2B",
        },
    ]


def _model_ids_and_tiers_for_server_tiers(tiers: list[Tier]) -> tuple[list[str], list[TierInfoData]]:
    """聚合展开后的请求 tier metadata，并对重复 model id 保序去重。"""
    model_ids: list[str] = []
    tier_infos: list[TierInfoData] = []
    for tier in tiers:
        tier_model_ids, single_tier_infos = _model_ids_and_tiers_for_server_tier(tier)
        for model_id in tier_model_ids:
            if model_id not in model_ids:
                model_ids.append(model_id)
        tier_infos.extend(single_tier_infos)
    return model_ids, tier_infos


def _preflight_tier_dependencies(tier: ServerTier, vlm_config: VlmConfig | None = None) -> None:
    """远程 VLM 仅预检本地 Hybrid 依赖，避免要求安装本地 VLM serving 引擎。"""
    if tier == "flash":
        return
    settings = vlm_config if vlm_config is not None else get_config().model.vlm
    if tier == "standard":
        settings.validate_environment()
    try:
        ensure_tier_runtime_dependencies(tier, vlm_config=settings)
    except TierDependencyError as exc:
        raise ParseServerStartupError(str(exc)) from exc


@dataclass(frozen=True)
class _ModelPreloadResult:
    tier: DeploymentTier
    engine: str


@dataclass(frozen=True)
class _ModelPreloadError:
    code: str
    message: str


_MODEL_PRELOAD_DEVICE_ERROR_PATTERNS = (
    "cuda is not available",
    "device is not available",
    "failed to infer device type",
    "no available accelerator",
    "no available gpu",
    "unsupported device",
    "only supported on macos",
)


def _classify_model_preload_error(exc: Exception) -> tuple[str, str]:
    message = str(exc).strip() or type(exc).__name__
    if isinstance(exc, (ModuleNotFoundError, ImportError)):
        return "model_preload_dependency_missing", message
    if isinstance(exc, FileNotFoundError):
        return "model_preload_files_missing", message

    normalized_message = message.lower()
    if any(pattern in normalized_message for pattern in _MODEL_PRELOAD_DEVICE_ERROR_PATTERNS):
        return "model_preload_device_unavailable", message
    return "model_preload_failed", message


def _preload_local_models(language: str) -> None:
    # TODO: fix import
    from ..model.runtime.contracts import AtomicModelName
    from ..model.runtime.hybrid import HybridLocalModelContextSingleton

    context = HybridLocalModelContextSingleton().get_model()
    manager = context.atom_model_manager
    manager.get_atom_model(atom_model_name=AtomicModelName.TableOrientationCls)
    manager.get_atom_model(atom_model_name=AtomicModelName.TableCls)
    manager.get_atom_model(atom_model_name=AtomicModelName.WirelessTable, lang=language)
    manager.get_atom_model(atom_model_name=AtomicModelName.WiredTable, lang=language)
    manager.get_atom_model(atom_model_name=AtomicModelName.OCR, lang="seal")


def _preload_server_models(tier: DeploymentTier, *, language: str, vlm_config: VlmConfig | None = None) -> _ModelPreloadResult:
    """使用与实际解析相同的 VLM 客户端，并预加载本地 Hybrid 模型。"""
    if tier == "basic":
        _preload_local_models(language)
        return _ModelPreloadResult(tier=tier, engine="hybrid-local")

    from ..model.vlm.client import get_vlm_predictor

    _predictor, engine = get_vlm_predictor(vlm_config)
    _preload_local_models(language)
    return _ModelPreloadResult(tier=tier, engine=engine)


_SHUTDOWN_FORCE_EXIT_SEC = 30.0


def _start_force_exit_timer(
    seconds: float = _SHUTDOWN_FORCE_EXIT_SEC,
    *,
    exit_fn: Callable[[int], None] = os._exit,
) -> threading.Timer:
    """优雅关闭的兜底强杀：托管子进程不应比父进程存活更久。

    uvicorn 的 ``should_exit`` 是优雅语义，会等待 in-flight 请求完成；父进程
    （doclib）死亡时正在执行的 parse 请求会让托管子进程以孤儿形态存活整个请求
    时长并继续占用端口。控制通道触发的关闭因此附带强杀上限。
    """
    timer = threading.Timer(seconds, exit_fn, args=(1,))
    timer.daemon = True
    timer.start()
    return timer


_MODEL_IDLE_POLL_S = 1.0


async def _model_idle_reaper(job_store: JobStore, idle_ttl_s: float) -> None:
    """队列持续空闲 idle_ttl_s 秒后卸载缓存模型并归还显存。

    下一个请求经模型层的惰性构造路径按需重新加载；有任务在飞或排队时
    空闲计时清零，卸载失败只记录并等待下一个空闲窗口。
    """
    idle_for = 0.0
    while True:
        await asyncio.sleep(_MODEL_IDLE_POLL_S)
        if not job_store.is_idle():
            idle_for = 0.0
            continue
        idle_for += _MODEL_IDLE_POLL_S
        if idle_for < idle_ttl_s:
            continue
        try:
            unloaded = await run_sync(unload_idle_models)
        except Exception:
            logger.exception("Model idle unload failed; retrying after next idle window")
            idle_for = 0.0
            continue
        if unloaded["vlm"] or unloaded["local"]:
            logger.info("Idle model unload complete: vlm=%s local=%s", unloaded["vlm"], unloaded["local"])
        idle_for = 0.0


# ── 内置监控页的共享快照参数 ───────────────────────────────────────────
# 页面每 2 秒轮询 /monitor/state；按 TTL 复用快照，避免反复起 nvidia-smi 子进程。
MONITOR_SNAPSHOT_TTL_S = 1.0
# 服务端探测其他服务时用短超时，不能拖住一次轮询。
MONITOR_PROBE_TIMEOUT_S = 0.4
MONITOR_GPU_TIMEOUT_S = 1.5


def create_app(
    *,
    upload_dir: str = "",
    tier: ServerTier | None = None,
    no_flash: bool = False,
    no_advanced: bool = False,
    concurrency: int = 1,
    url_timeout: int = 60,
    allow_local_source: bool = False,
    max_inline_bytes: int = _MAX_INLINE_BYTES_DEFAULT,
    max_url_bytes: int = _MAX_FILE_SIZE_BYTES_DEFAULT,
    allow_http_source: bool = False,
    api_key: str | None = None,
    language: str = "ch",
    image_analysis: bool = True,
    preload_models: bool = False,
    model_idle_ttl_s: float | None = None,
    vlm_config: VlmConfig | None = None,
    job_db_path: str = "",
) -> FastAPI:
    """Create a FastAPI application implementing the MinerU v1 REST API.

    Parameters
    ----------
    upload_dir:
        Directory for uploaded files and parse artifacts.
    tier:
        Server capability ceiling. ``"flash"`` exposes Flash, ``"basic"``
        exposes Flash and Basic, and ``"standard"`` exposes all request tiers.
    no_flash:
        Disable Flash advertisement and execution. Invalid with ``tier="flash"``.
    no_advanced:
        Disable Advanced advertisement and execution.
    concurrency:
        Maximum concurrent parse jobs (default 1).
    url_timeout:
        Timeout in seconds for downloading url sources (default 60).
    allow_local_source:
        Whether ``local`` sources may read paths visible to the server process.
    max_inline_bytes:
        Maximum decoded bytes accepted for ``inline`` sources.
    max_url_bytes:
        Maximum bytes downloaded for ``url`` sources; larger responses are
        aborted mid-download instead of being buffered into memory.
    allow_http_source:
        Whether ``url`` sources may use plain HTTP. HTTPS is always allowed.
    api_key:
        Optional API key.  When set, clients must pass ``Authorization: Bearer <key>``
        to access list endpoints and advanced output formats.
    language:
        Hybrid medium OCR language hint; accepted by other efforts for compatibility.
    image_analysis:
        Whether image analysis is enabled for Hybrid backends.
    preload_models:
        Initialize the VLM client and local Hybrid models at startup. Ignored for Flash.
    model_idle_ttl_s:
        Seconds to keep models loaded after the queue goes idle; 0 disables
        unloading (models stay resident, the default).  After the TTL the
        idle reaper unloads cached models and the next request reloads them
        on demand.  Defaults to ``$MINERU_MODEL_IDLE_TTL_S`` when not given.
    vlm_config:
        Complete VLM connection configuration override; defaults to global model.vlm settings.
    job_db_path:
        SQLite path for the shared parse-job queue.  Empty selects the default
        shared queue database (``~/.mineru/queue.db``); an explicit path is used
        as-is.  The queue database is the single source of truth for job state.
    """
    upload_dir = upload_dir or ""
    tier = _normalize_server_tier(tier)
    server_tiers = _request_tiers_for_server_tier(tier, no_flash=no_flash, no_advanced=no_advanced)
    tier_runtime_options = _runtime_options_for_server_tiers(server_tiers)
    default_tier = select_default_quality_tier(tier_runtime_options)
    effort = effort_for_tier(tier)
    vlm_config = (vlm_config if vlm_config is not None else get_config().model.vlm).model_copy(deep=True)
    _preflight_tier_dependencies(tier, vlm_config)
    _api_key: str | None = api_key or None
    _upload_dir = pathlib.Path(upload_dir) if upload_dir else pathlib.Path(tempfile.mkdtemp(prefix="mineru_"))
    _upload_dir.mkdir(parents=True, exist_ok=True)
    if max_inline_bytes < 0:
        raise ValueError("max_inline_bytes must be non-negative")
    if max_url_bytes < 0:
        raise ValueError("max_url_bytes must be non-negative")
    language = validate_public_ocr_lang(language)

    _model_ids, _tiers = _model_ids_and_tiers_for_server_tiers(server_tiers)
    _preload_tier: DeploymentTier | None = None
    if preload_models and tier != "flash":
        _preload_tier = tier
    if model_idle_ttl_s is None:
        model_idle_ttl_s = _env_float("MINERU_MODEL_IDLE_TTL_S", 0.0)
    _model_idle_ttl_s = max(0.0, float(model_idle_ttl_s))

    @asynccontextmanager
    async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.upload_dir = _upload_dir
        application.state.tier = tier
        application.state.default_tier = default_tier
        application.state.flash_enabled = not no_flash
        application.state.tier_runtime_options = tier_runtime_options
        application.state.model_ids = _model_ids
        application.state.tiers = _tiers
        application.state.concurrency = concurrency
        application.state.url_timeout = url_timeout
        application.state.allow_local_source = allow_local_source
        application.state.max_inline_bytes = max_inline_bytes
        application.state.max_url_bytes = max_url_bytes
        application.state.allow_http_source = allow_http_source
        application.state.api_key = _api_key
        application.state.language = language
        application.state.effort = effort
        application.state.image_analysis = image_analysis
        application.state.preload_models = preload_models
        application.state.vlm_config = vlm_config
        application.state.model_preload_error = None
        job_store: JobStore = application.state.job_store
        token = runtime_owner.set(job_store.runtime_owner)
        try:
            if _preload_tier is not None:
                logger.info("Initializing VLM client and local models for startup tier %s", _preload_tier)
                try:
                    preload_result = await run_sync(
                        _preload_server_models,
                        _preload_tier,
                        language=language,
                        vlm_config=vlm_config,
                    )
                except Exception as exc:
                    error_code, error_msg = _classify_model_preload_error(exc)
                    application.state.model_preload_error = _ModelPreloadError(
                        code=error_code,
                        message=error_msg,
                    )
                    logger.exception("Model initialization failed for startup tier %s", _preload_tier)
                else:
                    logger.info(
                        "Model initialization completed for startup tier %s (engine=%s)",
                        _preload_tier,
                        preload_result.engine,
                    )
            job_store.resume_pending()
            idle_reaper: asyncio.Task[None] | None = None
            if _model_idle_ttl_s > 0:
                idle_reaper = asyncio.create_task(
                    _model_idle_reaper(job_store, _model_idle_ttl_s),
                    name="mineru-model-idle-reaper",
                )
            yield
        finally:
            if idle_reaper is not None:
                idle_reaper.cancel()
                try:
                    await idle_reaper
                except asyncio.CancelledError:
                    pass
            runtime_owner.reset(token)
            try:
                await job_store.shutdown()
            finally:
                if not upload_dir and _upload_dir.exists():
                    shutil.rmtree(_upload_dir, ignore_errors=True)

    enable_docs = _env_flag("MINERU_API_ENABLE_FASTAPI_DOCS", default=True)

    application = FastAPI(
        title="MinerU API",
        version="1.0.0",
        openapi_url="/openapi.json" if enable_docs else None,
        docs_url="/docs" if enable_docs else None,
        redoc_url="/redoc" if enable_docs else None,
        lifespan=_lifespan,
    )
    application.state.upload_dir = _upload_dir
    application.state.tier = tier
    application.state.default_tier = default_tier
    application.state.flash_enabled = not no_flash
    application.state.tier_runtime_options = tier_runtime_options
    application.state.model_ids = _model_ids
    application.state.tiers = _tiers
    application.state.concurrency = concurrency
    application.state.url_timeout = url_timeout
    application.state.allow_local_source = allow_local_source
    application.state.max_inline_bytes = max_inline_bytes
    application.state.max_url_bytes = max_url_bytes
    application.state.allow_http_source = allow_http_source
    application.state.api_key = _api_key
    application.state.language = language
    application.state.effort = effort
    application.state.image_analysis = image_analysis
    application.state.preload_models = preload_models
    application.state.vlm_config = vlm_config
    application.state.model_preload_error = None
    FileStore(_upload_dir).install(application.state)
    JobStore(concurrency=concurrency, db_path=job_db_path or None).install(application.state)
    application.add_middleware(GZipMiddleware, minimum_size=1000)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(ApiServerError)
    async def _api_server_error_handler(request: Request, exc: ApiServerError) -> JSONResponse:
        return _error_response(exc.status_code, exc.error)

    @application.exception_handler(RequestValidationError)
    async def _request_validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _error_response(
            400,
            ErrorDetail(
                type="invalid_request_error",
                code=_validation_error_code(exc),
                message=_validation_error_message(exc),
                param=_validation_error_param(exc),
            ),
        )

    @application.exception_handler(HTTPException)
    async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        return _error_response(exc.status_code, _http_exception_error(exc))

    @application.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled parse API error", exc_info=(type(exc), exc, exc.__traceback__))
        return _error_response(
            500,
            ErrorDetail(
                type="api_error",
                code="internal_error",
                message="Internal server error",
            ),
        )

    _PUBLIC_PATHS = frozenset({"/v1/health", "/v1/models", "/v1/tiers", "/monitor"})
    _PUBLIC_PREFIXES = ("/openapi", "/docs", "/redoc")

    async def _auth_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.url.path
        if path in _PUBLIC_PATHS or any(path.startswith(p) for p in _PUBLIC_PREFIXES) or path.startswith("/v1/models/"):
            return await call_next(request)
        api_key = (request.app.state.api_key or "").strip()
        if not api_key:
            return await call_next(request)
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] != api_key:
            return _error_response(
                401,
                ErrorDetail(
                    type="authentication_error",
                    code="invalid_api_key",
                    message="Invalid or missing API key",
                ),
            )
        return await call_next(request)

    application.middleware("http")(_auth_middleware)
    application.include_router(_build_v1_router())

    # ── 内置监控页（fork 扩展，不进入 OpenAPI）───────────────────────
    # 路由与 store 适配器在 mineru/parser/monitor_routes.py：上游没有 /monitor，单独放文件
    # 可以让同步上游 api-server 时只冲突这一行（ADR-0041 D1-c）。

    application.include_router(
        build_monitor_router(
            MonitorDeps(
                store=lambda request: request.app.state.job_store,
                warm=lambda: models_warm(),
                unload_idle=lambda: unload_idle_models(),
                fail=_raise_api_error,
                tier_ids=[item["id"] for item in _tiers],
                feature_sources=_parse_sources_for_server(allow_local_source=allow_local_source),
                output_formats=list(_LOCAL_PARSE_OUTPUT_FORMATS),
                version=__version__,
                model_idle_ttl_s=_model_idle_ttl_s,
                snapshot_ttl_s=MONITOR_SNAPSHOT_TTL_S,
                probe_timeout_s=MONITOR_PROBE_TIMEOUT_S,
                gpu_timeout_s=MONITOR_GPU_TIMEOUT_S,
            )
        )
    )


    return application


# ── CLI ──────────────────────────────────────────────────────────────


def _build_server_log_config(log_level: str) -> dict[str, Any]:
    """为服务日志构造独立配置，保留 root、模型日志和进度条的既有设置。"""
    log_config = deepcopy(uvicorn.config.LOGGING_CONFIG)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi"):
        log_config["loggers"].setdefault(name, {})["level"] = uvicorn.config.LOG_LEVELS[log_level]
    log_config["loggers"][logger.name] = {
        "handlers": ["default"],
        "level": uvicorn.config.LOG_LEVELS[log_level],
        "propagate": False,
    }
    return log_config


@click.command()
@click.option("--host", default="127.0.0.1", help="Server host")
@click.option("--port", default=8000, type=int, help="Server port")
@click.option(
    "--log-level",
    default=None,
    type=click.Choice(["critical", "error", "warning", "info", "debug", "trace"], case_sensitive=False),
    help=(
        "API service log level: critical, error, warning, info, debug, trace; "
        "default: global log.level. Also filters the Loguru default model-log sink."
    ),
)
@click.option(
    "--upload-dir",
    default="",
    help="Upload directory (default: auto-created temp dir)",
    type=click.Path(file_okay=False, writable=True, resolve_path=True),
)
@click.option(
    "--tier",
    default=None,
    # auto = 只按宿主能力公告可用档位，供 launcher / router 使用；其余取值为固定上限。
    type=click.Choice(("auto", *SERVER_TIERS)),
    help=(
        "Server capability tier ceiling: auto, flash, basic, standard, advanced. "
        "Defaults to standard, which accepts flash, basic, standard, and advanced requests."
    ),
)
@click.option(
    "--no-flash",
    is_flag=True,
    help="Disable Flash tier advertisement and execution.",
)
@click.option(
    "--no-advanced",
    is_flag=True,
    help="Disable Advanced tier advertisement and execution.",
)
@click.option(
    "--concurrency",
    default=1,
    type=int,
    help="Maximum concurrent parse jobs (default: 1)",
)
@click.option(
    "--url-timeout",
    default=60,
    type=int,
    help="Timeout in seconds for url source downloads (default: 60)",
)
@click.option(
    "--allow-local-source",
    is_flag=True,
    help="Allow local sources to read any path visible to the server process.",
)
@click.option(
    "--max-inline-bytes",
    default=_MAX_INLINE_BYTES_DEFAULT,
    type=int,
    help=f"Maximum decoded bytes for inline sources (default: {_MAX_INLINE_BYTES_DEFAULT})",
)
@click.option(
    "--max-url-bytes",
    default=_MAX_FILE_SIZE_BYTES_DEFAULT,
    type=int,
    help=f"Maximum bytes downloaded for url sources (default: {_MAX_FILE_SIZE_BYTES_DEFAULT})",
)
@click.option(
    "--allow-http-source",
    is_flag=True,
    help="Allow url sources to use plain HTTP. HTTPS is always allowed.",
)
@click.option(
    "--language",
    default="ch",
    type=str,
    metavar="[" + "|".join(_API_SERVER_LANGUAGES) + "]",
    help="Hybrid medium OCR language hint; accepted by other efforts for compatibility.",
)
@click.option(
    "--disable-image-analysis",
    is_flag=True,
    help="Disable image analysis for Hybrid backends.",
)
@click.option(
    "--preload-models",
    is_flag=True,
    help="Initialize VLM client and local Hybrid models at startup. Ignored for Flash.",
)
@click.option(
    "--model-idle-ttl",
    default=None,
    type=float,
    help=(
        "Unload cached models after N idle seconds; 0 keeps them resident. "
        "Unset falls back to $MINERU_MODEL_IDLE_TTL_S (default 0)."
    ),
)
@click.option("--vlm-server-url", default=None, type=str, help="Remote VLM URL; empty value selects local VLM.")
@click.option("--vlm-api-key", default=None, type=str, help="Bearer key for the remote VLM server.")
@click.option("--vlm-model", default=None, type=str, help="Remote VLM model name; empty value enables discovery.")
@click.option(
    "--vlm-http-timeout", default=None, type=click.IntRange(min=1), help="VLM HTTP timeout in seconds (default: 600)."
)
@click.option(
    "--vlm-max-concurrency", default=None, type=click.IntRange(min=1), help="VLM inference concurrency (default: 100)."
)
@click.option(
    "--api-key",
    default=None,
    type=str,
    help="Optional API key. When set, clients must pass Authorization: Bearer <key> to access protected endpoints.",
)
@click.option(
    "--job-db-path",
    default="",
    type=str,
    help="SQLite path for the shared parse-job queue. Empty uses the default shared queue database (~/.mineru/queue.db).",
)
def main(
    host: str,
    port: int,
    upload_dir: str,
    tier: ServerTier | None,
    no_flash: bool,
    no_advanced: bool,
    concurrency: int,
    url_timeout: int,
    allow_local_source: bool,
    max_inline_bytes: int,
    max_url_bytes: int,
    allow_http_source: bool,
    language: str,
    disable_image_analysis: bool,
    preload_models: bool,
    model_idle_ttl: float | None,
    api_key: str | None,
    vlm_server_url: str | None,
    vlm_api_key: str | None,
    vlm_model: str | None,
    vlm_http_timeout: int | None,
    vlm_max_concurrency: int | None,
    log_level: str | None,
    job_db_path: str,
) -> None:
    """合并显式 VLM 参数后启动 MinerU v1 REST API 服务，不修改全局配置。"""
    configure_standard_streams()
    effective_log_level = configure_global_log_level(log_level)
    shutdown_requested = threading.Event()
    server_ref: list[uvicorn.Server | None] = [None]

    def _request_shutdown() -> None:
        first_request = not shutdown_requested.is_set()
        shutdown_requested.set()
        server = server_ref[0]
        if server is not None:
            server.should_exit = True
        if first_request:
            _start_force_exit_timer()

    try:
        control_watcher = ManagedProcessControlWatcher.from_environment(_request_shutdown)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from None
    if control_watcher is not None:
        control_watcher.start()
    try:
        vlm_overrides = {
            "server_url": vlm_server_url,
            "api_key": vlm_api_key,
            "model": vlm_model,
            "http_timeout": vlm_http_timeout,
            "max_concurrency": vlm_max_concurrency,
        }
        vlm_settings = VlmConfig.model_validate(
            {
                **get_config().model.vlm.model_dump(),
                **{key: value for key, value in vlm_overrides.items() if value is not None},
            }
        )
        application = create_app(
            upload_dir=upload_dir,
            tier=tier,
            no_flash=no_flash,
            no_advanced=no_advanced,
            concurrency=concurrency,
            url_timeout=url_timeout,
            allow_local_source=allow_local_source,
            max_inline_bytes=max_inline_bytes,
            max_url_bytes=max_url_bytes,
            allow_http_source=allow_http_source,
            api_key=api_key,
            language=language,
            image_analysis=not disable_image_analysis,
            preload_models=preload_models,
            model_idle_ttl_s=model_idle_ttl,
            vlm_config=vlm_settings,
            job_db_path=job_db_path or str(default_queue_db_path()),
        )
    except ParseServerStartupError as exc:
        if control_watcher is not None:
            control_watcher.close()
        raise click.ClickException(str(exc)) from None
    except ValueError as exc:
        if control_watcher is not None:
            control_watcher.close()
        raise click.ClickException(str(exc)) from exc

    config = uvicorn.Config(
        application,
        host=host,
        port=port,
        log_level=effective_log_level,
        log_config=_build_server_log_config(effective_log_level),
    )
    server = uvicorn.Server(config)
    server_ref[0] = server
    if shutdown_requested.is_set():
        server.should_exit = True
    try:
        server.run()
    finally:
        if control_watcher is not None:
            control_watcher.close()


if __name__ == "__main__":
    main()



# ═══════════════════════════════════════════════════════════════════════
#  TASKS 执行内核（ADR-0041 P1 切片 1a：搬入但未接路由，jobs 仍走原内核）
#  来源：上游 mineru/parser/api_server.py 的执行层；fork 已有的
#  _validate_source_policy / _page_range_from_result_pages / _ExtractedSource /
#  _extract_bytes / _suffix_type 直接复用，不在此重复定义。
# ═══════════════════════════════════════════════════════════════════════


class _StoredSource(BaseModel):
    model_config = _PYDANTIC_CONFIG
    type: Literal["file_id"] = "file_id"
    file_id: str


class _UrlSource(BaseModel):
    model_config = _PYDANTIC_CONFIG
    type: Literal["url"] = "url"
    url: str


_ExecutionSource = Annotated[
    _StoredSource | _UrlSource,
    Field(discriminator="type"),
]


class _ExecutionRequest(BaseModel):
    """本地单文件执行请求，公开结果身份与内部源文件引用分别保存。"""

    model_config = _PYDANTIC_CONFIG
    source: _ExecutionSource
    file_id: str
    file_name: str
    bytes: int | None = None
    sha256sum: str | None = None
    page_range: str | None = Field(default=None, description=PAGE_RANGE_DESCRIPTION, examples=["1-5,8,r3-r1", "all"])
    tier: Tier | None = None
    ocr_mode: Literal["auto", "txt", "ocr"] = "auto"
    output_formats: list[TaskOutputFormat] = Field(default_factory=lambda: ["default"])
    # fork 扩展：翻译参数，只在内核执行阶段消费；连接参数仍取服务端配置。
    translate: TranslateRequest | None = None
    # fork 扩展：jobs 词汇的额外产物（markdown / middle_json / zip / layout_pdf ...）。
    # 不改上游 TaskOutputFormat 的取值域；这些格式由 collect_outputs 另行落盘。
    artifact_formats: list[str] = Field(default_factory=list)


def _get_execution_store(request: Request) -> ExecutionStore:
    """读取当前应用持有的单文件执行存储。"""
    return request.app.state.execution_store


def _validate_execution_source_policy(req: _ExecutionRequest, *, allow_http_source: bool) -> None:
    """校验单个来源并保留 Tasks 对外错误参数的位置约定。"""
    try:
        _validate_source_policy(req.source, allow_http_source=allow_http_source)
    except ValueError as exc:
        message = str(exc)
        code = "unsupported_source" if "source" in message else "invalid_request"
        raise_api_error(400, code=code, message=message, param="files.0.source")


@dataclass
class _ExecutionRecord:
    """保存一次单文件执行的状态和资源租约，批次进度只由父 Task 聚合。"""

    id: str
    request: _ExecutionRequest
    status: TaskFileState = "pending"
    created_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    page_range: str = ""
    parse: FileParseInfo | None = None
    error: ErrorDetail | None = None
    input_blobs: dict[str, str] = field(default_factory=dict)
    input_metadata: TaskInputMetadata | None = None
    prepared_input: _PreparedInput | None = None
    file_store: FileStore | None = None
    usage_counted: bool = False
    result_file_id: str | None = None
    retention_held: bool = False
    retention_epoch: float | None = None
    # fork 扩展（ADR-0041 D1-a）：页级进度与 jobs 专属产物，由内核写入、投影读取。
    progress: TaskProgress | None = None
    output_files: OutputFiles | None = None


def _discard_unfinished_output(rec: _ExecutionRecord) -> None:
    """失败或取消时撤销预留结果，阻止尚在排空的后台线程发布迟到产物。"""
    if rec.file_store is not None and rec.status != "completed":
        rec.file_store.discard_file_id(rec.request.file_id)


class ExecutionStore:
    """管理本地单文件执行、并发名额及结果保留期。"""

    def __init__(self, concurrency: int = 1, retention_seconds: int = 86400) -> None:
        """初始化本应用执行状态、准备限流与解析信号量。"""
        self.retention_seconds = retention_seconds
        self._jobs_created = 0
        self._files_processed = 0
        self._pages_processed = 0
        self._executions: dict[str, _ExecutionRecord] = {}
        self._concurrency = max(1, concurrency)
        self._semaphore = asyncio.Semaphore(self._concurrency)
        self._preparation_semaphore = asyncio.Semaphore(self._concurrency)
        self._started_at = execution_timestamp()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._completion_events: dict[str, asyncio.Event] = {}
        self._closing = False
        self.runtime_owner = RuntimeOwner()

    def fail_engine(self, message: str) -> None:
        """标记本应用未结束执行的引擎错误，并沿原边界取消和排空任务。"""
        if self.runtime_owner.engine_error is None:
            self.runtime_owner.engine_error = message
        current = asyncio.current_task()
        for execution_id, task in tuple(self._tasks.items()):
            rec = self._executions[execution_id]
            if task.done() or rec.status == "canceled":
                continue
            rec.status = "failed"
            rec.error = ErrorDetail(type="engine_error", code="engine_dead", message=message)
            _discard_unfinished_output(rec)
            if task is not current and not task.cancelling():
                task.cancel()

    def require_ready(self) -> None:
        """健康和提交入口共用引擎死亡状态及现有错误封装。"""
        message = self.runtime_owner.engine_error
        if message is not None:
            self.fail_engine(message)
            raise_api_error(503, code="engine_dead", message=message)

    def start_task(
        self,
        rec: _ExecutionRecord,
        operation: Callable[[], Awaitable[None]],
        *,
        prepare: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """保存真实后台任务及所属应用租约，排队取消也不会开始解析。"""
        self.require_ready()
        if self._closing:
            raise_api_error(503, code="server_shutting_down", message="Server is shutting down")
        self._completion_events[rec.id] = asyncio.Event()

        async def run_owned() -> None:
            """准备输入不占解析名额，等待解析时仍限制准备任务数以控制内存。"""
            token = runtime_owner.set(self.runtime_owner)
            acquired = False
            try:
                if prepare is not None:
                    async with self._preparation_semaphore:
                        if rec.status not in {"canceled", "failed"}:
                            await prepare()
                        if rec.status != "pending":
                            return
                        # 取得解析名额后才允许下一份输入准备，避免待解析字节无限堆积。
                        await self._semaphore.acquire()
                        acquired = True
                else:
                    await self._semaphore.acquire()
                    acquired = True
                if rec.status == "pending":
                    await operation()
            except asyncio.CancelledError:
                if rec.status != "failed":
                    rec.status = "canceled"
                raise
            finally:
                rec.prepared_input = None
                if acquired:
                    self._semaphore.release()
                runtime_owner.reset(token)

        def finished(task: asyncio.Task[None]) -> None:
            """回收句柄并读取异常，覆盖任务首次执行前就被取消的路径。"""
            self._tasks.pop(rec.id, None)
            rec.finished_at = execution_timestamp()
            if not rec.retention_held:
                if rec.retention_epoch is None:
                    rec.retention_epoch = time.time()
                if rec.file_store is not None:
                    rec.file_store.finalize_outputs(rec.id, rec.retention_epoch)
            if rec.file_store is not None:
                rec.file_store.release_inputs(rec.input_blobs)
            if not task.cancelled():
                error = task.exception()
                if error is not None:
                    logger.error("Parse job task failed: %s", rec.id, exc_info=(type(error), error, error.__traceback__))
                    if rec.status != "canceled":
                        rec.status = "failed"
            _discard_unfinished_output(rec)
            self._record_usage(rec)
            self._completion_events[rec.id].set()

        task = asyncio.create_task(run_owned(), name=f"mineru-job-{rec.id}")
        self._tasks[rec.id] = task
        task.add_done_callback(finished)

    async def wait_for_terminal(self, job_id: str, timeout: float) -> _ExecutionRecord:
        """只等待完成通知，超时或等待方取消不会传播到后台解析任务。"""
        rec = self.get(job_id)
        event = self._completion_events.get(job_id)
        if event is not None:
            try:
                await asyncio.wait_for(event.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass
        return rec

    async def shutdown(self) -> None:
        """停止接单并等待所有任务清理，再释放应用持有的推理运行时。"""
        self._closing = True
        tasks = list(self._tasks.items())
        for job_id, task in tasks:
            if not task.done():
                rec = self._executions[job_id]
                if rec.status not in {"canceled", "failed"}:
                    rec.status = "canceled"
                if not task.cancelling():
                    task.cancel()
        try:
            await drain_future(asyncio.gather(*(task for _, task in tasks), return_exceptions=True))
        finally:
            from ..model.runtime.ownership import release_runtime_owner

            await run_sync(release_runtime_owner, self.runtime_owner)

    def create(self, req: _ExecutionRequest, file_store: FileStore, *, execution_id: str | None = None) -> _ExecutionRecord:
        """登记一个已确定档位的文件执行，持有源字节引用而不创建内部批次。"""
        if req.tier is None:
            raise ValueError("_ExecutionRequest.tier must be resolved before execution creation")
        execution_id = execution_id or new_execution_id()
        if execution_id in self._executions:
            raise_api_error(409, code="job_already_exists", message="Job already exists")
        rec = _ExecutionRecord(
            id=execution_id,
            request=req,
            status="waiting-file" if isinstance(req.source, _UrlSource) else "pending",
            created_at=execution_timestamp(),
            page_range=req.page_range or "",
            file_store=file_store,
            input_blobs=file_store.acquire_inputs([req.source.file_id] if isinstance(req.source, _StoredSource) else []),
        )
        self._executions[execution_id] = rec
        self._jobs_created += 1
        return rec

    def collect_expired(self) -> None:
        """按清理完成时间删除终态任务、事件及其文件视图，运行任务不受 TTL 影响。"""
        if not self.retention_seconds:
            return
        now = time.time()
        for job_id, rec in tuple(self._executions.items()):
            if job_id in self._tasks or rec.finished_at is None or rec.retention_held:
                continue
            finished = rec.retention_epoch or datetime.fromisoformat(rec.finished_at.replace("Z", "+00:00")).timestamp()
            if finished + self.retention_seconds <= now:
                self._record_usage(rec)
                self._executions.pop(job_id)
                self._completion_events.pop(job_id, None)

    def release_task_result(self, job_id: str, finished: float) -> None:
        """父 Task 收尾后才开始子作业与产物的保留期，不更改真实完成时间。"""
        rec = self._executions.get(job_id)
        if rec is None:
            return
        rec.retention_held = False
        rec.retention_epoch = finished
        if rec.file_store is not None:
            rec.file_store.finalize_outputs(job_id, finished)

    def get(self, job_id: str) -> _ExecutionRecord:
        """读取仍在保留期内的执行，未知标识沿用已有错误合同。"""
        self.collect_expired()
        rec = self._executions.get(job_id)
        if rec is None:
            raise_api_error(
                404,
                code="job_not_found",
                message=f"Job {job_id} not found",
            )
        return rec

    def cancel(self, job_id: str) -> _ExecutionRecord:
        """取消尚未完成的执行并撤销结果预留，不强制中断同步工作。"""
        rec = self.get(job_id)
        if rec.status in ("completed", "failed", "canceled"):
            raise_api_error(
                409,
                code="job_already_terminal",
                message=f"Job is {rec.status}",
            )
        rec.status = "canceled"
        _discard_unfinished_output(rec)
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
        return rec

    def snapshot(self, rec: _ExecutionRecord) -> TaskExecution:
        """返回独立的有类型快照，公开文件身份始终取预留结果 ID。"""
        return TaskExecution(
            execution_id=rec.id,
            file_id=rec.request.file_id,
            file_name=rec.request.file_name,
            status=rec.status,
            created_at=rec.created_at,
            started_at=rec.started_at,
            finished_at=rec.finished_at,
            page_range=rec.page_range,
            parse=rec.parse.model_copy(deep=True) if rec.parse is not None else None,
            result_file_id=rec.result_file_id,
            error=rec.error.model_copy(deep=True) if rec.error is not None else None,
            input_metadata=rec.input_metadata,
        )

    def _record_usage(self, rec: _ExecutionRecord) -> None:
        """每个执行只计入一次成功文件和实际页面，用量不随记录到期倒退。"""
        if not rec.usage_counted:
            if rec.status == "completed":
                self._files_processed += 1
                self._pages_processed += _count_pages_in_range(rec.page_range)
            rec.usage_counted = True

    def usage(self, access_level: AccessLevel) -> UsageResponse:
        """保留公开 jobs_created 与并发上限字段，按真实单文件执行累计用量。"""
        pending = [rec for rec in self._executions.values() if not rec.usage_counted and rec.status == "completed"]
        return UsageResponse(
            access_level=access_level,
            billing_period=UsageBillingPeriod(start=self._started_at),
            current=UsageCurrent(
                pages_processed=self._pages_processed + sum(_count_pages_in_range(rec.page_range) for rec in pending),
                files_processed=self._files_processed + len(pending),
                jobs_created=self._jobs_created,
            ),
            limits=UsageLimits(
                max_concurrent_jobs=self._concurrency,
                max_file_retention_days=(self.retention_seconds + 86399) // 86400 if self.retention_seconds else None,
            ),
        )

    def install(self, app_state: State) -> None:
        """把执行存储显式安装到当前应用实例。"""
        app_state.execution_store = self


def _execution_can_default_to_flash(req: _ExecutionRequest) -> bool:
    """原生格式或等待下载后识别类型的无扩展名 URL 可使用 Flash 回退。"""
    return is_flash_only_parse_extension(req.file_name) or (
        isinstance(req.source, _UrlSource) and not pathlib.Path(req.file_name).suffix
    )


def _execution_requires_flash(req: _ExecutionRequest) -> bool:
    """按清单声明的逻辑文件名判断单文件是否必须使用原生解析。"""
    return is_flash_only_parse_extension(req.file_name)


@dataclass(frozen=True, slots=True)
class _PreparedInput:
    """暂存已校验的 URL 输入及准备耗时，等待解析队列不计入文件执行耗时。"""

    source: _ExtractedSource
    duration_seconds: float


def _validate_url_input(rec: _ExecutionRecord, extracted: _ExtractedSource) -> None:
    """下载完成后核对声明大小与哈希，实际输入元数据直接归属于本次执行。"""
    data = extracted.data
    if not data:
        raise MineruError("invalid_request", "Empty files are not supported")
    if rec.request.bytes is not None and len(data) != rec.request.bytes:
        raise MineruError("bytes_mismatch", "Declared size does not match downloaded bytes")
    if rec.request.sha256sum is not None and hashlib.sha256(data).hexdigest() != rec.request.sha256sum:
        raise MineruError("file_hash_mismatch", "SHA-256 mismatch")
    rec.input_metadata = TaskInputMetadata(bytes=len(data))


def _validate_kernel_source_policy(source: _ExecutionSource, *, allow_http_source: bool) -> None:
    """执行层仅接受已校验的源文件引用或遵守服务策略的 URL。"""
    if isinstance(source, _StoredSource):
        return
    scheme = urlparse(source.url).scheme.lower()
    if scheme == "https" or (scheme == "http" and allow_http_source):
        return
    raise ValueError("url source must use https unless --allow-http-source is enabled")


async def _extract_execution_bytes(
    source: _ExecutionSource,
    file_store: FileStore,
    *,
    url_timeout: int = 60,
    allow_http_source: bool = False,
    max_url_bytes: int = _MAX_URL_BYTES_DEFAULT,
    input_blobs: dict[str, str] | None = None,
) -> _ExtractedSource:
    """按既有来源策略读取字节，并保留不会由临时文件替代的来源上下文。"""
    _validate_kernel_source_policy(
        source,
        allow_http_source=allow_http_source,
    )
    if isinstance(source, _StoredSource):
        sha = (input_blobs or {}).get(source.file_id)
        if sha is None:
            sha = file_store.get_file(source.file_id).sha256sum
        if sha is None:
            raise ValueError("File has no content")
        return _ExtractedSource(file_store.read_blob(sha))
    if isinstance(source, _UrlSource):
        async with httpx.AsyncClient(timeout=url_timeout) as cli:
            # 流式读取并在超过 max_url_bytes 时中止，避免无上限响应被整包缓冲进内存。
            async with cli.stream("GET", source.url) as r:
                r.raise_for_status()
                chunks: list[bytes] = []
                received = 0
                async for chunk in r.aiter_bytes():
                    received += len(chunk)
                    if received > max_url_bytes:
                        raise ValueError(f"url source exceeds max_url_bytes ({max_url_bytes})")
                    chunks.append(chunk)
                return _ExtractedSource(
                    b"".join(chunks),
                    source_uri=str(r.url),
                    transport_encoding=r.charset_encoding,
                    media_type=(r.headers.get("content-type") or "").partition(";")[0].strip().casefold() or None,
                )
    raise ValueError(f"Unknown source type: {type(source)}")


async def _prepare_execution_input(
    rec: _ExecutionRecord,
    file_store: FileStore,
    *,
    url_timeout: int,
    allow_http_source: bool,
    max_url_bytes: int,
) -> None:
    """在准备限流内下载一个 URL，保留来源及耗时，完成后再等待解析名额。"""
    if rec.status in {"canceled", "failed"} or not isinstance(rec.request.source, _UrlSource):
        return
    rec.status = "waiting-file"
    rec.started_at = rec.started_at or execution_timestamp()
    started = time.monotonic()
    try:
        extracted = await _extract_execution_bytes(
            rec.request.source,
            file_store,
            url_timeout=url_timeout,
            allow_http_source=allow_http_source,
            max_url_bytes=max_url_bytes,
        )
        _validate_url_input(rec, extracted)
        rec.prepared_input = _PreparedInput(extracted, time.monotonic() - started)
        if rec.status not in {"canceled", "failed"}:
            rec.status = "pending"
    except Exception as exc:
        logger.exception("Parse-server input preparation failed: job_id=%s file=%r", rec.id, rec.request.file_name)
        if rec.status in {"canceled", "failed"}:
            return
        rec.status = "failed"
        rec.error = _kernel_error_detail(exc)


def _kernel_error_detail(exc: Exception) -> ErrorDetail:
    """内核失败的错误信封。

    fork 的 jobs 契约要求 ``type``（ADR-0041 P0 快照已钉住），上游 Tasks 的 ErrorDetail
    没有这个字段，所以内核构造错误时按 fork 规则补齐：MineruError 透传自身 type，
    其余按引擎失败处理。
    """
    if isinstance(exc, MineruError):
        return ErrorDetail(type=exc.type, code=exc.code, message=str(exc), param=exc.param)
    return ErrorDetail(type="engine_error", code="parse_failed", message=str(exc))


def _kernel_page_progress(rec: _ExecutionRecord) -> Callable[[int, int, str], None]:
    """页级进度回调：写入执行记录，由 tasks 详情与 jobs 投影共同读取（ADR-0041 D1-a）。"""

    def _report(current_page: int, total_pages: int, stage: str) -> None:
        rec.progress = TaskProgress(
            completed=0,
            failed=0,
            total=1,
            pages=TaskPagesProgress(current_page=current_page, total_pages=total_pages, stage=stage),
        )

    return _report


def _set_kernel_stage(rec: _ExecutionRecord, stage: str) -> None:
    """阶段切换（如 translating）保留已知页数，只改 stage。"""
    pages = rec.progress.pages if rec.progress is not None else None
    rec.progress = TaskProgress(
        completed=0,
        failed=0,
        total=1,
        pages=TaskPagesProgress(
            current_page=pages.current_page if pages else 0,
            total_pages=pages.total_pages if pages else 0,
            stage=stage,
        ),
    )


async def _run_execution(
    rec: _ExecutionRecord,
    file_store: FileStore,
    *,
    image_analysis: bool,
    url_timeout: int = 60,
    allow_http_source: bool = False,
    max_url_bytes: int = _MAX_URL_BYTES_DEFAULT,
    vlm_config: VlmConfig | None = None,
    execution_store: ExecutionStore | None = None,
) -> None:
    """执行唯一输入并发布同一公开文件身份的产物，取消时排空已有同步阶段。"""
    if rec.status in {"canceled", "failed"}:
        return
    rec.status = "running"
    rec.started_at = rec.started_at or execution_timestamp()
    req = rec.request
    prepared = rec.prepared_input
    rec.prepared_input = None

    with tempfile.TemporaryDirectory(prefix="mineru_job_") as tmpdir:
        try:
            file_started = time.monotonic() - (prepared.duration_seconds if prepared is not None else 0)
            extracted = (
                prepared.source
                if prepared is not None
                else await _extract_execution_bytes(
                    req.source,
                    file_store,
                    url_timeout=url_timeout,
                    allow_http_source=allow_http_source,
                    max_url_bytes=max_url_bytes,
                    input_blobs=rec.input_blobs,
                )
            )
            data = extracted.data
            # fork 扩展：jobs 词汇的产物走 collect_outputs；上游 output_formats
            # （default/docx/html/latex）继续走单一结果产物通道。
            fork_output_formats = list(req.artifact_formats)
            if prepared is None and isinstance(req.source, _UrlSource):
                _validate_url_input(rec, extracted)
            suffix = pathlib.Path(req.file_name).suffix
            stype = _suffix_type(req.file_name)
            if not stype and not suffix and isinstance(req.source, _UrlSource) and extracted.media_type == "text/html":
                stype = "html"
                suffix = ".html"
            if not stype:
                raise ValueError(f"Unsupported file type: {req.file_name}")

            suffix = suffix or ".pdf"
            tmp_path = pathlib.Path(tmpdir) / f"input_0{suffix}"
            tmp_path.write_bytes(data)
            effective_tier = batch_effective_parse_tier(req.tier, suffix)
            source_context = None
            if stype == "html":
                from docvortex.document.contracts import HtmlSourceContext

                source_context = HtmlSourceContext(
                    source_uri=extracted.source_uri,
                    local_resource_root=extracted.local_resource_root,
                    transport_encoding=extracted.transport_encoding,
                )
            result = await parse_async(
                str(tmp_path),
                tier=effective_tier,
                ocr_mode=req.ocr_mode,
                image_analysis=image_analysis,
                page_range=req.page_range or "",
                source_context=source_context,
                vlm_config=vlm_config,
                progress_callback=_kernel_page_progress(rec),
            )
            if rec.status in {"canceled", "failed"}:
                return
            # 校验解析结果确实带 mineru 扩展元数据（内核产物的前置条件）。
            MinerUMetadata.model_validate(result.middle_json.extensions.get("mineru"))
            # fork 扩展：翻译阶段与 jobs 专属产物。内容基准切到译文，原结果保留给
            # markdown_source 与原文版面 PDF；失败语义与 jobs 路径一致。
            content_result = result
            if req.translate is not None:
                _set_kernel_stage(rec, "translating")
                try:
                    content_result = await _translate_parse_result(result, req.translate)
                except ValueError as exc:
                    raise MineruError("invalid_request", str(exc), "translate") from None
            if fork_output_formats:
                rec.output_files = await collect_outputs(
                    result=result,
                    content_result=content_result,
                    translate_requested=req.translate is not None,
                    output_formats=fork_output_formats,
                    name=pathlib.Path(req.file_name).name,
                    job_id=rec.id,
                    source_bytes=data,
                    suffix=suffix,
                    page_range=req.page_range or "",
                    deps=OutputDeps(
                        store=file_store,
                        render_layout_pdf=_render_layout_pdf_bytes,
                        render_translated_layout_pdf=_render_translated_layout_pdf_bytes,
                        compute_layout_quality=_compute_layout_quality,
                        build_zip=_build_self_contained_zip_output,
                    ),
                )
            from .task_outputs import build_task_output

            try:
                artifact = await run_sync(build_task_output, result, req.output_formats, pathlib.Path(tmpdir) / "outputs_0")
                if rec.status in {"canceled", "failed"}:
                    return
                rec.result_file_id = await run_sync(
                    file_store.create_file_for_output_path,
                    pathlib.Path(req.file_name).stem + artifact.suffix,
                    artifact,
                    job_id=rec.id,
                    file_id=req.file_id,
                )
                if rec.status in {"canceled", "failed"}:
                    file_store.discard_file_id(rec.result_file_id)
                    return
            except Exception as exc:
                raise MineruError("result_packaging_failed", str(exc)) from exc

            rec.page_range = _page_range_from_result_pages(result.pages)
            # 上游把实际 tier 放进 FileParseInfo；fork 的 jobs 契约里 parse 对象没有 tier
            # 字段（ADR-0041 P0 快照钉住键集）。是否对外公开该字段属 1b 的契约决定，
            # 这里先不透传，避免分支实验改动 jobs 响应形状。
            rec.parse = FileParseInfo(
                duration_ms=int((time.monotonic() - file_started) * 1000),
                parser_version=__version__,
            )
            rec.status = "completed"
        except Exception as exc:
            if execution_store is not None and is_fatal_engine_error(exc):
                execution_store.fail_engine(str(exc))
                raise
            if rec.status in {"canceled", "failed"}:
                return
            logger.exception(
                "Parse-server job file failed: job_id=%s file=%r tier=%s page_range=%r",
                rec.id,
                req.file_name,
                req.tier,
                rec.page_range,
            )
            rec.status = "failed"
            rec.error = _kernel_error_detail(exc)
        finally:
            rec.finished_at = execution_timestamp()


async def submit_execution(
    body: _ExecutionRequest,
    request: Request,
    file_store: FileStore,
    execution_store: ExecutionStore,
    *,
    execution_id: str | None = None,
) -> _ExecutionRecord:
    """校验单文件执行请求并接入唯一并发队列，不再创建内部批次或按序号映射。"""
    try:
        body.page_range = normalize_page_range_input(body.page_range) or None
    except MineruError as exc:
        raise_api_error(400, code=exc.code, message=str(exc), param="files.0.page_range")
    _require_model_preload_ready(request)
    default_tier: Tier | None = request.app.state.default_tier
    can_default_to_flash = _execution_can_default_to_flash(body)
    native_document = _execution_requires_flash(body)
    if native_document:
        body.tier = "flash"
    if body.tier is None and default_tier is None:
        if can_default_to_flash:
            body.tier = "flash"
        else:
            raise_api_error(
                503,
                code="quality_tier_unavailable",
                message=(
                    "No basic, standard, or advanced tier available in this server. "
                    "Pass tier='flash' explicitly for flash parsing."
                ),
            )
    else:
        body.tier = body.tier or default_tier
    runtime_options: dict[Tier, ParserRuntimeOptions] = request.app.state.tier_runtime_options
    # 公开 runtime 表仅约束 PDF/图片；原生文档始终走独立 Flash 路径。
    runtime = runtime_options_for_tier("flash") if native_document else runtime_options.get(body.tier)
    if runtime is None and can_default_to_flash:
        runtime = runtime_options_for_tier("flash")
    if runtime is None:
        raise_api_error(
            400,
            code="invalid_request",
            message=f"Tier '{body.tier}' not available in this server",
        )
    _validate_execution_source_policy(body, allow_http_source=request.app.state.allow_http_source)
    if execution_store._closing:
        raise_api_error(503, code="server_shutting_down", message="Server is shutting down")
    rec = execution_store.create(body, file_store, execution_id=execution_id)
    rec.retention_held = True
    url_timeout_val: int = request.app.state.url_timeout
    allow_http_source_val: bool = request.app.state.allow_http_source
    max_url_bytes_val: int = request.app.state.max_url_bytes
    image_analysis_val: bool = request.app.state.image_analysis
    vlm_config_val: VlmConfig = request.app.state.vlm_config

    async def _bg_run() -> None:
        """运行单文件内容，排队、资源租约和取消排空仍由执行存储管理。"""
        await _run_execution(
            rec,
            file_store,
            image_analysis=image_analysis_val,
            url_timeout=url_timeout_val,
            allow_http_source=allow_http_source_val,
            max_url_bytes=max_url_bytes_val,
            vlm_config=vlm_config_val,
            execution_store=execution_store,
        )

    async def _bg_prepare() -> None:
        """沿用来源配置准备 URL 输入，完整下载并校验后才进入解析队列。"""
        await _prepare_execution_input(
            rec,
            file_store,
            url_timeout=url_timeout_val,
            allow_http_source=allow_http_source_val,
            max_url_bytes=max_url_bytes_val,
        )

    try:
        execution_store.start_task(rec, _bg_run, prepare=_bg_prepare if isinstance(body.source, _UrlSource) else None)
    except BaseException:
        file_store.release_inputs(rec.input_blobs)
        execution_store._executions.pop(rec.id, None)
        execution_store._jobs_created -= 1
        raise
    return rec



__all__ = ["create_app", "main"]
