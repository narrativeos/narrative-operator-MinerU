# Copyright (c) Opendatalab. All rights reserved.
"""视觉素材生成的失败隔离：一处退化几何只影响那一个块，不打断整本解析。

DocVortex 0.6.16 起裁剪空/非法几何会抛 ``ValueError``（0.6.15 之前是静默跳过），于是整批调用会被
一个退化框毁掉整本文档。这里的策略是确定性的：先把几何退化的视觉块**临时摘出**，整批裁剪，再把它们
**原位放回**——块本身（表格正文、图注等）始终留在 model_list 里，只是没有配图，并留下事实性告警。

不猜测坐标、不伪造几何：只判断「能不能裁」，裁不了就不裁。
见 ``docs/next/backlog.md`` 的 D-16 与 ``docs/next/upstream-behavior-review.md``。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from loguru import logger

from .constants import MODEL_JSON_VISUAL_BLOCK_TYPES


def _brief(error: Exception) -> str:
    """压缩异常文本，避免告警里塞进整段 model_list。"""
    return " ".join(str(error).split())[:180]


def _is_visual(block: dict[str, Any]) -> bool:
    """判断块是否需要裁剪视觉素材。"""
    return block.get("type") in MODEL_JSON_VISUAL_BLOCK_TYPES or block.get("type") == "image_block"


def _is_croppable(block: dict[str, Any]) -> bool:
    """判断几何是否可能裁出非空图像，只检查有限性与面积，不假设坐标量纲。"""
    bbox = block.get("bbox")
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return False
    values: list[float] = []
    for value in bbox:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        number = float(value)
        if not math.isfinite(number):
            return False
        values.append(number)
    return values[2] > values[0] and values[3] > values[1]


@dataclass
class _DeferredBlock:
    """被临时摘出裁剪、稍后原位放回的块。"""

    page_offset: int
    index: int
    block: dict[str, Any]


def _detach_degenerate_visuals(page_model_lists: Sequence[list[dict[str, Any]]]) -> list[_DeferredBlock]:
    """把几何退化、无法裁剪的视觉块摘出，返回可供放回的记录。"""
    deferred: list[_DeferredBlock] = []
    for page_offset, page_model_list in enumerate(page_model_lists):
        for index in range(len(page_model_list) - 1, -1, -1):
            block = page_model_list[index]
            if _is_visual(block) and not _is_croppable(block):
                deferred.append(_DeferredBlock(page_offset=page_offset, index=index, block=block))
                del page_model_list[index]
    return deferred


def attach_with_isolation(
    *,
    page_model_lists: Sequence[list[dict[str, Any]]],
    attach_batch: Callable[[Sequence[list[dict[str, Any]]]], None],
    where: str,
) -> None:
    """摘出退化几何的视觉块后整批裁剪，再原位放回，并只对缺图块记录告警。

    Args:
        page_model_lists: 按页排列的 model_list 切片，索引即页内偏移。
        attach_batch: 对整批 model_list 执行裁剪的调用。
        where: 日志里标识来源的短文本，例如 ``page_start=12``。
    """
    deferred = _detach_degenerate_visuals(page_model_lists)
    try:
        attach_batch(page_model_lists)
    except ValueError as batch_error:
        logger.warning("视觉素材生成失败，摘除退化块后重试: {} ({})", _brief(batch_error), where)
        deferred.extend(_detach_degenerate_visuals(page_model_lists))
        try:
            attach_batch(page_model_lists)
        except ValueError as retry_error:
            logger.warning("视觉素材仍不可生成，本窗口保留内容但不配图: {} ({})", _brief(retry_error), where)
    finally:
        for item in sorted(deferred, key=lambda record: (record.page_offset, -record.index)):
            page_model_list = page_model_lists[item.page_offset]
            page_model_list.insert(min(item.index, len(page_model_list)), item.block)
        for item in deferred:
            logger.warning(
                "视觉素材缺失，块内容保留: {} type={} bbox={}",
                where,
                item.block.get("type"),
                item.block.get("bbox"),
            )


__all__ = ["attach_with_isolation"]
