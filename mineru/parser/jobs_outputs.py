# Copyright (c) Opendatalab. All rights reserved.
"""jobs 面的产物写入（fork 扩展）：把 ParseResult 落成 ``output_files``。

这块从 ``api_server`` 的 job 循环里搬出来，是为了让 ADR-0041 P1 换执行内核时不必再触碰
上游会整文件重写的地方；产物形状、失败降级和 fork 专属格式只在这一处定义。

失败语义保持原样：版面质量评分、版面 PDF 与 zip 之外的渲染失败只记告警，不影响解析产物。
渲染与评分能力通过 ``OutputDeps`` 注入，测试可以在 api-server 侧替换它们。
"""

from __future__ import annotations

import hashlib
import io
import logging
import pathlib
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from docvortex.assets import validate_image_sidecar_path

from ..utils.async_utils import run_sync
from .base import ParseResult
from .writer import DataWriter
from .jobs_contracts import OutputFileRef, OutputFiles
from .payload_bytes import json_utf8_bytes, text_utf8_bytes

logger = logging.getLogger("mineru.parser.jobs_outputs")


class OutputSink(Protocol):
    """产物落盘所需的最小存储接口，由 api-server 的 FileStore 满足。"""

    def store_blob(self, data: bytes, *, sha256hex: str) -> None: ...

    def create_file_for_output(self, filename: str, data: bytes, *, sha256hex: str | None = None) -> str: ...


class _ZipDataWriter(DataWriter):
    """把 ParseResult 的落盘动作写进内存 zip。"""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive

    def write(self, path: str, data: bytes) -> None:
        safe_path = validate_image_sidecar_path(path)
        self._archive.writestr(safe_path, data)

    def write_string(self, path: str, data: str) -> None:
        self.write(path, text_utf8_bytes(data))


