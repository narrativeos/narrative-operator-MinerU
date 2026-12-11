# Copyright (c) Opendatalab. All rights reserved.
"""docvortex_typography v1 的 MinerU 侧消费面（ADR D5 契约）。

DocVortex 把 PDF 文本层的排版事实物化为 ``extensions["docvortex_typography"]``
（run 级六件套：``font_family_raw`` / 规范化 ``font_family`` / 归一 ``size_pt`` /
weight 档位 / 逐字段 ``source`` / ``font_embedded``），协议身份仍是 2.0，无 run 不落键。
本模块只读不写：从 middle.json 读出扩展并严格校验字段与取值域，供 layout_quality
聚合与校验门面使用。与 ``mineru_pdf_pages`` / ``docvortex_layout`` 同先例——扩展是
JsonValue 字典 + 校验函数，不做 Pydantic 重导出，不触碰 Block/Span 语义树。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import JsonValue

TYPOGRAPHY_EXTENSION = "docvortex_typography"
TYPOGRAPHY_EXTENSION_VERSION = 1

# 逐字段来源枚举全集（ADR D2）。DocVortex 侧是私有常量，这里按契约明文持有。
TYPOGRAPHY_SOURCES = frozenset({"pdf-native", "droid-cjk-substitute", "bbox-proxy", "office-style", "visual-proxy"})
# weight 档位枚举：0=unknown 哨兵，恒存在。
TYPOGRAPHY_WEIGHT_TIERS = frozenset({0, 400, 500, 700})
# source 对象的合法键 -> 对应六件套字段（ADR D2 校验映射）。
_SOURCE_FIELD_MAP = {"family": "font_family", "size": "size_pt", "weight": "weight"}


def extract_typography(middle: Any) -> dict[str, Any] | None:
    """从 middle.json 读 ``docvortex_typography`` 扩展；无键返回 None。

    入参容忍 DocVortex 的 ``MiddleJson`` 与其 ``to_dict()`` 产物（两者都携带
    ``extensions`` 字典）。只读取，不校验——校验走 :func:`validate_typography`。
    """
    extensions = middle.extensions if hasattr(middle, "extensions") else middle.get("extensions")
    if not isinstance(extensions, dict):
        return None
    raw = extensions.get(TYPOGRAPHY_EXTENSION)
    return raw if isinstance(raw, dict) else None


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"{TYPOGRAPHY_EXTENSION}: {message}")


def _validate_run(run: object, where: str) -> None:
    if not isinstance(run, dict):
        raise ValueError(f"{TYPOGRAPHY_EXTENSION}.{where}: run 必须是对象，实际是 {type(run).__name__}")
    weight = run.get("weight")
    _require(type(weight) is int and weight in TYPOGRAPHY_WEIGHT_TIERS, f"{where} weight 档位越界: {weight!r}")
    size_pt = run.get("size_pt")
    if size_pt is not None:
        _require(
            isinstance(size_pt, (int, float)) and not isinstance(size_pt, bool) and size_pt > 1.0,
            f"{where} size_pt 非 null 时必须 > 1.0: {size_pt!r}",
        )
        _require(
            abs(float(size_pt) * 10 - round(float(size_pt) * 10)) < 1e-6,
            f"{where} size_pt 应在 0.1pt 网格上: {size_pt!r}",
        )
    family = run.get("font_family")
    for field in ("font_family_raw", "font_family"):
        _require(
            field not in run or run[field] is None or isinstance(run[field], str),
            f"{where} {field} 必须是字符串或 null",
        )
    _require(
        "font_embedded" not in run or run["font_embedded"] is None or isinstance(run["font_embedded"], bool),
        f"{where} font_embedded 必须是布尔或 null",
    )
    source = run.get("source")
    _require(isinstance(source, dict), f"{where} source 必须是对象")
    for key, provenance in source.items():
        _require(key in _SOURCE_FIELD_MAP, f"{where} source 出现未知键: {key!r}")
        _require(provenance in TYPOGRAPHY_SOURCES, f"{where} source[{key}] 枚举越界: {provenance!r}")
    # 字段非 null 必有对应 source 键；字段为 null 则该键不出现。
    for source_key, field in _SOURCE_FIELD_MAP.items():
        value_present = run.get(field) is not None and not (field == "weight" and weight == 0)
        if value_present:
            _require(source_key in source, f"{where} {field} 非 null 但 source 缺 {source_key!r} 键")
        else:
            _require(source_key not in source, f"{where} {field} 为 null 但 source 出现 {source_key!r} 键")
    _require(family is None or "family" in source, f"{where} font_family 非 null 但 source.family 缺失")


def validate_typography(
    extension: JsonValue,
    *,
    page_indices: Sequence[int] | None = None,
) -> dict[str, Any]:
    """严格校验 ``extensions[TYPOGRAPHY_EXTENSION]``，非法结构直接报错。

    只在键存在时调用（无键 = 无数据，不是错误）。校验 version==1、``page_idx``
    唯一且为输出页索引子集（``page_indices`` 给定时）、run 六件套字段与取值域、
    source 枚举成员及字段-来源对应关系。返回扩展原字典供消费方复用。
    """
    _require(isinstance(extension, dict), f"扩展必须是对象，实际是 {type(extension).__name__}")
    version = extension.get("version")
    _require(version == TYPOGRAPHY_EXTENSION_VERSION, f"版本不匹配: {version!r} != {TYPOGRAPHY_EXTENSION_VERSION}")
    pages = extension.get("pages")
    _require(isinstance(pages, list), "pages 必须是数组")
    seen: set[int] = set()
    for position, page in enumerate(pages):
        where = f"pages[{position}]"
        _require(isinstance(page, dict), f"{where} 必须是对象")
        page_idx = page.get("page_idx")
        _require(type(page_idx) is int and page_idx >= 0, f"{where} page_idx 非法: {page_idx!r}")
        _require(page_idx not in seen, f"{where} page_idx 重复: {page_idx}")
        seen.add(page_idx)
        if page_indices is not None:
            _require(page_idx in set(page_indices), f"{where} page_idx 不是输出页索引成员: {page_idx}")
        runs = page.get("runs")
        _require(isinstance(runs, list), f"{where} runs 必须是数组")
        _require(len(runs) > 0, f"{where} 空页不应落键（无 run 不落空载荷）")
        for run_position, run in enumerate(runs):
            _validate_run(run, f"{where}.runs[{run_position}]")
    return extension


__all__ = [
    "TYPOGRAPHY_EXTENSION",
    "TYPOGRAPHY_EXTENSION_VERSION",
    "TYPOGRAPHY_SOURCES",
    "TYPOGRAPHY_WEIGHT_TIERS",
    "extract_typography",
    "validate_typography",
]
