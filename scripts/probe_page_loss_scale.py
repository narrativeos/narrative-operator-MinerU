# Copyright (c) Opendatalab. All rights reserved.
"""逐页对照「模型识别到的文字」与「产物里的文字」，并检查块坐标的量纲。

用途：找「OCR 认出来了但产物没有」的那段差，并判断是不是坐标量纲问题（模型给出 0–1 归一化坐标，
而下游按点空间解释，包含判定与排序都会失真）。

用法::

    .venv/bin/python scripts/probe_page_loss_scale.py <pdf> --pages 11-30 --efforts flash,high
"""

from __future__ import annotations

import argparse
import io
from collections import Counter
from pathlib import Path
from typing import Any

from mineru.backend.analysis.pdf.text.raster_guard import _block_text


def page_text(page: Any) -> str:
    """从 PageInfo 里取全部文本（形状无关）。"""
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


def model_page_stats(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """一页 model_list 的块类型计数、按类型字数与坐标跨度。"""
    kinds: Counter[str] = Counter()
    chars_by_kind: Counter[str] = Counter()
    coords: list[float] = []
    for block in blocks:
        kind = str(block.get("type"))
        kinds[kind] += 1
        chars_by_kind[kind] += len("".join(_block_text(block).split()))
        bbox = block.get("bbox") or []
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            coords.extend(float(value) for value in bbox)
    return {
        "kinds": dict(kinds),
        "chars_by_kind": dict(chars_by_kind),
        "max_coord": round(max(coords), 2) if coords else 0.0,
        "model_chars": sum(chars_by_kind.values()),
    }


def artifact_page_stats(page: Any) -> dict[str, Any]:
    """产物里这一页的块类型计数与字数。"""
    dump = page.model_dump(mode="json")
    kinds: Counter[str] = Counter()
    chars: Counter[str] = Counter()

    def visit(blocks: object) -> None:
        for block in blocks or []:
            if not isinstance(block, dict):
                continue
            kind = str(block.get("type"))
            kinds[kind] += 1
            chars[kind] += len("".join(page_text_of(block).split()))
            visit(block.get("blocks"))

    def page_text_of(block: dict[str, Any]) -> str:
        return _block_text(block)

    visit(dump.get("pdf_info", {}).get("blocks") if isinstance(dump.get("pdf_info"), dict) else dump.get("blocks"))
    return {"kinds": dict(kinds), "chars_by_kind": dict(chars), "artifact_chars": sum(chars.values())}


def main() -> int:
    """按页范围抽取子集、逐档位跑一遍并打印对照表。"""
    from pypdf import PdfReader, PdfWriter

    from mineru.backend.analyze import doc_analyze

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("--pages", required=True, help="文档内 1 基页范围，如 11-30")
    parser.add_argument("--efforts", default="flash,high")
    parser.add_argument("--show-footnote", type=int, default=3, help="每档打印几条 footnote 文本样例")
    args = parser.parse_args()

    first, last = (int(value) for value in args.pages.split("-"))
    reader = PdfReader(args.pdf)
    writer = PdfWriter()
    for index in range(first - 1, last):
        writer.add_page(reader.pages[index])
    buffer = io.BytesIO()
    writer.write(buffer)
    data = buffer.getvalue()
    sizes = [(round(float(page.mediabox.width)), round(float(page.mediabox.height))) for page in writer.pages]

    from loguru import logger

    logger.remove()
    for effort in args.efforts.split(","):
        middle_json, model_json = doc_analyze(data, effort=effort.strip(), parse_mode="auto", file_suffix="pdf")
        raw_pages = [
            page if isinstance(page, list) else (page.get("preproc_blocks") or page.get("para_blocks") or page.get("blocks") or [])
            for page in model_json.pages
        ]
        print(f"\n=== effort={effort.strip()} ===")
        print(f"{'页':>4}{'pt':>11}{'坐标跨度':>10}{'模型字数':>9}{'产物字数':>9}{'差':>7}  模型块型 / 产物块型")
        for position, blocks in enumerate(raw_pages):
            model = model_page_stats(blocks)
            artifact = artifact_page_stats(middle_json.pages[position])
            gap = model["model_chars"] - artifact["artifact_chars"]
            width_pt, height_pt = sizes[position]
            print(
                f"{first + position:>4}{f'{width_pt}x{height_pt}':>11}{model['max_coord']:>10.2f}"
                f"{model['model_chars']:>9}{artifact['artifact_chars']:>9}{gap:>7}  "
                f"{model['kinds']} / {artifact['kinds']}"
            )
        shown = 0
        for position, blocks in enumerate(raw_pages):
            for block in blocks:
                if str(block.get("type")) != "footnote" or shown >= args.show_footnote:
                    continue
                text = _block_text(block)
                if len("".join(text.split())) < 6:
                    continue
                shown += 1
                bbox = [round(float(value), 2) for value in (block.get("bbox") or [])]
                print(f"  页 {first + position} footnote bbox={bbox} {text[:70]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
