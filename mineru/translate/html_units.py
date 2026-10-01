# Copyright (c) Opendatalab. All rights reserved.
"""HTML 正文（表格/图表 body）的翻译辅助：目标定位、拍平与受保护元素收集。

表格/图表的 ``content`` 是 HTML 字符串，行内公式用 ``<eq>`` 标签、代码用
``<code>``、图片用 ``<img>``、超链接用 ``<a>``。翻译时按单元格拍平为带占位符
的文本（``{vN}`` 公式、``{cN}`` 代码、``{iN}`` 图片、``{lN}...{lN+1}`` 链接），
写回时按占位符确定性重建单元格 HTML。行内样式标签（b/em 等）在拍平时被展平，
不保留局部样式，但表格结构与受保护元素完整保留。
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup, NavigableString, Tag

_WHITESPACE_RE = re.compile(r"\s+")


def parse_html(content: str) -> BeautifulSoup:
    """解析 HTML 正文为 BeautifulSoup 树。"""
    return BeautifulSoup(content, "html.parser")


def html_translation_targets(soup: BeautifulSoup) -> list[Any]:
    """返回待翻译的 HTML 目标元素：表格单元格（td/th），无表格结构时整个正文。"""
    cells = soup.find_all(["td", "th"])
    if cells:
        return cells
    return [soup]


def flatten_html(node: Any, counters: dict[str, int], placeholders: list[str]) -> str:
    """把 HTML 节点的行内内容按文档顺序拍平为带占位符的翻译文本。"""
    parts: list[str] = []
    for child in node.children:
        if isinstance(child, NavigableString):
            parts.append(str(child))
            continue
        if not isinstance(child, Tag):
            continue
        name = (child.name or "").lower()
        if name in {"eq", "code", "img"}:
            prefix = {"eq": "v", "code": "c", "img": "i"}[name]
            placeholder = f"{prefix}{counters[prefix]}"
            counters[prefix] += 1
            placeholders.append(placeholder)
            parts.append(f"{{{placeholder}}}")
        elif name == "a":
            open_name = f"l{counters['l']}"
            close_name = f"l{counters['l'] + 1}"
            counters["l"] += 2
            placeholders.append(open_name)
            placeholders.append(close_name)
            inner = flatten_html(child, counters, placeholders)
            parts.append(f"{{{open_name}}}{inner}{{{close_name}}}")
        elif name == "br":
            parts.append(" ")
        else:
            parts.append(flatten_html(child, counters, placeholders))
    return "".join(parts)


def collect_html_protected(node: Any) -> tuple[list[str], list[str]]:
    """按文档顺序收集受保护元素（eq/code/img）的原始 HTML 片段与链接 URL。"""
    protected: list[str] = []
    links: list[str] = []

    def walk(element: Any) -> None:
        for child in element.children:
            if not isinstance(child, Tag):
                continue
            name = (child.name or "").lower()
            if name in {"eq", "code", "img"}:
                protected.append(str(child))
            elif name == "a":
                links.append(str(child.get("href", "")))
                walk(child)
            else:
                walk(child)

    walk(node)
    return protected, links


def has_translatable_text(text: str, placeholders: tuple[str, ...]) -> bool:
    """占位符之外是否还有可翻译文字。"""
    stripped = text
    for name in placeholders:
        stripped = stripped.replace(f"{{{name}}}", "")
    return bool(stripped.strip())


def normalize_whitespace(text: str) -> str:
    """压缩连续空白为单个空格并去除首尾空白，作为送入 LLM 的整洁输入。"""
    return _WHITESPACE_RE.sub(" ", text).strip()


__all__ = [
    "collect_html_protected",
    "flatten_html",
    "has_translatable_text",
    "html_translation_targets",
    "normalize_whitespace",
    "parse_html",
]
