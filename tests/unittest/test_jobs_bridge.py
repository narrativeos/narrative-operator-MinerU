"""jobs → Tasks 接单载荷的映射钉（ADR-0041 P1 翻转的写方向）。

模块尚未接进路由：这一层先被测试锁住，翻转那一刀才只剩路由装配。所有映射都是静态表，
断言只看结果形状，不依赖内部实现。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from pathlib import Path
from typing import Any

import pytest
from mineru.parser.api_server import ApiServerError, CreateJobRequest, CreateUploadRequest, FileStore

from mineru.parser import jobs_bridge, jobs_projection

PDF = b"%PDF-1.7\n%fake-bytes\n%%EOF\n"


def _request_payload(files: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"files": files, "tier": "standard", "output_formats": ["markdown"]}
    payload.update(overrides)
    return payload


def _error_code(call: Any) -> tuple[int | None, str | None]:
    try:
        call()
    except ApiServerError as exc:
        return exc.status_code, exc.error.code
    raise AssertionError("期望抛出 ApiServerError")


# ── 输出格式拆分 ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("formats", "task_formats", "artifacts"),
    [
        (["markdown"], ["default"], []),
        (["markdown", "middle_json"], ["default"], ["middle_json"]),
        (["html", "latex", "docx"], ["html", "latex", "docx"], []),
        (["middle_json", "zip"], ["default"], ["middle_json", "zip"]),
        (["layout_pdf", "structured_content"], ["default"], ["layout_pdf", "structured_content"]),
    ],
)
def test_split_output_formats(formats: list[str], task_formats: list[str], artifacts: list[str]) -> None:
    assert jobs_bridge.split_output_formats(formats) == (task_formats, artifacts)


def test_unknown_output_format_is_rejected_before_submit() -> None:
    assert _error_code(lambda: jobs_bridge.split_output_formats(["markdown", "ppt"])) == (400, "unsupported_output_format")


def test_output_format_round_trip_back_to_jobs_vocabulary() -> None:
    """接单时要求的 jobs 词汇，必须能从任务选项原样投影回来。"""
    formats = ["markdown", "middle_json", "zip", "layout_pdf"]
    options = jobs_bridge.options_from_job_request(
        CreateJobRequest.model_validate(_request_payload([{"source": _inline_source()}], output_formats=formats)),
        tier="standard",
    )
    assert jobs_projection.output_slots_from_options(options) == formats


# ── 任务级选项 ───────────────────────────────────────────────────────


def test_options_carry_tier_ocr_mode_and_translate() -> None:
    body = CreateJobRequest.model_validate(
        _request_payload(
            [{"source": _inline_source()}],
            ocr_mode="ocr",
            translate={"lang_in": "en", "lang_out": "ja"},
        )
    )
    options = jobs_bridge.options_from_job_request(body, tier="basic")
    assert options.tier == "basic"
    assert options.ocr_mode == "ocr"
    assert options.translate_lang_in == "en"
    assert options.translate_lang_out == "ja"
    translation = jobs_bridge.translate_from_options(options)
    assert translation is not None and (translation.lang_in, translation.lang_out) == ("en", "ja")


def test_no_translate_means_no_translation_request() -> None:
    body = CreateJobRequest.model_validate(_request_payload([{"source": _inline_source()}]))
    options = jobs_bridge.options_from_job_request(body, tier="standard")
    assert options.translate_lang_in is None
    assert jobs_bridge.translate_from_options(options) is None


def test_page_range_is_task_level_only_for_single_file() -> None:
    single = CreateJobRequest.model_validate(_request_payload([{"source": _inline_source(), "page_range": "1-5"}]))
    assert jobs_bridge.options_from_job_request(single, tier="flash").page_range == "1-5"
    multi = CreateJobRequest.model_validate(
        _request_payload(
            [
                {"source": _inline_source(), "page_range": "1-5"},
                {"source": {"type": "url", "url": "https://example.com/b.pdf"}, "page_range": "2"},
            ]
        )
    )
    # 已知语义差：上游 Tasks 的页范围在任务级，多文件任务留空。
    assert jobs_bridge.options_from_job_request(multi, tier="flash").page_range == ""


# ── 文件清单落地 ─────────────────────────────────────────────────────


def _inline_source(name: str = "demo1.pdf", data: bytes = PDF) -> dict[str, str]:
    return {"type": "inline", "name": name, "data": base64.b64encode(data).decode()}


def test_inline_source_is_fixed_into_blob_store_with_sha(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "files")
    body = CreateJobRequest.model_validate(_request_payload([{"source": _inline_source()}]))
    inputs = asyncio.run(jobs_bridge.inputs_from_job_request(body, store, allow_local_source=False, max_inline_bytes=1 << 20))
    assert len(inputs) == 1
    item = inputs[0]
    assert item.file_name == "demo1.pdf"
    assert item.bytes == len(PDF)
    assert item.sha256sum == hashlib.sha256(PDF).hexdigest()
    assert item.url is None
    # 字节已固化，TaskStore 的 find_upload 能命中同一份内容，因此不会进 waiting-file。
    assert store.pin_cached_blob(item.sha256sum or "") is not None


def test_file_id_source_reuses_existing_file_metadata(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "files")
    upload = store.create_upload(
        CreateUploadRequest(filename="in.pdf", bytes=len(PDF), mime_type="application/pdf"),
        base_url="",
    )
    store.store_upload_data(upload.id, PDF)
    registered = store.complete_upload(upload.id, None).file

    body = CreateJobRequest.model_validate(_request_payload([{"source": {"type": "file_id", "file_id": registered.id}}]))
    inputs = asyncio.run(jobs_bridge.inputs_from_job_request(body, store, allow_local_source=False, max_inline_bytes=1 << 20))
    assert inputs[0].file_name == "in.pdf"
    assert inputs[0].bytes == len(PDF)
    assert inputs[0].sha256sum == hashlib.sha256(PDF).hexdigest()


def test_url_source_stays_a_url(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "files")
    body = CreateJobRequest.model_validate(
        _request_payload([{"source": {"type": "url", "url": "https://example.com/a/b.pdf"}}])
    )
    inputs = asyncio.run(jobs_bridge.inputs_from_job_request(body, store, allow_local_source=False, max_inline_bytes=1 << 20))
    assert inputs[0].url == "https://example.com/a/b.pdf"
    assert inputs[0].file_name == "b.pdf"
    # 上游语义：URL 来源的大小与摘要留空，由执行阶段拉取后确定。
    assert inputs[0].bytes is None
    assert inputs[0].sha256sum is None


def test_local_source_requires_permission(tmp_path: Path) -> None:
    source_file = tmp_path / "local.pdf"
    source_file.write_bytes(PDF)
    store = FileStore(tmp_path / "files")
    body = CreateJobRequest.model_validate(_request_payload([{"source": {"type": "local", "path": str(source_file)}}]))

    denied = _error_code(
        lambda: asyncio.run(
            jobs_bridge.inputs_from_job_request(body, store, allow_local_source=False, max_inline_bytes=1 << 20)
        )
    )
    assert denied == (403, "local_source_disabled")

    inputs = asyncio.run(jobs_bridge.inputs_from_job_request(body, store, allow_local_source=True, max_inline_bytes=1 << 20))
    assert inputs[0].file_name == "local.pdf"
    assert inputs[0].sha256sum == hashlib.sha256(PDF).hexdigest()


def test_missing_local_source_is_not_found(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "files")
    body = CreateJobRequest.model_validate(_request_payload([{"source": {"type": "local", "path": str(tmp_path / "nope.pdf")}}]))
    assert _error_code(
        lambda: asyncio.run(
            jobs_bridge.inputs_from_job_request(body, store, allow_local_source=True, max_inline_bytes=1 << 20)
        )
    ) == (404, "file_not_found")


def test_inline_size_limit_is_enforced(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "files")
    body = CreateJobRequest.model_validate(_request_payload([{"source": _inline_source(data=PDF * 4)}]))
    assert _error_code(
        lambda: asyncio.run(jobs_bridge.inputs_from_job_request(body, store, allow_local_source=False, max_inline_bytes=8))
    ) == (413, "file_too_large")


def test_bad_base64_is_rejected(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "files")
    body = CreateJobRequest.model_validate(_request_payload([{"source": {"type": "inline", "name": "x.pdf", "data": "!!!!"}}]))
    code = _error_code(
        lambda: asyncio.run(jobs_bridge.inputs_from_job_request(body, store, allow_local_source=False, max_inline_bytes=1 << 20))
    )
    assert code[1] == "invalid_request"
