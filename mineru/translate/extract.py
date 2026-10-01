# Copyright (c) Opendatalab. All rights reserved.
"""从严格 MiddleJson 抽取可翻译单元：block 级文本 + 公式/代码/链接占位符。

占位符约定（对齐 PDFMathTranslate 的 ``{vN}`` 风格）：

- ``{vN}``：行内公式（EquationInlineSpan），按出现顺序编号；
- ``{cN}``：行内代码（CodeInlineSpan），按出现顺序编号；
- ``{lN}...{lN+1}``：超链接文本对（HyperlinkSpan），首尾各一个定界符，
  定界符之间的文字会被翻译，链接目标 URL 保持不变。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..types import (
    BlockType,
    CodeInlineSpan,
    EquationInlineSpan,
    HyperlinkSpan,
    InlineSpan,
    ListBlock,
    MiddleJson,
    TextSpan,
)
from .html_units import flatten_html, has_translatable_text, html_translation_targets, normalize_whitespace, parse_html

# 默认参与翻译的 block 类型（行内内容 block）。
# 页眉/页脚/页码/边栏、代码正文、公式默认不翻译；算法正文与表格/图表正文另行处理。
TRANSLATABLE_BLOCK_TYPES: frozenset[str] = frozenset(
    {
        BlockType.TEXT,
        BlockType.REF_TEXT,
        BlockType.DOC_TITLE,
        BlockType.PARAGRAPH_TITLE,
        BlockType.PAGE_FOOTNOTE,
        BlockType.ALGORITHM_BODY,
        BlockType.IMAGE_CAPTION,
        BlockType.IMAGE_FOOTNOTE,
        BlockType.TABLE_CAPTION,
        BlockType.TABLE_FOOTNOTE,
        BlockType.CHART_CAPTION,
        BlockType.CHART_FOOTNOTE,
        BlockType.CODE_CAPTION,
        BlockType.CODE_FOOTNOTE,
    }
)

# HTML 正文 block：content 是 HTML 字符串，按单元格拍平翻译。
_HTML_BODY_TYPES: frozenset[str] = frozenset({BlockType.TABLE_BODY, BlockType.CHART_BODY})

# 视觉父块：自身不翻译，但子块中的图注/表注/正文等可翻译。
_VISUAL_PARENT_TYPES: frozenset[str] = frozenset({BlockType.IMAGE, BlockType.TABLE, BlockType.CHART, BlockType.CODE})


@dataclass(frozen=True)
class TranslatableUnit:
    """一个待翻译的 block 单元及其占位符映射。

    ``cell_index`` 仅对 HTML 正文单元有效，标识 block 内第几个单元格；
    行内 Span 单元恒为 -1。
    """

    unit_id: str
    page_idx: int
    block_path: tuple[int, ...]
    block_type: str
    text: str
    placeholders: tuple[str, ...] = field(default_factory=tuple)
    cell_index: int = -1


def _flatten_spans(
    spans: list[InlineSpan],
    counters: dict[str, int],
    placeholders: list[str],
) -> str:
    """把行内 Span 序列拍平为带占位符的翻译文本。"""
    parts: list[str] = []
    for span in spans:
        if isinstance(span, TextSpan):
            parts.append(span.content)
        elif isinstance(span, (EquationInlineSpan, CodeInlineSpan)):
            prefix = "v" if isinstance(span, EquationInlineSpan) else "c"
            name = f"{prefix}{counters[prefix]}"
            counters[prefix] += 1
            placeholders.append(name)
            parts.append(f"{{{name}}}")
        elif isinstance(span, HyperlinkSpan):
            open_name = f"l{counters['l']}"
            close_name = f"l{counters['l'] + 1}"
            counters["l"] += 2
            placeholders.append(open_name)
            placeholders.append(close_name)
            inner = _flatten_spans(span.content, counters, placeholders)
            parts.append(f"{{{open_name}}}{inner}{{{close_name}}}")
    return "".join(parts)


def _unit_text(block: Any) -> tuple[str, tuple[str, ...]] | None:
    """提取一个行内内容 block 的翻译文本；无可翻译文字时返回 None。"""
    spans = block.content
    if not spans:
        return None
    counters = {"v": 0, "c": 0, "l": 0}
    placeholders: list[str] = []
    text = _flatten_spans(list(spans), counters, placeholders)
    stripped = text
    for name in placeholders:
        stripped = stripped.replace(f"{{{name}}}", "")
    if not stripped.strip():
        return None
    return text, tuple(placeholders)


def _extract_html_units(
    block: Any,
    page_idx: int,
    block_path: tuple[int, ...],
    units: list[TranslatableUnit],
) -> None:
    """抽取 HTML 正文 block 的每个可翻译单元格为一个单元。"""
    soup = parse_html(block.content)
    base_path = f"{page_idx}:{'/'.join(str(item) for item in block_path)}"
    for cell_index, target in enumerate(html_translation_targets(soup)):
        counters = {"v": 0, "c": 0, "i": 0, "l": 0}
        placeholders: list[str] = []
        raw_text = flatten_html(target, counters, placeholders)
        text = normalize_whitespace(raw_text)
        if not has_translatable_text(text, tuple(placeholders)):
            continue
        units.append(
            TranslatableUnit(
                unit_id=f"{base_path}:c{cell_index}",
                page_idx=page_idx,
                block_path=block_path,
                block_type=str(block.type),
                text=text,
                placeholders=tuple(placeholders),
                cell_index=cell_index,
            )
        )


def _collect_block(
    blocks: list[Any],
    page_idx: int,
    path: tuple[int, ...],
    units: list[TranslatableUnit],
) -> None:
    """按 block 类型显式路由：翻译、递归或跳过。"""
    for offset, block in enumerate(blocks):
        block_path = (*path, offset)
        block_type = str(block.type)
        if block_type in TRANSLATABLE_BLOCK_TYPES:
            extracted = _unit_text(block)
            if extracted is None:
                continue
            text, placeholders = extracted
            units.append(
                TranslatableUnit(
                    unit_id=f"{page_idx}:{'/'.join(str(item) for item in block_path)}",
                    page_idx=page_idx,
                    block_path=block_path,
                    block_type=block_type,
                    text=text,
                    placeholders=placeholders,
                )
            )
        elif block_type in _HTML_BODY_TYPES:
            _extract_html_units(block, page_idx, block_path, units)
        elif isinstance(block, ListBlock):
            _collect_block(list(block.content), page_idx, block_path, units)
        elif block_type in _VISUAL_PARENT_TYPES:
            _collect_block(list(block.content), page_idx, block_path, units)
        # 其余类型（页眉页脚、代码正文、公式等）默认跳过。


def extract_units(middle_json: MiddleJson) -> list[TranslatableUnit]:
    """按页序、块序抽取全部可翻译单元，保证 unit_id 确定性。"""
    units: list[TranslatableUnit] = []
    for page in middle_json.pages:
        _collect_block(list(page.blocks), page.page_idx, (), units)
    return units


__all__ = ["TRANSLATABLE_BLOCK_TYPES", "TranslatableUnit", "extract_units"]
