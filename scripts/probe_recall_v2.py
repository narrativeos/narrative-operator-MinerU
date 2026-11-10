# Copyright (c) Opendatalab. All rights reserved.
"""用「拼接全部 span 文本 + 顺序无关覆盖率」口径重测文本层还原率。

背景：早先探针把原始串拿去 JSON dump 里做子串匹配，而产物会把一段文字拆成多个 span，
于是得出「整段丢失」的假结论（见 docs/next/pitfalls.md）。本脚本改用量纲正确的口径：

- 产物侧文本 = 页内所有字符串值按顺序拼接（跳过图片载荷、坐标、类型标签）；
- 还原率 = 文字层文本里按顺序出现在产物文本中的字符占比（SequenceMatcher 匹配块，autojunk 关闭）；
- 额外字数 = 产物字数 − 已匹配字数，即 OCR 在位图上另外贡献的字。

用法::

    .venv/bin/python scripts/probe_recall_v2.py <pdf> --pages 1-45 --tiers flash,basic,standard
"""

from __future__ import annotations

import argparse
import difflib
import io
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

NOISE_KEYS = frozenset({"image_base64", "image_path", "block_id", "type", "bbox", "image"})


def _strip(value: str) -> str:
    """去掉所有空白，让比较只关心字符本身。"""
    return "".join(value.split())


def _plain(value: str) -> str:
    """把 PDF 文字层原始串里的控制字符转成可见形式。"""
    return "".join(char if char.isprintable() else " " for char in value).strip()


def layer_texts(pdf_path: Path, first: int, last: int) -> dict[int, str]:
    """返回每页 PDF 文字层的可见文本。"""
    texts: dict[int, str] = {}
    with pdfium.PdfDocument(str(pdf_path)) as pdf:
        for index in range(first - 1, last):
            page = pdf[index]
            width, height = page.get_size()
            value = page.get_textpage().get_text_bounded(left=0, top=0, right=width, bottom=height)
            texts[index] = _plain(value)
    return texts


def artifact_text(page_dump: dict[str, Any]) -> str:
    """拼出产物里该页的全部可见文本，与块形状无关。"""
    parts: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in NOISE_KEYS:
                    continue
                if isinstance(value, str):
                    parts.append(value)
                else:
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    walk(page_dump)
    return _strip("".join(parts))


def bag_recall(source: str, target: str) -> float:
    """与顺序无关的还原率：两侧字符多重集的交集占文字层的比例。"""
    if not source:
        return 0.0
    left, right = Counter(source), Counter(target)
    shared = sum((left & right).values())
    return shared / len(source)


def matched_chars(source: str, target: str, *, limit: int = 60000) -> int:
    """source 里按顺序出现在 target 中的字符数。"""
    left, right = source[:limit], target[:limit]
    if not left:
        return 0
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    return sum(block.size for block in matcher.get_matching_blocks())


def extract_pages(pdf_path: Path, first: int, last: int, destination: Path) -> Path:
    """抽出页范围写成临时 PDF，保持通道入口是普通文件。"""
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(str(pdf_path))
    writer = PdfWriter()
    for index in range(first - 1, last):
        writer.add_page(reader.pages[index])
    buffer = io.BytesIO()
    writer.write(buffer)
    destination.write_bytes(buffer.getvalue())
    return destination


def main() -> int:
    """逐档位统计并打印可比表。"""
    from loguru import logger

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    logger.remove()
    logger.add(sys.stderr, level="ERROR")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("--pages", default="1-45")
    parser.add_argument("--tiers", default="flash,basic,standard")
    parser.add_argument("--mode", default="auto")
    parser.add_argument("--json", default="")
    args = parser.parse_args()

    from mineru.parser import parse

    source = Path(args.pdf)
    first, last = (int(value) for value in args.pages.split("-"))
    work = Path("/tmp/probe_recall_v2.pdf")
    extract_pages(source, first, last, work)
    layer = layer_texts(source, first, last)

    rows: list[dict[str, Any]] = []
    for tier in args.tiers.split(","):
        started = time.monotonic()
        result = parse(work, tier=tier, ocr_mode=args.mode)
        elapsed = round(time.monotonic() - started, 1)
        vector_layer = vector_matched = 0
        vector_bag = 0.0
        bitmap_extra = bitmap_chars = 0
        empty_pages: list[int] = []
        for position, page in enumerate(result.pages):
            text = artifact_text(page.model_dump(mode="json"))
            layer_text = _strip(layer.get(first - 1 + position, ""))
            matched = matched_chars(layer_text, text)
            if len(layer_text) > 100:
                vector_layer += len(layer_text)
                vector_matched += matched
                vector_bag += bag_recall(layer_text, text) * len(layer_text)
            else:
                bitmap_chars += len(text)
                bitmap_extra += max(0, len(text) - matched)
            if not text:
                empty_pages.append(first + position)
        rows.append(
            {
                "tier": tier,
                "mode": args.mode,
                "vector_layer_chars": vector_layer,
                "vector_matched_chars": vector_matched,
                "vector_recall": round(vector_matched / max(vector_layer, 1), 4),
                "vector_bag_recall": round(vector_bag / max(vector_layer, 1), 4),
                "bitmap_chars": bitmap_chars,
                "bitmap_extra_chars": bitmap_extra,
                "empty_pages": len(empty_pages),
                "elapsed_s": elapsed,
            }
        )
        print(
            f"{tier:<9} 顺序相关 {vector_matched / max(vector_layer, 1):.1%}  "
            f"与顺序无关 {vector_bag / max(len(result.pages), 1):.1%}  位图产出 {bitmap_chars} 字  "
            f"空页 {len(empty_pages)}  {elapsed}s",
            file=sys.stderr,
        )

    print(f"\n{'tier':<9} {'顺序相关':>9} {'忽略顺序':>9} {'还原字数':>9} {'位图产出':>9} {'空页':>5} {'秒':>6}")
    for row in rows:
        print(
            f"{row['tier']:<9} {row['vector_recall']:>10.1%} {row['vector_bag_recall']:>10.1%} "
            f"{row['vector_matched_chars']:>9} {row['bitmap_chars']:>9} {row['empty_pages']:>5} {row['elapsed_s']:>6}"
        )
    if args.json:
        import json

        Path(args.json).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
