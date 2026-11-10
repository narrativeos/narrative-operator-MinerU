# Copyright (c) Opendatalab. All rights reserved.
"""逐页融合上限与「漏损页」可检测性探针。

回答两个问题：

1. **上限**：逐页取多个引擎中较好的一份（一页只取一份产物，不拼接），相比只用便宜引擎能多找回多少，
   以及需要为多少页付第二次推理的钱。
2. **可检测性**：只跑便宜引擎时，手头的信号（这一页有多少字、页面尺度、是否整页位图、文字层字符数）
   能不能把「漏得多的页」挑出来。挑不出来，融合模式就只能整本重跑，那不具备性价比。

融合模式的真实开销是「只给可疑页跑第二个引擎」，所以加了 ``--escalate``：每页只跑一次便宜引擎，
按页级置信度挑出可疑页，**只对这些页**跑第二个引擎。它同时给出触发率、找回字数和每次触发的收益，
也就是这个模式该不该做的准入数据。``--strong-all`` 另外量出全跑上限，用来判断触发器漏了多少。

用法::

    # 上限与触发器评估（两个引擎都跑全部页）
    .venv/bin/python scripts/probe_fusion_pages.py <pdf> --pages 1-45 --cheap flash --strong standard

    # 融合模式的真实开销与收益
    .venv/bin/python scripts/probe_fusion_pages.py <pdf> --pages 1-70 --escalate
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


def page_ink_ratio(pdf: Path, page_index: int, long_side_px: int) -> float | None:
    """这一页的墨迹像素占比，用来区分「文字页」「图版页」和「空白页」。

    栅格化直接用 pypdfium2（探针脚本可以，生产代码走 DocVortex 的共享锁）。近二值扫描页的文字
    墨迹比例实测只有 0.005–0.024，全页图版会到 0.5 左右，几乎空白的页在 0.001 以下。
    """
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(str(pdf))
    try:
        page = document[page_index]
        width_pt, height_pt = page.get_size()
        buffer = bytes(page.render(scale=long_side_px / max(width_pt, height_pt), grayscale=True).buffer)
    finally:
        document.close()
    if not buffer:
        return None
    return round(sum(1 for byte in buffer if byte < 128) / len(buffer), 4)


def compress_pages(pages: list[int]) -> str:
    """把页号压成 MinerU 的页范围串，例如 ``[3, 4, 5, 9]`` → ``3-5,9``。"""
    runs: list[tuple[int, int]] = []
    for page in sorted(set(pages)):
        if runs and page == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], page)
        else:
            runs.append((page, page))
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def flag_pages(
    records: dict[int, dict[str, Any]],
    *,
    layer_recall: float,
    raster_chars: int,
    raster_ratio: float,
    ink_low: float,
    ink_high: float,
) -> dict[int, str]:
    """按页级置信度挑出「便宜引擎可能没读对」的页，并给出理由。

    有文字层的页用客观参照：输出字符 / 文字层字符。整页位图的页没有客观参照，只能用同文档的
    产出水平与墨迹比例联合判断，避免把真正的图版页当漏识别。
    """
    raster_yields = [item["cheap"] for item in records.values() if item["fact"].get("raster_only")]
    median = sorted(raster_yields)[len(raster_yields) // 2] if raster_yields else 0
    threshold = max(raster_chars, int(raster_ratio * median))
    flags: dict[int, str] = {}
    for page, item in sorted(records.items()):
        fact = item["fact"]
        chars = item["cheap"]
        layer = int(fact.get("text_layer_chars") or 0)
        if layer >= 50:
            if chars < layer_recall * layer:
                flags[page] = f"文字层 {layer} 只取回 {chars}（{100 * chars / layer:.0f}%）"
            continue
        if not fact.get("raster_only"):
            continue
        ink = item.get("ink")
        if ink is not None and not ink_low <= ink <= ink_high:
            continue
        if chars < threshold:
            flags[page] = f"位图页只出 {chars} 字（阈值 {threshold}，墨迹 {ink}）"
    return flags


def escalate(pdf: Path, spec: str, cheap: str, strong: str, args: argparse.Namespace) -> None:
    """跑融合模式的真实流程：便宜引擎全跑一次，只给触发页跑强引擎。"""
    from mineru.parser import parse

    started = time.monotonic()
    result = parse(pdf, tier=cheap, ocr_mode="auto", page_range=spec)
    facts = ((result.middle_json.extensions or {}).get(PAGE_FACTS_KEY) or {}).get("pages", {})
    first = int(spec.split("-")[0])
    records: dict[int, dict[str, Any]] = {}
    for position, page in enumerate(result.pages):
        records[first + position] = {"cheap": len(_page_text(page)), "fact": facts.get(str(position), {}), "strong": None}
    cheap_total = sum(item["cheap"] for item in records.values())
    print(f"{cheap} 全跑: {cheap_total} 字，{time.monotonic() - started:.1f}s，{len(records)} 页")

    if args.ink:
        for page, item in records.items():
            item["ink"] = page_ink_ratio(pdf, page - 1, args.ink_px)
    else:
        print("（未启用墨迹统计，位图页触发规则只看字数；加 --ink 可区分图版页）")

    flags = flag_pages(
        records,
        layer_recall=args.layer_recall,
        raster_chars=args.raster_chars,
        raster_ratio=args.raster_ratio,
        ink_low=args.ink_low,
        ink_high=args.ink_high,
    )
    if flags:
        started = time.monotonic()
        strong_result = parse(pdf, tier=strong, ocr_mode="auto", page_range=compress_pages(sorted(flags)))
        for position, page in enumerate(strong_result.pages):
            target = sorted(flags)[position]
            records[target]["strong"] = len(_page_text(page))
        strong_seconds = time.monotonic() - started
    else:
        strong_seconds = 0.0

    fused = sum(max(item["cheap"], item["strong"] or 0) for item in records.values())
    gained = fused - cheap_total
    print(
        f"触发 {len(flags)}/{len(records)} 页（{100 * len(flags) / max(len(records), 1):.0f}%），"
        f"强引擎 {strong_seconds:.1f}s，找回 {gained} 字（+{100 * gained / max(cheap_total, 1):.2f}%），"
        f"融合后 {fused}"
    )
    for page, reason in sorted(flags.items()):
        item = records[page]
        print(f"  页 {page}: {reason} → {strong} 出 {item['strong']} 字（+{(item['strong'] or 0) - item['cheap']}）")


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
    parser.add_argument("--escalate", action="store_true", help="只给触发页跑强引擎（融合模式的真实开销）")
    parser.add_argument("--ink", action="store_true", help="栅格化统计墨迹比例，用于排除图版页与空白页")
    parser.add_argument("--ink-px", type=int, default=300, help="墨迹统计的长边像素")
    parser.add_argument("--layer-recall", type=float, default=0.7, help="有文字层页的召回下限")
    parser.add_argument("--raster-chars", type=int, default=150, help="位图页触发字数下限")
    parser.add_argument("--raster-ratio", type=float, default=0.25, help="位图页阈值 = 该值 × 本文档位图页中位产出")
    parser.add_argument("--ink-low", type=float, default=0.002, help="低于此值视为空白页，不触发")
    parser.add_argument("--ink-high", type=float, default=0.3, help="高于此值视为图版页，不触发")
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
    if args.escalate:
        escalate(pdf, args.pages, args.cheap, args.strong, args)
        return 0
    evaluate(pages, args.cheap, args.strong, thresholds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
