# Copyright (c) Opendatalab. All rights reserved.
"""flash 原生 txt 路径的丢页护栏。

`parse_mode="auto"` 对整个文档分类一次，混排文档会被判成 txt；此时 flash 走 DocVortex 原生模型，
**不加载 OCR 模型**（ADR-0041），于是没有任何文本层的整页位图会输出为空——不是识别差，是一个字都没有。
实测《山东年鉴2019》前 70 页：41 个扫描页合计 0 字，同一批页 `ocr_mode="ocr"` 得到 14,667 字。

本模块只做一件事：在**混排**文档上把这种整页丢字变成一条可行动的告警，点名页码并给出正确设置。
整本都是照片的文档不会被告警（那里本来就没字）。按页决定模式需要先决定模型加载与 doclib 缓存键，
见 docs/next/backlog.md D-21。
"""

from __future__ import annotations

from typing import Any

from loguru import logger

# 图片块面积占页面比例的下限：低于它更可能是插图而不是整页扫描。
_RASTER_PAGE_COVERAGE = 0.5
# 视觉类 block 类型；它们自带的文字（图注等）不算「这一页有正文」。
_VISUAL_BLOCK_TYPES = frozenset({"image", "image_block", "table", "table_block"})


def _block_type(block: dict[str, Any]) -> str:
    """block 类型可能是字符串，也可能是 BlockType 枚举。"""
    value = block.get("type")
    return str(getattr(value, "value", value)).lower()


def _block_text(block: dict[str, Any]) -> str:
    """取出一个 block 里的文本，用于判断这一页到底有没有字。

    形态不做假设：原生路径把文字直接放在 ``content``，其它路径放在 ``lines[*].spans[*].content``，
    所以这里递归收集所有 ``content`` 字符串，避免因为结构差异把有字的页当成空页。
    """
    chunks: list[str] = []

    def walk(node: object) -> None:
        """递归收集 content 里的文本，不假设嵌套层数。"""
        if isinstance(node, str):
            chunks.append(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key == "content":
                    walk(value)
                elif key in ("lines", "spans", "content"):
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    for key in ("content", "lines", "spans"):
        walk(block.get(key))
    return "".join(chunks).strip()


def _bbox_area(bbox: Any) -> float:
    """按归一化 bbox 算面积；非法 bbox 记 0。"""
    if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
        return 0.0
    width = float(bbox[2]) - float(bbox[0])
    height = float(bbox[3]) - float(bbox[1])
    return max(0.0, width) * max(0.0, height)


def find_empty_raster_pages(model_list: list[list[dict[str, Any]]]) -> list[int]:
    """返回「没有任何文本、且位图覆盖大半页」的页号（文档绝对页索引）。

    判定只看产出结构，不重新渲染：整页位图的扫描页在原生 txt 路径下必然既无 span 也无文本层。
    """
    empty: list[int] = []
    for page_idx, page_blocks in enumerate(model_list):
        text_chars = 0
        raster_coverage = 0.0
        for block in page_blocks or []:
            if not isinstance(block, dict):
                continue
            if _block_type(block) in _VISUAL_BLOCK_TYPES:
                raster_coverage += _bbox_area(block.get("bbox"))
            else:
                text_chars += len(_block_text(block))
        if text_chars == 0 and raster_coverage >= _RASTER_PAGE_COVERAGE:
            empty.append(page_idx)
    return empty


def warn_empty_raster_pages(
    model_list: list[list[dict[str, Any]]], *, where: str = "pdf", fallback_planned: bool = False
) -> list[int]:
    """对「整页位图但原生 txt 分支一个字都没出」的页记一条日志，返回这些页号。

    只在**混排**文档上记：整个文档没有任何文本时不记——整本画页/相册本来就没字可识，在那些
    文档上记只是噪声。`fallback_planned` 为真时是按信息记（这些页已经改走 OCR），否则是提醒用户设
    `ocr_mode` 的告警。措辞保持条件式：结构上区分不了「该有字的扫描页」与「就是照片的页」。
    """
    empty = find_empty_raster_pages(model_list)
    if not empty:
        return empty
    produced_text_pages = sum(
        1
        for page_blocks in model_list
        for block in page_blocks or []
        if isinstance(block, dict) and _block_type(block) not in _VISUAL_BLOCK_TYPES and _block_text(block)
    )
    if produced_text_pages == 0:
        return empty
    preview = ", ".join(str(index + 1) for index in empty[:12])
    more = f" 等 {len(empty)} 页" if len(empty) > 12 else ""
    if fallback_planned:
        logger.info(
            f"这些页没有文字层，已按页改走 OCR 分支（ADR-0042）: {where} 的页 {preview}{more}。"
            f"它们是整本被判成 txt 后原生分支识不出的那部分；要关掉按页回退请显式写 ocr_mode=txt。"
        )
        return empty
    logger.warning(
        f"原生 txt 路径这些页无文本: {where} 的页 {preview}{more} 既无文本层也无 OCR 产出。"
        f"本文档被按整本分类成 txt，而 flash 的原生 txt 不加载 OCR 模型（ADR-0041）。"
        f"若这些页本应有文字，请用 ocr_mode=ocr（CLI --ocr-mode、SDK 与 HTTP 均有此字段）；"
        f"若它们就是照片页，忽略本条。"
    )
    return empty


__all__ = ["find_empty_raster_pages", "warn_empty_raster_pages"]
