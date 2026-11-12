"""fork 扩展：翻译参数贯穿 parse job 流程，输出基于译文（含译文版面 layout.pdf）。"""

import io
from pathlib import Path

import pytest
from docvortex.schema import BlockType, DocumentMetadata, MiddleJson, PageInfo, Producer, TextBlock, TextSpan
from pypdf import PdfReader, PdfWriter

import mineru.parser.api_server as api_server
from mineru.integrations.docvortex import build_metadata
from mineru.parser import ParseResult
from mineru.parser.api_server import CreateJobRequest, TranslateRequest


def _app(tmp_path: Path) -> object:
    """翻转后的 jobs 走 HTTP：Tasks 内核 + journal，解析与翻译都被桩替换。"""
    from unittest import mock

    from starlette.testclient import TestClient

    with mock.patch.object(api_server, "_preflight_tier_dependencies", lambda *a, **k: None):
        app = api_server.create_app(
            upload_dir=str(tmp_path / "api"),
            tiers=("flash", "basic", "standard"),
            allow_local_source=True,
            job_db_path=str(tmp_path / "queue.db"),
        )
    return TestClient(app)


def _run_job_http(tmp_path: Path, payload: dict) -> tuple[object, dict, object]:
    """建任务并轮询到终态，返回 (client, job 详情, FileStore)。"""
    import time

    with _app(tmp_path) as client:
        created = client.post("/v1/parse/jobs", json=payload)
        assert created.status_code == 202, created.text
        job_id = created.json()["job_id"]
        for _ in range(600):
            state = client.get(f"/v1/parse/jobs/{job_id}").json()
            if state["status"] in {"completed", "failed", "partial", "canceled"}:
                break
            time.sleep(0.05)
        return client, state, client.app.state.file_store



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
    """镜像记录跨重启保留 jobs 侧字段；翻译语言对在任务选项上（ADR-0041 D1-a）。"""
    from mineru.parser import jobs_bridge
    from mineru.tasks.contracts import TaskFileInput, UploadTaskOptions
    from mineru.tasks.journal import TaskJournal
    from mineru.tasks.service import TaskRecord

    options = UploadTaskOptions.model_validate(
        {
            "tier": "standard",
            "output_formats": ["default"],
            "artifact_formats": ["layout_pdf"],
            "translate_lang_in": "en",
            "translate_lang_out": "zh",
        }
    )
    record = TaskRecord(
        id="job_t",
        backend=None,
        options=options,
        inputs=[TaskFileInput(file_name="demo.pdf", sha256sum="b" * 64, bytes=8)],
        directory=tmp_path,
        expires_at=0,
        file_states=[],
    )
    journal = TaskJournal(tmp_path / "queue.db")
    try:
        journal.reserve(record.id, options, record.inputs)
        journal.update(record)
        mirror = journal.get(record.id)
        assert mirror is not None
        assert mirror.payload["tier"] == "standard"
        assert mirror.payload["artifact_formats"] == ["layout_pdf"]
        assert mirror.payload["file_names"] == ["demo.pdf"]
    finally:
        journal.close()

    translation = jobs_bridge.translate_from_options(options)
    assert translation is not None and translation.lang_out == "zh"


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
    monkeypatch.setattr("mineru.parser.api_server.require_translate_credentials", lambda _t: None)

    client, state, file_store = _run_job_http(
        tmp_path,
        {
            "files": [{"source": {"type": "local", "path": str(source)}}],
            "tier": "standard",
            "output_formats": ["markdown", "middle_json", "layout_pdf"],
            "translate": {"lang_in": "en", "lang_out": "zh"},
        },
    )
    assert state["status"] == "completed", state
    fr = state["files"][0]
    assert fr["status"] == "completed", fr

    # markdown 基于译文
    assert fr["output_files"]["markdown"] is not None
    md_text = file_store.read_file_data(fr["output_files"]["markdown"]["file_id"]).decode("utf-8")
    assert "你好世界" in md_text
    assert "Hello world" not in md_text

    # middle_json 基于译文
    assert fr["output_files"]["middle_json"] is not None
    mj_text = file_store.read_file_data(fr["output_files"]["middle_json"]["file_id"]).decode("utf-8")
    assert "你好世界" in mj_text

    # layout.pdf 为原文版面（在原始 PDF 上绘制版面框标注）
    assert fr["output_files"]["layout_pdf"] is not None
    lp_bytes = file_store.read_file_data(fr["output_files"]["layout_pdf"]["file_id"])
    lp_reader = PdfReader(io.BytesIO(lp_bytes))
    assert len(lp_reader.pages) == 2

    # layout_translated.pdf 为译文版面（完整渲染译文内容）
    assert fr["output_files"]["layout_pdf_translated"] is not None
    lpt_bytes = file_store.read_file_data(fr["output_files"]["layout_pdf_translated"]["file_id"])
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

    client, state, file_store = _run_job_http(
        tmp_path,
        {
            "files": [{"source": {"type": "local", "path": str(source)}}],
            "tier": "standard",
            "output_formats": ["markdown", "layout_pdf"],
        },
    )
    assert translated is False
    assert state["status"] == "completed", state
    fr = state["files"][0]
    assert fr["status"] == "completed", fr
    assert fr["output_files"]["markdown"] is not None
    md_text = file_store.read_file_data(fr["output_files"]["markdown"]["file_id"]).decode("utf-8")
    assert "Hello world" in md_text
    assert fr["output_files"]["layout_pdf"] is not None
