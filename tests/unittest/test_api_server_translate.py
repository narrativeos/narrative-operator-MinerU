"""fork 扩展：翻译参数贯穿 parse job 流程，输出基于译文（含译文版面 layout.pdf）。"""

import asyncio
import io
from pathlib import Path

import pytest
from docvortex.schema import BlockType, DocumentMetadata, MiddleJson, PageInfo, Producer, TextBlock, TextSpan
from pypdf import PdfReader, PdfWriter

import mineru.parser.api_server as api_server
from mineru.integrations.docvortex import build_metadata
from mineru.parser import ParseResult
from mineru.parser.api_server import CreateJobRequest, FileStore, TranslateRequest


def _two_page_pdf() -> bytes:
    """构造 2 页空白 PDF，供译文版面渲染消费。"""
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _middle_json_with_text(text: str) -> MiddleJson:
    """每页一个带 bbox 的 text block，内容统一为 ``text``。"""
    pages = [
        PageInfo(
            page_idx=idx,
            blocks=[
                TextBlock(
                    type=BlockType.TEXT,
                    index=0,
                    bbox=(0.1, 0.1, 0.5, 0.3),
                    content=[TextSpan(type="text", content=text)],
                )
            ],
        )
        for idx in range(2)
    ]
    return MiddleJson(
        pages=pages,
        is_full_document=True,
        metadata=DocumentMetadata(file_suffix="pdf", producer=Producer(name="mineru", version="test")),
        extensions=build_metadata(effort="medium", parse_mode="txt"),
    )


def test_create_job_request_accepts_translate() -> None:
    """CreateJobRequest 接受 translate 参数，缺省为 None。"""
    req = CreateJobRequest.model_validate(
        {
            "files": [{"source": {"type": "local", "path": "demo.pdf"}}],
            "tier": "standard",
            "translate": {"lang_in": "en", "lang_out": "zh"},
        }
    )
    assert req.translate is not None
    assert req.translate.lang_in == "en"
    assert req.translate.lang_out == "zh"

    req_default = CreateJobRequest.model_validate(
        {
            "files": [{"source": {"type": "local", "path": "demo.pdf"}}],
            "tier": "standard",
        }
    )
    assert req_default.translate is None


def test_job_record_persists_translate(tmp_path: Path) -> None:
    """_JobRecord 序列化/反序列化保留 translate 请求。"""
    req = CreateJobRequest.model_validate(
        {
            "files": [{"source": {"type": "local", "path": "demo.pdf"}}],
            "tier": "standard",
            "translate": {"lang_in": "en", "lang_out": "zh"},
        }
    )
    file_store = FileStore(tmp_path / "api-files")
    rec = api_server.JobStore().create(req, file_store)
    assert rec.translate is not None
    assert rec.translate.lang_out == "zh"

    d = rec.to_dict()
    assert d["translate"] == {"lang_in": "en", "lang_out": "zh"}
    restored = api_server._JobRecord.from_dict(d)
    assert restored.translate is not None
    assert restored.translate.lang_out == "zh"


def test_run_job_translates_and_renders_layout_pdf(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """请求翻译时，文本输出基于译文，layout.pdf 为译文版面。"""
    pdf_bytes = _two_page_pdf()
    source = tmp_path / "demo.pdf"
    source.write_bytes(pdf_bytes)

    english = _middle_json_with_text("Hello world")
    chinese = _middle_json_with_text("你好世界")

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return ParseResult(middle_json=english)

    async def fake_translate(result: ParseResult, translate: TranslateRequest) -> ParseResult:
        assert translate.lang_out == "zh"
        return ParseResult(middle_json=chinese)

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    monkeypatch.setattr("mineru.parser.api_server._translate_parse_result", fake_translate)

    file_store = FileStore(tmp_path / "api-files")
    request = CreateJobRequest.model_validate(
        {
            "files": [{"source": {"type": "local", "path": str(source)}}],
            "tier": "standard",
            "output_formats": ["markdown", "middle_json", "layout_pdf"],
            "translate": {"lang_in": "en", "lang_out": "zh"},
        }
    )
    rec = api_server.JobStore().create(request, file_store)

    asyncio.run(
        api_server._run_job(
            rec,
            request,
            file_store,
            image_analysis=True,
            allow_local_source=True,
        )
    )

    fr = rec.files[0]
    assert fr.status == "completed"
    assert fr.output_files is not None

    # markdown 基于译文
    assert fr.output_files.markdown is not None
    md_text = file_store.read_file_data(fr.output_files.markdown.file_id).decode("utf-8")
    assert "你好世界" in md_text
    assert "Hello world" not in md_text

    # middle_json 基于译文
    assert fr.output_files.middle_json is not None
    mj_text = file_store.read_file_data(fr.output_files.middle_json.file_id).decode("utf-8")
    assert "你好世界" in mj_text

    # layout.pdf 为原文版面（在原始 PDF 上绘制版面框标注）
    assert fr.output_files.layout_pdf is not None
    lp_bytes = file_store.read_file_data(fr.output_files.layout_pdf.file_id)
    lp_reader = PdfReader(io.BytesIO(lp_bytes))
    assert len(lp_reader.pages) == 2

    # layout_translated.pdf 为译文版面（完整渲染译文内容）
    assert fr.output_files.layout_pdf_translated is not None
    lpt_bytes = file_store.read_file_data(fr.output_files.layout_pdf_translated.file_id)
    lpt_text = PdfReader(io.BytesIO(lpt_bytes)).pages[0].extract_text() or ""
    assert "你好世界" in lpt_text


def test_run_job_without_translate_keeps_original(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """未请求翻译时，不调用翻译，layout.pdf 为原始版面框叠加。"""
    pdf_bytes = _two_page_pdf()
    source = tmp_path / "demo.pdf"
    source.write_bytes(pdf_bytes)

    english = _middle_json_with_text("Hello world")
    translated = False

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return ParseResult(middle_json=english)

    async def fake_translate(result: ParseResult, translate: TranslateRequest) -> ParseResult:
        nonlocal translated
        translated = True
        return ParseResult(middle_json=english)

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    monkeypatch.setattr("mineru.parser.api_server._translate_parse_result", fake_translate)

    file_store = FileStore(tmp_path / "api-files")
    request = CreateJobRequest.model_validate(
        {
            "files": [{"source": {"type": "local", "path": str(source)}}],
            "tier": "standard",
            "output_formats": ["markdown", "layout_pdf"],
        }
    )
    rec = api_server.JobStore().create(request, file_store)

    asyncio.run(
        api_server._run_job(
            rec,
            request,
            file_store,
            image_analysis=True,
            allow_local_source=True,
        )
    )

    assert translated is False
    fr = rec.files[0]
    assert fr.status == "completed"
    assert fr.output_files is not None
    assert fr.output_files.markdown is not None
    md_text = file_store.read_file_data(fr.output_files.markdown.file_id).decode("utf-8")
    assert "Hello world" in md_text
    assert fr.output_files.layout_pdf is not None
