# Copyright (c) Opendatalab. All rights reserved.
"""把译文写回 MiddleJson 副本：按占位符重建行内 Span 序列。

重建规则（确定性、不依赖 LLM 输出结构）：

- 译文按占位符切分为文本段与占位符 token 的有序序列；
- 占位符序列必须与抽取时完全一致（含顺序），否则该单元整体回退原文；
- 公式/代码占位符处按文档顺序放回原始 Span；
- 链接定界符 ``{lN}...{lN+1}`` 之间的译文成为新的 HyperlinkSpan 内容，URL 不变；
- 文本段合并为 TextSpan，样式取原 block 顶层文字 Span 的公共样式
  （样式不一致时不携带样式，避免把局部加粗错误地扩到整段）。
"""

from __future__ import annotations

import html as _html
import re
from copy import deepcopy
from typing import Any

from ..types import (
    CodeInlineSpan,
    EquationInlineSpan,
    HyperlinkSpan,
    InlineSpan,
    InlineStyle,
    MiddleJson,
    TextSpan,
)
from .extract import TranslatableUnit
from .html_units import collect_html_protected, html_translation_targets, parse_html

_TOKEN_RE = re.compile(r"\{([vcli]\d+)\}")


class _TokenStream:
    """译文 token 序列的游标：文本段与占位符 token 交替。"""

    def __init__(self, text: str) -> None:
        self._tokens: list[tuple[str, str]] = []  # ("text", 段) | ("ph", 名)
        self._pos = 0
        last = 0
        for match in _TOKEN_RE.finditer(text):
            if match.start() > last:
                self._tokens.append(("text", text[last : match.start()]))
            self._tokens.append(("ph", match.group(1)))
            last = match.end()
        if last < len(text):
            self._tokens.append(("text", text[last:]))

    def placeholder_names(self) -> tuple[str, ...]:
        return tuple(name for kind, name in self._tokens if kind == "ph")

    def peek(self) -> tuple[str, str] | None:
        if self._pos < len(self._tokens):
            return self._tokens[self._pos]
        return None

    def advance(self) -> None:
        self._pos += 1


def _common_text_style(block: Any) -> list[InlineStyle]:
    """顶层文字 Span 样式一致时返回该样式，否则返回空列表。"""
    styles: list[InlineStyle] | None = None
    for span in block.content:
        if isinstance(span, TextSpan):
            current = list(span.styles)
            if styles is None:
                styles = current
            elif styles != current:
                return []
    return styles or []


def _collect_ordered(spans: list[InlineSpan], protected: list[InlineSpan], links: list[HyperlinkSpan]) -> None:
    """按文档顺序收集公式/代码 Span 与超链接 Span。"""
    for span in spans:
        if isinstance(span, (EquationInlineSpan, CodeInlineSpan)):
            protected.append(span)
        elif isinstance(span, HyperlinkSpan):
            links.append(span)
            _collect_ordered(list(span.content), protected, links)


def _rebuild_spans(unit: TranslatableUnit, block: Any, translated: str) -> list[InlineSpan] | None:
    """按译文重建行内 Span 序列；占位符不匹配时返回 None 触发回退。"""
    stream = _TokenStream(translated)
    if stream.placeholder_names() != unit.placeholders:
        return None

    protected: list[InlineSpan] = []
    links: list[HyperlinkSpan] = []
    _collect_ordered(list(block.content), protected, links)
    protected_queue = iter(protected)
    link_queue = iter(links)
    style = _common_text_style(block)

    def build_children(close_name: str | None) -> list[InlineSpan] | None:
        """消费 token 直到（可选）链接闭合定界符，产出子 Span 序列。"""
        children: list[InlineSpan] = []
        while True:
            token = stream.peek()
            if token is None:
                return children if close_name is None else None
            kind, value = token
            if kind == "ph" and value.startswith("l"):
                is_opener = int(value[1:]) % 2 == 0
                if close_name is None:
                    if not is_opener:
                        return None  # 顶层出现孤立闭合定界符
                    stream.advance()
                    close = f"l{int(value[1:]) + 1}"
                    original_link = next(link_queue, None)
                    if original_link is None:
                        return None
                    inner = build_children(close)
                    if not inner:
                        return None
                    children.append(HyperlinkSpan(type="hyperlink", url=original_link.url, content=inner))
                    continue
                if value != close_name:
                    return None  # 链接内嵌套定界符或错位
                stream.advance()
                return children
            stream.advance()
            if kind == "text":
                if value:
                    children.append(TextSpan(type="text", content=value, styles=list(style)))
            else:
                span = next(protected_queue, None)
                if span is None:
                    return None
                children.append(deepcopy(span))

    top_level = build_children(None)
    if top_level is None or stream.peek() is not None:
        return None
    return top_level


