# Copyright (c) Opendatalab. All rights reserved.
"""逐页融合上限与「漏损页」可检测性探针。

回答两个问题：

1. **上限**：逐页取多个引擎中较好的一份（一页只取一份产物，不拼接），相比只用便宜引擎能多找回多少，
   以及需要为多少页付第二次推理的钱。
2. **可检测性**：只跑便宜引擎时，手头的信号（这一页有多少字、页面尺度、是否整页位图、文字层字符数）
   能不能把「漏得多的页」挑出来。挑不出来，融合模式就只能整本重跑，那不具备性价比。

用法::

    .venv/bin/python scripts/probe_fusion_pages.py <pdf> --pages 1-45 --cheap flash --strong standard
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

PAGE_FACTS_KEY = "mineru_pdf_pages"


def _page_text(page: Any) -> str:
    """递归收集一页里的 content 文本，不按 lines/spans 固定层数取。"""
    chunks: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, str):
            chunks.append(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key in ("content", "lines", "spans", "blocks"):
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    walk(page.model_dump(mode="json"))
    return "".join(chunks)


def run(pdf: Path, spec: str, tier: str) -> dict[int, dict[str, Any]]:
    """跑一个档位并返回逐页字符数与页级 PDF 事实。"""
    from mineru.parser import parse

    started = time.monotonic()
    result = parse(pdf, tier=tier, ocr_mode="auto", page_range=spec)
    facts = ((result.middle_json.extensions or {}).get(PAGE_FACTS_KEY) or {}).get("pages", {})
    pages: dict[int, dict[str, Any]] = {}
    first = int(spec.split("-")[0])
    for position, page in enumerate(result.pages):
        fact = facts.get(str(position), {})
        pages[first + position] = {"chars": len(_page_text(page)), "fact": fact}
    for page in pages.values():
        page["elapsed_s"] = round(time.monotonic() - started, 1)
    return pages


def evaluate(pages: dict[int, dict[str, Any]], cheap: str, strong: str, thresholds: list[int]) -> None:
    """打印逐页差距表，并检查「便宜引擎字数低于阈值」能不能抓到漏损页。"""
    gaps = []
    for page_no, entry in sorted(pages.items()):
        cheap_chars = entry[cheap]
        strong_chars = entry[strong]
        gaps.append((page_no, cheap_chars, strong_chars, strong_chars - cheap_chars, entry["fact"]))
    missed_total = sum(gap for *_, gap, _ in gaps if gap > 0)
    print(f"\n逐页差距（强引擎比便宜引擎多出的字）合计 {missed_total}，按差距排序前 15 页：")
    print(f"{'页':>5}{'便宜':>8}{'强':>8}{'差距':>8}{'文字层':>8}{'raster':>8}{'长边pt':>9}")
    for page_no, cheap_chars, strong_chars, gap, fact in sorted(gaps, key=lambda item: -item[3])[:15]:
        print(
            f"{page_no:>5}{cheap_chars:>8}{strong_chars:>8}{gap:>8}"
            f"{str(fact.get('text_layer_chars', '-')):>8}{str(fact.get('raster_only', '-')):>8}"
            f"{max(fact.get('width_pt', 0), fact.get('height_pt', 0)):>9.0f}"
        )

    # 融合上限与代价
    fused = sum(max(entry[cheap], entry[strong]) for entry in pages.values())
    cheap_only = sum(entry[cheap] for entry in pages.values())
    escalate = [page_no for page_no, entry in pages.items() if entry[strong] > entry[cheap]]
    print(
        f"\n融合上限: {fused} vs 只用便宜引擎 {cheap_only}（+{fused - cheap_only}，"
        f"+{(fused - cheap_only) / max(cheap_only, 1) * 100:.1f}%），需要二次推理的页 {len(escalate)}/{len(pages)}"
    )

    if not thresholds:
        return
    print("\n用「便宜引擎该页字数 < 阈值」当触发器的效果（只有整页位图的页参与）：")
    print(f"{'阈值':>7}{'触发页':>8}{'抓到漏字':>10}{'误触发页':>10}{'漏掉的页':>10}")
    for threshold in thresholds:
        flagged, caught, wasted, missed_pages = 0, 0, 0, 0
        for page_no, cheap_chars, _strong_chars, gap, fact in gaps:
            if not fact.get("raster_only"):
                continue
            if cheap_chars < threshold:
                flagged += 1
                if gap > 0:
                    caught += gap
                else:
                    wasted += 1
            elif gap > 0:
                missed_pages += 1
        print(f"{threshold:>7}{flagged:>8}{caught:>10}{wasted:>10}{missed_pages:>10}")


def main() -> int:
    """解析参数、跑两个档位并输出对照。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("--pages", required=True)
    parser.add_argument("--cheap", default="flash")
    parser.add_argument("--strong", default="standard")
    parser.add_argument("--thresholds", default="200,400,800")
    args = parser.parse_args()

    thresholds = [int(value) for value in args.thresholds.split(",") if value.strip()]
    pdf = Path(args.pdf)
    pages: dict[int, dict[str, Any]] = {}
    for tier in (args.cheap, args.strong):
        print(f"跑 {tier} …", file=sys.stderr)
        run_pages = run(pdf, args.pages, tier)
        for page_no, entry in run_pages.items():
            pages.setdefault(page_no, {"fact": entry["fact"]})[tier] = entry["chars"]
            pages[page_no]["elapsed_s"] = entry["elapsed_s"]
        print(f"  {tier}: {sum(item[tier] for item in pages.values())} 字，{run_pages[next(iter(run_pages))]['elapsed_s']}s", file=sys.stderr)
    evaluate(pages, args.cheap, args.strong, thresholds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
