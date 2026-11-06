"""Tasks 执行内核在 fork 树内的行为钉（ADR-0041 P1）。

内核目前**未接任何路由**（``create_app`` 不挂 ``/v1/tasks``），这里只钉三件事：

1. 内核能跑完一个真实文件并发布结果产物；
2. fork 专属产物（jobs 词汇的输出格式）落在同一次执行里，由 ``collect_outputs`` 写入；
3. 页级进度按 ADR-0041 D1-a 写进 ``TaskProgress.pages``，供 tasks 详情与 jobs 投影共用。

两条用例都不加载模型：tier=flash + ocr_mode=txt 走原生文本通道。
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest
from docvortex.schema import BlockType, DocumentMetadata, MiddleJson, PageInfo, Producer, TextBlock, TextSpan
from pypdf import PdfWriter

import mineru.parser.api_server as api_server
from mineru.integrations.docvortex import build_metadata
from mineru.parser import ParseResult
from mineru.parser.api_server import CreateUploadRequest, ExecutionStore, FileStore, _ExecutionRequest


def _text_pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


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


def _input_file(tmp_path: Path, data: bytes) -> tuple[FileStore, str]:
    store = FileStore(tmp_path / "files")
    upload = store.create_upload(
        CreateUploadRequest(filename="demo.pdf", bytes=len(data), mime_type="application/pdf"),
        base_url="",
    )
    store.store_upload_data(upload.id, data)
    completed = store.complete_upload(upload.id, None)
    return store, completed.file.id


def _request(store: FileStore, file_id: str, data: bytes, **overrides: Any) -> _ExecutionRequest:
    payload: dict[str, Any] = {
        "source": {"type": "file_id", "file_id": file_id},
        "file_id": store.reserve_file_id(),
        "file_name": "demo.pdf",
        "bytes": len(data),
        "sha256sum": None,
        "tier": "flash",
        "ocr_mode": "txt",
        "output_formats": ["default"],
    }
    payload.update(overrides)
    return _ExecutionRequest.model_validate(payload)


def test_kernel_completes_one_file_and_publishes_result(tmp_path: Path) -> None:
    data = _text_pdf()
    store, file_id = _input_file(tmp_path, data)
    exec_store = ExecutionStore(concurrency=1)
    rec = exec_store.create(_request(store, file_id, data), store)

    asyncio.run(api_server._run_execution(rec, store, image_analysis=True))

    assert rec.status == "completed", rec.error
    assert rec.result_file_id is not None
    assert rec.parse is not None and rec.parse.parser_version == api_server.__version__
    assert rec.error is None


def test_kernel_writes_jobs_vocabulary_artifacts(tmp_path: Path) -> None:
    data = _text_pdf()
    store, file_id = _input_file(tmp_path, data)
    exec_store = ExecutionStore(concurrency=1)
    request = _request(store, file_id, data, artifact_formats=["markdown", "middle_json"])
    rec = exec_store.create(request, store)

    asyncio.run(api_server._run_execution(rec, store, image_analysis=True))

    assert rec.status == "completed", rec.error
    assert rec.output_files is not None
    # 空白 PDF 的原生文本抽取结果为空，markdown 字节数可以为 0，但引用必须成立。
    assert rec.output_files.markdown is not None
    assert rec.output_files.middle_json is not None and rec.output_files.middle_json.bytes > 0
    # 未请求的槽位保持为空，投影层不必再做条件判断。
    assert rec.output_files.zip is None
    assert rec.output_files.layout_pdf_translated is None


def test_kernel_records_page_progress_in_task_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """页级进度写进 TaskProgress.pages（ADR-0041 D1-a）。"""

    async def fake_parse_async(_path: str, **kwargs: Any) -> ParseResult:
        callback = kwargs.get("progress_callback")
        assert callback is not None, "内核必须把页级进度回调接到解析入口"
        callback(7, 13, "ocr")
        return ParseResult(middle_json=_middle_json())

    monkeypatch.setattr(api_server, "parse_async", fake_parse_async)

    data = _text_pdf()
    store, file_id = _input_file(tmp_path, data)
    exec_store = ExecutionStore(concurrency=1)
    rec = exec_store.create(_request(store, file_id, data), store)

    asyncio.run(api_server._run_execution(rec, store, image_analysis=True))

    assert rec.progress is not None
    assert rec.progress.total == 1
    assert rec.progress.pages is not None
    assert (rec.progress.pages.current_page, rec.progress.pages.total_pages) == (7, 13)
    assert rec.progress.pages.stage == "ocr"


def test_kernel_error_detail_carries_fork_error_type() -> None:
    """fork 的 jobs 契约要求错误信封有 type；内核构造点补齐它。"""
    detail = api_server._kernel_error_detail(ValueError("boom"))
    assert detail.type == "engine_error"
    assert detail.code == "parse_failed"

    mineru_error = api_server.MineruError("invalid_request", "bad input", "translate")
    detail = api_server._kernel_error_detail(mineru_error)
    assert detail.type == mineru_error.type
    assert detail.param == "translate"