def _block_at_path(page: Any, path: tuple[int, ...]) -> Any:
    """按 block_path 读取 block，供重建时参考原始 Span。"""
    blocks: list[Any] = list(page.blocks)
    block: Any = None
    for offset in path:
        if offset >= len(blocks):
            raise IndexError(f"block path {path} out of range")
        block = blocks[offset]
        blocks = list(block.content)
    return block


def _set_block_at_path(page: Any, path: tuple[int, ...], spans: list[InlineSpan]) -> bool:
    """沿 block_path 定位目标 block 并替换内容；路径失效返回 False。"""
    blocks: list[Any] = list(page.blocks)
    for offset in path[:-1]:
        if offset >= len(blocks):
            return False
        blocks = list(blocks[offset].content)
    leaf = path[-1]
    if leaf >= len(blocks):
        return False
    blocks[leaf].content = spans
    return True


def _rebuild_html_cell(target: Any, unit: TranslatableUnit, translated: str) -> str | None:
    """按译文重建单个 HTML 目标元素的内部 HTML；占位符不匹配时返回 None。"""
    protected, links = collect_html_protected(target)
    stream = _TokenStream(translated)
    if stream.placeholder_names() != unit.placeholders:
        return None

    protected_queue = iter(protected)
    link_queue = iter(links)
    parts: list[str] = []

    def build(close_name: str | None) -> bool:
        """消费 token 直到（可选）链接闭合定界符，产出 HTML 片段。"""
        while True:
            token = stream.peek()
            if token is None:
                return close_name is None
            kind, value = token
            if kind == "ph" and value.startswith("l"):
                is_opener = int(value[1:]) % 2 == 0
                if close_name is None:
                    if not is_opener:
                        return False  # 顶层出现孤立闭合定界符
                    stream.advance()
                    close = f"l{int(value[1:]) + 1}"
                    href = next(link_queue, None)
                    if href is None:
                        return False
                    parts.append(f'<a href="{_html.escape(href, quote=True)}">')
                    if not build(close):
                        return False
                    parts.append("</a>")
                    continue
                if value != close_name:
                    return False  # 链接内嵌套定界符或错位
                stream.advance()
                return True
            stream.advance()
            if kind == "text":
                if value:
                    parts.append(_html.escape(value))
            else:
                fragment = next(protected_queue, None)
                if fragment is None:
                    return False
                parts.append(fragment)

    if not build(None) or stream.peek() is not None:
        return None
    return "".join(parts)


def _rebuild_html_block(block: Any, unit: TranslatableUnit, translated: str) -> bool:
    """重建 HTML 正文 block 的指定单元格并写回 block.content；失败返回 False。"""
    soup = parse_html(block.content)
    targets = html_translation_targets(soup)
    if unit.cell_index >= len(targets):
        return False
    target = targets[unit.cell_index]
    new_inner = _rebuild_html_cell(target, unit, translated)
    if new_inner is None:
        return False
    target.clear()
    target.append(parse_html(new_inner))
    block.content = str(soup)
    return True


def restore_units(
    middle_json: MiddleJson,
    units: list[TranslatableUnit],
    translations: dict[str, str],
) -> tuple[MiddleJson, int]:
    """在深拷贝上写回全部成功译文，返回 (新文档, 回退单元数)。

    原文档不被修改；占位符校验失败或路径失效的单元保留原文并计入回退数。
    """
    if not units:
        return middle_json, 0
    document = deepcopy(middle_json)
    pages_by_idx = {page.page_idx: page for page in document.pages}
    fallbacks = 0
    for unit in units:
        translated = translations.get(unit.unit_id)
        if translated is None:
            continue
        page = pages_by_idx.get(unit.page_idx)
        if page is None:
            fallbacks += 1
            continue
        try:
            original_block = _block_at_path(page, unit.block_path)
        except IndexError:
            fallbacks += 1
            continue
        if unit.cell_index >= 0:
            if not _rebuild_html_block(original_block, unit, translated):
                fallbacks += 1
            continue
        spans = _rebuild_spans(unit, original_block, translated)
        if spans is None or not _set_block_at_path(page, unit.block_path, spans):
            fallbacks += 1
    return document, fallbacks


__all__ = ["restore_units"]
