# Copyright (c) Opendatalab. All rights reserved.
"""PDF 分析的文档级生命周期与领域阶段编排。"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from docvortex.document.pdf import PDFDocument
from loguru import logger

from ....utils.timing import stage_timer

from ....config import VlmConfig
from ....model.runtime.execution import acquire_document, release_document
from ....model.runtime.ownership import runtime_document_scope
from ....utils.async_utils import run_sync
from ....model.vlm.contracts import VlmPredictor
from ....model.runtime.memory import clean_memory, trim_process_heap
from ....model.vlm.client import get_vlm_predictor
from ..contracts import AnalysisResult, AnalyzeEffort, PageProgressCallback, ParseMode, ResolvedParseMode
from .normalization import _normalize_pdf_model_list
from .window import aio_process_pdf_windows, process_pdf_windows

if TYPE_CHECKING:
    from ....model.runtime.hybrid import HybridLocalModelContext
    from .rectify import RectifiedGeometry


_SUPPORTED_PDF_EFFORTS = {"flash", "medium", "high", "xhigh"}


@dataclass
class _PDFAnalysis:
    """显式持有准备阶段部分完成时的资源，保证取消和初始化错误也能清理。"""

    document: PDFDocument | None = None
    hybrid_model: HybridLocalModelContext | None = None
    predictor: VlmPredictor | None = None
    parse_mode: ResolvedParseMode = "txt"
    flash_txt_mode: bool = False
    # fork 扩展（ADR-0042）：页级原始事实与按页回退计划。ocr_page_indices 只在 flash + auto
    # 且存在整页位图无文字层的页时非空——显式 txt/ocr 不静默改用户选定的分支。
    page_facts: dict[str, dict[str, Any]] | None = None
    ocr_page_indices: tuple[int, ...] = ()


def _prepare_analysis(
    state: _PDFAnalysis,
    file_bytes: bytes,
    effort: AnalyzeEffort,
    parse_mode: ParseMode,
    vlm_config: VlmConfig | None,
) -> None:
    """创建 PDF、解析模式和模型，所有阶段共享同一文档级资源状态。"""
    import os

    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    if effort not in _SUPPORTED_PDF_EFFORTS:
        raise ValueError(f"Unsupported analyze effort: {effort}")
    state.document = PDFDocument(file_bytes)
    requested_auto = parse_mode == "auto"
    if parse_mode == "auto":
        parse_mode = state.document.classify()
    if parse_mode not in ["txt", "ocr"]:
        raise ValueError(f"parse_mode {parse_mode} is not supported")
    state.parse_mode = cast(ResolvedParseMode, parse_mode)
    state.flash_txt_mode = effort == "flash" and state.parse_mode == "txt"
    if not state.flash_txt_mode:
        from ....model.runtime.hybrid import HybridLocalModelContextSingleton

        state.hybrid_model = HybridLocalModelContextSingleton().get_model()
        acquire_document(state.hybrid_model.device)
        if effort in {"high", "xhigh"}:
            state.predictor, _backend = get_vlm_predictor(vlm_config)

    # fork 扩展（ADR-0042）：auto 的解析分支按页定，而不是整本定一次。classify() 是采样式的，
    # 混排文档可能被整本判成 txt；flash 的原生 txt 不加载 OCR 模型，扫描段会一个字都不出；
    # high/xhigh 的 txt 分支不仅读不了扫描页，还因为逐行公式切片识别贵得多（实测同一段页 30.9s vs
    # 7.8s）。因此这里逐页定分支：整页位图且无文字层的页走 ocr，其余页保持原分支。
    from .page_facts import collect_page_facts, pages_needing_ocr

    state.page_facts = collect_page_facts(state.document, parse_mode=state.parse_mode) or None
    if not requested_auto or not state.page_facts:
        return
    ocr_pages = pages_needing_ocr(state.page_facts)
    if not ocr_pages:
        return
    state.ocr_page_indices = tuple(ocr_pages)
    if state.flash_txt_mode:
        # 只有确实需要回退时才建本地模型上下文；det/rec 会话仍在首次推理时才真正加载。
        from ....model.runtime.hybrid import HybridLocalModelContextSingleton

        state.hybrid_model = HybridLocalModelContextSingleton().get_model()
        acquire_document(state.hybrid_model.device)


def _close_analysis(state: _PDFAnalysis) -> None:
    """先释放文档，最后一份相关文档退出后再回收共享设备缓存。"""
    try:
        if state.document is not None:
            state.document.close()
    finally:
        try:
            if state.hybrid_model is not None:
                release_document(state.hybrid_model.device, clean_memory)
        finally:
            trim_process_heap()


def analyze_pdf(
    file_bytes: bytes,
    effort: AnalyzeEffort = "high",
    parse_mode: ParseMode = "auto",
    image_analysis: bool = True,
    vlm_config: VlmConfig | None = None,
    progress_callback: PageProgressCallback | None = None,
) -> AnalysisResult:
    """使用共享资源生命周期与同步窗口编排生产 PDF 模型结果。"""
    with runtime_document_scope():
        state = _PDFAnalysis()
        try:
            with stage_timer("pdf.prepare"):
                _prepare_analysis(state, file_bytes, effort, parse_mode, vlm_config)
            rectified_pages: dict[int, RectifiedGeometry] = {}
            infer_started_at = time.perf_counter()
            model_list = process_pdf_windows(
                file_bytes,
                state.document,
                effort=effort,
                parse_mode=state.parse_mode,
                image_analysis=image_analysis,
                flash_txt_mode=state.flash_txt_mode,
                hybrid_model=state.hybrid_model,
                vlm_predictor=state.predictor,
                ocr_page_indices=state.ocr_page_indices,
                progress_callback=progress_callback,
                rectified_pages=rectified_pages,
            )
            result = _build_pdf_analysis_result(state, model_list, effort, infer_started_at, rectified_pages)
        finally:
            with stage_timer("pdf.cleanup"):
                _close_analysis(state)
        return result


async def aio_analyze_pdf(
    file_bytes: bytes,
    effort: AnalyzeEffort = "high",
    parse_mode: ParseMode = "auto",
    image_analysis: bool = True,
    vlm_config: VlmConfig | None = None,
    progress_callback: PageProgressCallback | None = None,
) -> AnalysisResult:
    """原生异步调度 VLM；同步准备、回填与清理使用取消安全的线程边界。"""
    with runtime_document_scope():
        state = _PDFAnalysis()
        try:
            await run_sync(_prepare_analysis, state, file_bytes, effort, parse_mode, vlm_config)
            if state.document is None or state.hybrid_model is None or state.predictor is None:
                raise ValueError("Native async PDF analysis requires a high/xhigh VLM pipeline")
            rectified_pages: dict[int, RectifiedGeometry] = {}
            infer_started_at = time.perf_counter()
            model_list = await aio_process_pdf_windows(
                file_bytes,
                state.document,
                effort=effort,
                parse_mode=state.parse_mode,
                image_analysis=image_analysis,
                hybrid_model=state.hybrid_model,
                vlm_predictor=state.predictor,
                ocr_page_indices=state.ocr_page_indices,
                progress_callback=progress_callback,
                rectified_pages=rectified_pages,
            )
            result = await run_sync(_build_pdf_analysis_result, state, model_list, effort, infer_started_at, rectified_pages)
        finally:
            await run_sync(_close_analysis, state)
        return result


def _build_pdf_analysis_result(
    state: _PDFAnalysis,
    model_list: list,
    effort: AnalyzeEffort,
    started_at: float,
    rectified_pages: dict[int, RectifiedGeometry] | None = None,
) -> AnalysisResult:
    """规范化模型结果，并在关闭现有 PDF 之前汇集各档位页面几何与裁图方向。"""
    from docvortex.document.pdf.layout import attach_layout_image_rotations, extract_layout_geometry, remap_layout_geometry
    from docvortex.document.pdf.typography import extract_typography

    from .text.inline_images import INLINE_IMAGE_GROUP

    assert state.document is not None
    # 规范化会删除 angle 并过滤无效块，先按对象保存裁图方向，再按最终索引登记。
    angles = {id(block): block.get("angle", 0) for page in model_list for block in page}
    _normalize_pdf_model_list(model_list)
    # 过滤空块后才有稳定的页内索引。定位依据不进入公开的 ModelJson。
    inline_images = {
        (page_pos, index): block.pop(INLINE_IMAGE_GROUP)
        for page_pos, page in enumerate(model_list)
        for index, block in enumerate(page)
        if INLINE_IMAGE_GROUP in block
    }
    elapsed = time.perf_counter() - started_at
    with stage_timer("pdf.geometry"):
        geometry, diagnostics = extract_layout_geometry(state.document, None)
        if rectified_pages:
            for page in geometry["pages"]:
                rectified = rectified_pages.get(page["page_idx"])
                size = rectified.logical_page_size if rectified is not None else None
                if size is not None and all(math.isfinite(value) and value > 0 for value in size):
                    page["width_pt"] = float(size[0])
                    page["height_pt"] = float(size[1])
            geometry = remap_layout_geometry(geometry, None)
    rotation_pages = [[{**block, "angle": angles.get(id(block), 0)} for block in page] for page in model_list]
    attach_layout_image_rotations(geometry, rotation_pages, None)
    for diagnostic in diagnostics:
        logger.warning("{}: {}", diagnostic.code, diagnostic.message)
    transforms = {str(idx): page.to_source for idx, page in (rectified_pages or {}).items()}
    # 排版六件套：与几何同一挂接点取走（ADR D3.4）；单页失败已在 DocVortex 侧降级为诊断，
    # 无文本层 run 时不落空载荷（ADR D2/D4）。
    with stage_timer("pdf.typography"):
        typography, typography_diagnostics = extract_typography(state.document, None)
    for diagnostic in typography_diagnostics:
        logger.warning("{}: {}", diagnostic.code, diagnostic.message)
    # fork 扩展：趁文档还开着把页级原始事实取走（尺寸、文字层字符数、点阵图覆盖）。
    # 准备阶段已经为按页回退收过的，这里直接复用，不重复读页。
    from .page_facts import collect_page_facts, with_page_modes

    if state.page_facts is None:
        page_facts = collect_page_facts(state.document, parse_mode=state.parse_mode) or None
    else:
        page_facts = with_page_modes(state.page_facts, {index: "ocr" for index in state.ocr_page_indices}) or None
    return AnalysisResult(
        model_list, effort, state.parse_mode, elapsed, geometry,
        inline_images=inline_images, source_transforms=transforms,
        page_facts=page_facts, typography=typography["pages"] and typography or None,
    )


__all__ = ["analyze_pdf", "aio_analyze_pdf"]
