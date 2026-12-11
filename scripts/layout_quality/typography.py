# -*- coding: utf-8 -*-
"""排版风格档案聚合: middle.json 的 docvortex_typography 扩展 -> 书级风格指纹。

ADR D5 消费契约 (docs/dev-notes/typography-materialization-2026-12-11.md, DocVortex 仓):
DocVortex 逐页把文本层排版事实物化为 run 级六件套; 本模块做纯下游派生——

    逐页 typography 分布 -> 字符数加权聚合 -> 全书风格指纹

字段级 source 分桶统计 (真实 pdf-native / 替代 droid-cjk-substitute / 代理
bbox-proxy 分开), 栅格页的 visual-proxy run 按 ADR D4 只贡献 size/weight, 且以
``VISUAL_PROXY_DISCOUNT`` 降权。MiddleJson 的 Block/Span 不变, 聚合不触碰语义树。

键常量与取值域枚举从 ``mineru.integrations.typography`` 单源复用, 本模块不重复
维护第二份协议事实。
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

from mineru.integrations.typography import (
    TYPOGRAPHY_EXTENSION,
    extract_typography,
)

__all__ = [
    "TYPOGRAPHY_EXTENSION",
    "VISUAL_PROXY_DISCOUNT",
    "book_style_profile",
    "extract_typography_pages",
    "per_page_style_profile",
]

# 栅格页视觉代理 (visual-proxy) 的聚合降权系数: 行框反算的字号含延伸偏差,
# 笔画分档的字重可信级低于文本层, 只进 size/weight 分布且打折。
VISUAL_PROXY_DISCOUNT = 0.5

_SUBSTITUTE = "droid-cjk-substitute"
_BBOX_PROXY = "bbox-proxy"
_VISUAL_PROXY = "visual-proxy"


def extract_typography_pages(middle_dict: dict[str, Any] | None) -> dict[int, list[dict]]:
    """从 middle.json dict 读排版扩展, 返回 ``{page_idx: runs}``; 无扩展返回空 dict。

    只读取, 不校验——校验由 MinerU 校验门面 (validate_mineru_metadata) 在产物
    边界执行, 这里是聚合消费面。
    """
    if not middle_dict:
        return {}
    extension = extract_typography(middle_dict)
    if not extension:
        return {}
    pages: dict[int, list[dict]] = {}
    for page in extension.get("pages") or []:
        page_idx = page.get("page_idx")
        runs = page.get("runs")
        if isinstance(page_idx, int) and isinstance(runs, list) and runs:
            pages[page_idx] = runs
    return pages


def _is_visual_proxy(run: dict) -> bool:
    """栅格页视觉代理 run: 任一非空字段的 source 命中 visual-proxy。"""
    return any(v == _VISUAL_PROXY for v in (run.get("source") or {}).values())


def _share(counts: Counter, total: float) -> dict[str, dict]:
    """把 Counter 归一成 ``{key: {'weight', 'share'}}``, 份额截断 4 位。"""
    if total <= 0:
        return {}
    return {
        str(key): {"weight": round(count, 4), "share": round(count / total, 4)}
        for key, count in sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))
    }


def _normalized_entropy(counts: Counter) -> float | None:
    """归一化 Shannon 熵 (0-1): 分布越接近均匀越接近 1; 单一样本返回 None。"""
    total = sum(counts.values())
    distinct = len(counts)
    if total <= 0 or distinct < 2:
        return None
    entropy = -sum((c / total) * math.log(c / total) for c in counts.values())
    return round(entropy / math.log(distinct), 4)


def _weight_of(run: dict) -> float:
    return VISUAL_PROXY_DISCOUNT if _is_visual_proxy(run) else 1.0


def per_page_style_profile(page_idx: int, runs: list[dict]) -> dict:
    """单页 typography 分布 (字符数 x 降权系数加权), 供跨页聚合。"""
    families: Counter = Counter()
    sizes: Counter = Counter()
    weights: Counter = Counter()
    substitute_chars = 0.0
    family_chars = 0.0
    size_proxy_chars = 0.0
    size_chars = 0.0
    embedded_chars = 0.0
    embedded_known_chars = 0.0
    total_weight = 0.0
    for run in runs:
        char_count = float(run.get("char_count") or 0)
        if char_count <= 0:
            continue
        discounted = char_count * _weight_of(run)
        total_weight += discounted
        source = run.get("source") or {}
        family = run.get("font_family")
        if family:
            families[family] += discounted
            family_chars += discounted
            if source.get("family") == _SUBSTITUTE:
                substitute_chars += discounted
        size_pt = run.get("size_pt")
        if size_pt is not None:
            sizes[float(size_pt)] += discounted
            size_chars += discounted
            if source.get("size") == _BBOX_PROXY:
                size_proxy_chars += discounted
        weight = run.get("weight")
        if isinstance(weight, int):
            weights[weight] += discounted
        embedded = run.get("font_embedded")
        if isinstance(embedded, bool):
            embedded_chars += discounted if embedded else 0.0
            embedded_known_chars += discounted
    return {
        "page_idx": page_idx,
        "visual_proxy": bool(runs) and all(_is_visual_proxy(run) for run in runs),
        "char_count": round(total_weight, 4),
        "families": _share(families, family_chars),
        "sizes": _share(sizes, size_chars),
        "weights": _share(weights, total_weight),
        "substitute_share": round(substitute_chars / family_chars, 4) if family_chars > 0 else None,
        "size_proxy_share": round(size_proxy_chars / size_chars, 4) if size_chars > 0 else None,
        "embedded_rate": round(embedded_chars / embedded_known_chars, 4) if embedded_known_chars > 0 else None,
        # 数值累加器: 供书级聚合按字段级 source 分桶重算可信率 (分布份额不可逆)。
        "family_weight": round(family_chars, 4),
        "substitute_weight": round(substitute_chars, 4),
        "size_weight": round(size_chars, 4),
        "size_proxy_weight": round(size_proxy_chars, 4),
        "embedded_weight": round(embedded_chars, 4),
        "embedded_known_weight": round(embedded_known_chars, 4),
    }


def book_style_profile(page_profiles: list[dict]) -> dict:
    """把逐页档案聚合成书级排版风格指纹。

    按字段级 source 分桶: 真实字体统计与替代/代理统计分开; 栅格页 visual-proxy
    档案只贡献 size/weight 样本 (per_page 已降权)。复用逐页 -> 全书的聚合架构:
    与 BookAggregator 的均值指纹同构, 不另起权重管线——AHP+熵权组合与 TOPSIS 仍
    在 12 指标评分面上运行 (analyze_book), 本档案是并列派生品。
    """
    text_pages = [p for p in page_profiles if p.get("char_count", 0) > 0]
    if not text_pages:
        return {"available": False, "version": 1, "pages": []}

    families: Counter = Counter()
    sizes: Counter = Counter()
    weights: Counter = Counter()
    substitute_chars = family_chars = 0.0
    size_proxy_chars = size_chars = 0.0
    embedded_chars = embedded_known_chars = 0.0
    raster_pages = 0
    for profile in text_pages:
        if profile.get("visual_proxy"):
            # 栅格页: 只并入 size/weight 分布样本 (已降权)；字体/嵌入事实缺席。
            for size, entry in (profile.get("sizes") or {}).items():
                sizes[float(size)] += entry["weight"]
            for weight, entry in (profile.get("weights") or {}).items():
                weights[int(float(weight))] += entry["weight"]
            raster_pages += 1
            continue
        for family, entry in (profile.get("families") or {}).items():
            families[family] += entry["weight"]
        for size, entry in (profile.get("sizes") or {}).items():
            sizes[float(size)] += entry["weight"]
        for weight, entry in (profile.get("weights") or {}).items():
            weights[int(float(weight))] += entry["weight"]
        # 可信率累加器走逐页数值字段, 不用分布反推 (份额已舍入)。
        substitute_chars += float(profile.get("substitute_weight") or 0.0)
        family_chars += float(profile.get("family_weight") or 0.0)
        size_proxy_chars += float(profile.get("size_proxy_weight") or 0.0)
        size_chars += float(profile.get("size_weight") or 0.0)
        embedded_chars += float(profile.get("embedded_weight") or 0.0)
        embedded_known_chars += float(profile.get("embedded_known_weight") or 0.0)

    def _rate(numerator: float, denominator: float) -> float | None:
        return round(numerator / denominator, 4) if denominator > 0 else None

    dominant_family, dominant_entry = next(iter(families.items()), (None, None))
    dominant_size = max(sizes.items(), key=lambda kv: kv[1])[0] if sizes else None
    dominant_weight = max(weights.items(), key=lambda kv: kv[1])[0] if weights else None
    return {
        "available": True,
        "version": 1,
        "text_pages": len(text_pages) - raster_pages,
        "raster_pages": raster_pages,
        # 书级风格指纹: 主导字体 + 家族多样性 + 嵌入率 + 替代命中率 + 正文基准字号。
        "family_diversity": _normalized_entropy(families),
        "dominant_family": dominant_family,
        "dominant_family_share": round(dominant_entry / family_chars, 4) if dominant_entry and family_chars > 0 else None,
        "embedded_rate": _rate(embedded_chars, embedded_known_chars),
        "substitute_rate": _rate(substitute_chars, family_chars),
        "size_proxy_rate": _rate(size_proxy_chars, size_chars),
        "body_size_pt": dominant_size,
        "dominant_weight": dominant_weight,
        # 分布份额按各自计数器总量归一 (栅格代理样本已并入 sizes/weights)；
        # 字段级可信率 (替代/代理/嵌入) 仍只算文本层真实样本。
        "families": _share(families, sum(families.values())),
        "sizes": _share(sizes, sum(sizes.values())),
        "weights": _share(weights, sum(weights.values())),
        "pages": page_profiles,
    }