def build_self_contained_zip_output(result: ParseResult) -> bytes:
    """构建自包含解析 zip，确保只请求 zip 时也能恢复 middle_json、图片和 model_output。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        result.save(_ZipDataWriter(zf))
    return buf.getvalue()


def render_layout_pdf_bytes(pdf_bytes: bytes, result: ParseResult, page_range: str) -> bytes:
    """fork 扩展：在原始完整 PDF 上绘制版面框，未解析页原样保留。

    ``page_range`` 为请求中的原始页范围（可含 rN）；解析结果页 idx 是重写后
    PDF 内的 0 基索引，这里构造 原始页 -> 解析页 的反向映射交给共享绘制能力。
    """
    from docvortex.document.pdf import PDFDocument
    from docvortex.visualization import render_layout_pdf

    from .page_range import parse_page_range

    with PDFDocument(pdf_bytes) as doc:
        page_count = doc.page_count
    selected = parse_page_range(page_range, page_count)
    sentinel = page_count  # 不匹配任何解析页 idx 的值，对应页原样保留
    page_indices = [sentinel] * page_count
    for parse_idx, original_idx in enumerate(selected):
        page_indices[original_idx] = parse_idx
    return render_layout_pdf(pdf_bytes, result.middle_json.pages, page_indices=page_indices)


def render_translated_layout_pdf_bytes(result: ParseResult) -> bytes:
    """fork 扩展：译文按原始版面渲染为 PDF（仅 PDF 输入）。

    先物化图片素材再渲染，使 asset_resolver 能解析外置图片引用；版面几何缺失时
    由共享渲染能力回退语义重排。
    """
    from docvortex.export import materialize_middle

    from ..render import PdfLayout, render_pdf

    materialized, assets = materialize_middle(result.middle_json)

    def asset_resolver(ref: str) -> bytes:
        return assets[ref]

    return render_pdf(materialized, asset_resolver=asset_resolver, layout=PdfLayout.AUTO)


def compute_layout_quality(result: ParseResult, book_name: str) -> dict[str, Any]:
    """计算解析结果的版面质量评分 (fork 扩展, 基于 scripts/layout_quality)。

    ``scripts/`` 位于仓库根目录 (mineru 包的上一级)。editable 安装或从仓库根
    运行时可直接导入; 非 editable 安装时按本文件位置兜底定位仓库根加入 sys.path。

    Raises:
        ValueError: 去噪后无有效正文页 (与 layout_quality 服务一致)。
    """
    try:
        from scripts.layout_quality.service import analyze_parse_result
    except ImportError:
        import sys

        repo_root = pathlib.Path(__file__).resolve().parents[2]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from scripts.layout_quality.service import analyze_parse_result
    return analyze_parse_result(result, book_name=book_name)


@dataclass(frozen=True)
class OutputDeps:
    """产物写入依赖：存储 + 可替换的渲染/评分能力。"""

    store: OutputSink
    render_layout_pdf: Callable[[bytes, ParseResult, str], bytes]
    render_translated_layout_pdf: Callable[[ParseResult], bytes]
    compute_layout_quality: Callable[[ParseResult, str], dict[str, Any]]
    build_zip: Callable[[ParseResult], bytes]


def _store_artifact(store: OutputSink, name: str, data: bytes) -> OutputFileRef:
    sha = hashlib.sha256(data).hexdigest()
    store.store_blob(data, sha256hex=sha)
    return OutputFileRef(file_id=store.create_file_for_output(name, data, sha256hex=sha), bytes=len(data))


async def collect_outputs(
    *,
    result: ParseResult,
    content_result: ParseResult,
    translate_requested: bool,
    output_formats: Sequence[str],
    name: str,
    job_id: str,
    source_bytes: bytes,
    suffix: str,
    page_range: str,
    deps: OutputDeps,
) -> OutputFiles:
    """按请求的输出格式落盘，返回 ``output_files``。

    ``result`` 是原始解析结果，``content_result`` 是内容基准（翻译时为译文）；两者不同时
    且请求了翻译，会额外落一份原文 markdown 供前端双列对照。
    """
    out_formats = set(output_formats)
    store = deps.store
    output_files = OutputFiles()

    if "markdown" in out_formats:
        md = await run_sync(content_result.markdown)
        output_files.markdown = _store_artifact(store, f"{name}.md", text_utf8_bytes(md or ""))
        if translate_requested:
            orig_md = await run_sync(result.markdown)
            output_files.markdown_source = _store_artifact(store, f"{name}.source.md", text_utf8_bytes(orig_md or ""))

    if "middle_json" in out_formats:
        output_files.middle_json = _store_artifact(
            store, f"{name}.middle.json", json_utf8_bytes(content_result.to_dict(skip_defaults=True))
        )

    if "structured_content" in out_formats:
        cl2 = json_utf8_bytes(await run_sync(content_result.structured_content))
        output_files.structured_content = _store_artifact(store, f"{name}.structured_content.json", cl2)

    # layout_quality (fork 扩展): 从内存 ParseResult 计算版面质量评分。
    # 评分失败 (如去噪后无有效正文页) 不影响解析产物, 仅记录告警。
    if "layout_quality" in out_formats:
        try:
            lq = await run_sync(deps.compute_layout_quality, result, name)
            output_files.layout_quality = _store_artifact(store, f"{name}.layout_quality.json", json_utf8_bytes(lq))
        except Exception:
            logger.warning(
                "Layout quality scoring failed for job_id=%s file=%r; parse output is unaffected",
                job_id,
                name,
                exc_info=True,
            )

    # layout_pdf (fork 扩展): 仅 PDF 输入。始终在原始完整 PDF 上绘制版面框，
    # 翻译时额外输出译文按原始版面渲染的 PDF。渲染失败不影响解析产物, 仅记录告警。
    if "layout_pdf" in out_formats and suffix.lstrip(".").lower() == "pdf":
        try:
            lp_bytes = await run_sync(deps.render_layout_pdf, source_bytes, result, page_range)
            output_files.layout_pdf = _store_artifact(store, f"{name}.layout.pdf", lp_bytes)
        except Exception:
            logger.warning(
                "Layout PDF rendering failed for job_id=%s file=%r; parse output is unaffected",
                job_id,
                name,
                exc_info=True,
            )
        if translate_requested:
            try:
                lpt_bytes = await run_sync(deps.render_translated_layout_pdf, content_result)
                output_files.layout_pdf_translated = _store_artifact(store, f"{name}.layout_translated.pdf", lpt_bytes)
            except Exception:
                logger.warning(
                    "Translated layout PDF rendering failed for job_id=%s file=%r; parse output is unaffected",
                    job_id,
                    name,
                    exc_info=True,
                )

    if "zip" in out_formats:
        zip_bytes = await run_sync(deps.build_zip, content_result)
        output_files.zip = _store_artifact(store, f"{name}.zip", zip_bytes)

    return output_files


__all__ = [
    "OutputDeps",
    "OutputSink",
    "build_self_contained_zip_output",
    "collect_outputs",
    "compute_layout_quality",
    "render_layout_pdf_bytes",
    "render_translated_layout_pdf_bytes",
]
