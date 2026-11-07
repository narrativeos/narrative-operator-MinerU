# Copyright (c) Opendatalab. All rights reserved.
"""jobs 请求 → Tasks 接单载荷（ADR-0041 P1 翻转的写方向）。

翻转本身要一次做完（两个状态机不能同时暴露），这里先把映射与校验搬成可测的纯函数，
让那一刀只剩路由装配。映射规则全部是静态表。

输入落地方式刻意复用 Tasks 的**内容去重**通道而不是新发明字段：把 jobs 的四种来源
（``file_id`` / ``inline`` / ``local`` / ``url``）在接单阶段固化成 blob + ``sha256sum``，
``TaskStore`` 随后用 ``find_upload`` 命中同一份字节并直接开始执行，不会进入
``waiting-file``。这样 jobs 面不需要给上游 contract 加 fork 字段。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from ..tasks.contracts import TaskFileInput, UploadTaskOptions
from ..utils.async_utils import run_sync
from .api_errors import _raise_api_error
from .jobs_translate import TranslateRequest

if TYPE_CHECKING:  # 仅类型引用：运行期不依赖 api_server，避免与路由层形成导入环
    from .api_server import CreateJobRequest, FileStore
from .page_range import normalize_page_range_input

# jobs 输出格式 → 上游 output_formats 取值 + fork artifact_formats 槽位。
JOBS_FORMAT_TO_TASK_FORMAT: dict[str, str] = {
    "markdown": "default",
    "html": "html",
    "latex": "latex",
    "docx": "docx",
}
JOBS_FORMAT_TO_ARTIFACT_SLOT: dict[str, str] = {
    "middle_json": "middle_json",
    "structured_content": "structured_content",
    "layout_quality": "layout_quality",
    "layout_pdf": "layout_pdf",
    "markdown_source": "markdown_source",
    "layout_pdf_translated": "layout_pdf_translated",
    "zip": "zip",
}


def split_output_formats(output_formats: list[str]) -> tuple[list[str], list[str]]:
    """拆成上游词汇与 fork 槽位；顺序保持请求顺序，缺省补 ``default``。"""
    task_formats: list[str] = []
    artifacts: list[str] = []
    for fmt in output_formats:
        task_fmt = JOBS_FORMAT_TO_TASK_FORMAT.get(fmt)
        if task_fmt is not None:
            if task_fmt not in task_formats:
                task_formats.append(task_fmt)
            if fmt in JOBS_FORMAT_TO_ARTIFACT_SLOT:  # pragma: no cover - 两张表互斥
                artifacts.append(JOBS_FORMAT_TO_ARTIFACT_SLOT[fmt])
            continue
        slot = JOBS_FORMAT_TO_ARTIFACT_SLOT.get(fmt)
        if slot is None:
            _raise_api_error(
                400,
                error_type="invalid_request_error",
                code="unsupported_output_format",
                message=f"Unknown output format: {fmt}",
            )
        if slot not in artifacts:
            artifacts.append(slot)
    if not task_formats:
        # jobs 允许只要求 middle_json 等产物；上游 output_formats 至少要有取值，
        # 用 default 占位并由 artifact 通道提供实际产物。
        task_formats = ["default"]
    return task_formats, artifacts


def options_from_job_request(body: CreateJobRequest, *, tier: str) -> UploadTaskOptions:
    """jobs 请求参数 → 任务级选项。"""
    task_formats, artifacts = split_output_formats(body.output_formats)
    return UploadTaskOptions.model_validate(
        {
            "tier": tier,
            "ocr_mode": body.ocr_mode,
            # 已知语义差：上游页范围在任务级。单文件回填，多文件留空。
            "page_range": (body.files[0].page_range or "") if len(body.files) == 1 else "",
            "output_formats": task_formats,
            "artifact_formats": artifacts,
            "translate_lang_in": body.translate.lang_in if body.translate else None,
            "translate_lang_out": body.translate.lang_out if body.translate else None,
        }
    )


def _decode_inline(name: str, data: str, max_inline_bytes: int) -> bytes:
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        _raise_api_error(
            400,
            error_type="invalid_request_error",
            code="invalid_request",
            message="Inline source data is not valid base64",
            param="files.0.source.data",
        )
    if len(raw) > max_inline_bytes:
        _raise_api_error(
            413,
            error_type="invalid_request_error",
            code="file_too_large",
            message=f"Inline source exceeds {max_inline_bytes} bytes",
            param="files.0.source.data",
        )
    return raw


async def _bytes_for_source(
    source: Any,
    store: FileStore,
    *,
    allow_local_source: bool,
    max_inline_bytes: int,
) -> tuple[bytes | None, str | None, str]:
    """返回 ``(bytes, url, file_name)``；url 来源不在接单阶段拉取。"""
    if source.type == "url":
        return None, str(source.url), _name_from_url(str(source.url))
    if source.type == "inline":
        return _decode_inline(source.name, source.data, max_inline_bytes), None, source.name
    if source.type == "file_id":
        # 服务端内部读取：HTTP 层的“匿名不可回读输入文件”策略不适用于接单阶段。
        record = store.get_file(source.file_id)
        if record.sha256sum is None:
            _raise_api_error(
                409,
                error_type="api_error",
                code="file_content_unavailable",
                message="Source file has no stored content",
                param="files.0.source.file_id",
            )
        return await run_sync(store.read_blob, record.sha256sum), None, record.filename
    if source.type == "local":
        if not allow_local_source:
            _raise_api_error(
                403,
                error_type="permission_error",
                code="local_source_disabled",
                message="Local file sources are disabled on this server",
                param="files.0.source.path",
            )
        path = _local_source_path(Path(source.path))
        return await run_sync(path.read_bytes), None, path.name
    _raise_api_error(
        400, error_type="invalid_request_error", code="invalid_request", message="Unsupported file source", param="files"
    )


def _name_from_url(url: str) -> str:
    """从 URL 取可读文件名，兜底 input.pdf。"""
    from urllib.parse import urlparse

    name = PurePosixPath(urlparse(url).path).name
    return name or "input.pdf"


def _local_source_path(raw: str) -> Path:
    from pathlib import Path

    path = Path(raw)
    if not path.is_file():
        _raise_api_error(
            404, error_type="invalid_request_error", code="file_not_found", message="Local source file not found", param="files"
        )
    return path


def _materialize_source(store: FileStore, file_name: str, data: bytes, sha: str) -> None:
    """写入 blob 并注册输入文件视图，交给 Tasks 的去重通道复用。"""
    with tempfile.NamedTemporaryFile(prefix="mineru-jobs-", suffix=Path(file_name).suffix, delete=False) as handle:
        handle.write(data)
        staged = Path(handle.name)
    store.store_blob(data, sha256hex=sha)
    store.register_source_file(file_name, staged, sha, keep_alive=True)


async def inputs_from_job_request(
    body: CreateJobRequest,
    store: FileStore,
    *,
    allow_local_source: bool,
    max_inline_bytes: int,
) -> list[TaskFileInput]:
    """jobs 文件清单 → 任务清单；来源字节固化进 blob 存储并带 sha256sum。"""
    inputs: list[TaskFileInput] = []
    for index, entry in enumerate(body.files):
        page_range = normalize_page_range_input(entry.page_range) if entry.page_range else ""
        data, url, file_name = await _bytes_for_source(
            entry.source,
            store,
            allow_local_source=allow_local_source,
            max_inline_bytes=max_inline_bytes,
        )
        payload: dict[str, Any] = {"file_name": file_name, "page_range": page_range}
        if url is not None:
            # fork 的 UrlSource 只有地址；大小与摘要由上游 Tasks 的语义留空，
            # 由执行阶段在实际拉取后确定。
            payload["url"] = url
        else:
            assert data is not None  # 非 url 来源已在上面取到字节
            sha = hashlib.sha256(data).hexdigest()
            # 接单阶段把来源固化成 blob + 一个输入文件视图：Tasks 的内容去重
            # (find_upload → pin_cached_blob) 要求 Files 里有对应记录，命中后文件直接
            # 进 pending，不会走 waiting-file。可见后果：inline / local 来源现在会像
            # 上传输入一样出现在 Files 里，这是翻转要显式承认的行为变化。
            await run_sync(_materialize_source, store, file_name, data, sha)
            payload["bytes"] = len(data)
            payload["sha256sum"] = sha
        inputs.append(TaskFileInput.model_validate(payload))
    return inputs


def translate_from_options(options: UploadTaskOptions) -> TranslateRequest | None:
    """任务选项里的语言对 → parser 侧翻译请求；任一为空即不翻译。"""
    if options.translate_lang_in is None and options.translate_lang_out is None:
        return None
    return TranslateRequest(
        lang_in=options.translate_lang_in or "auto",
        lang_out=options.translate_lang_out or "zh",
    )


__all__ = [
    "JOBS_FORMAT_TO_ARTIFACT_SLOT",
    "JOBS_FORMAT_TO_TASK_FORMAT",
    "inputs_from_job_request",
    "options_from_job_request",
    "split_output_formats",
    "translate_from_options",
]
