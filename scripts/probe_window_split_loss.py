# Copyright (c) Opendatalab. All rights reserved.
"""对比「关掉 per-page 窗口切分」与「开启切分」时，同一批页面的文字是否一致。

用法::

    .venv/bin/python scripts/probe_window_split_loss.py <pdf> --pages 11-30 --effort high
"""

from __future__ import annotations

import argparse
import io
import json
import re
from typing import Any

CJK = re.compile(r"[\u4e00-\u9fff]")


def norm(text: str) -> str:
    return "".join(text.split())


def strings_of(node: Any, sink: list[str]) -> None:
    if isinstance(node, str):
        stripped = norm(node)
        if 6 <= len(stripped) <= 400 and len(CJK.findall(stripped)) >= 3:
            sink.append(stripped)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key in ("image_base64", "image_path", "block_id", "bbox", "type"):
                continue
            strings_of(value, sink)
    elif isinstance(node, (list, tuple)):
        for item in node:
            strings_of(item, sink)


def lost_chars(middle: Any, model: Any, first: int) -> tuple[int, list[int]]:
    """统计模型侧有、产物里没有的中文串。"""
    total = 0
    pages: list[int] = []
    for position, page in enumerate(model.pages):
        artifact = norm(json.dumps(middle.pages[position].model_dump(mode="json"), ensure_ascii=False))
        strings: list[str] = []
        for block in page:
            strings_of(block, strings)
        page_lost = sum(len(text) for text in strings if text not in artifact)
        if page_lost:
            total += page_lost
            pages.append(first + position)
    return total, pages


def main() -> int:
    """分别在窗口切分开/关两种配置下跑同一批页面。"""
    from pypdf import PdfReader, PdfWriter

    from loguru import logger

    import mineru.backend.analysis.pdf.window as window
    from mineru.backend.analyze import doc_analyze

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("--pages", required=True)
    parser.add_argument("--effort", default="high")
    args = parser.parse_args()

    first, last = (int(value) for value in args.pages.split("-"))
    reader = PdfReader(args.pdf)
    writer = PdfWriter()
    for index in range(first - 1, last):
        writer.add_page(reader.pages[index])
    buffer = io.BytesIO()
    writer.write(buffer)
    data = buffer.getvalue()

    logger.remove()
    real_split = window._split_windows_by_page_mode

    def identity_split(windows, ocr_page_indices, *, default_mode):
        """不切窗口：整批窗口都用 default_mode，等价于 D3 之前的行为。"""
        return [(window, default_mode) for window in windows]

    for label, split in (("切分开启", real_split), ("切分关闭（整批同一模式）", identity_split)):
        window._split_windows_by_page_mode = split
        middle, model = doc_analyze(data, effort=args.effort, parse_mode="auto", file_suffix="pdf")
        total, pages = lost_chars(middle, model, first)
        artifact_chars = sum(len(norm(json.dumps(page.model_dump(mode="json"), ensure_ascii=False))) for page in middle.pages)
        print(f"{label}: 丢 {total} 字，涉及页 {pages}，产物总字数 {artifact_chars}")
    window._split_windows_by_page_mode = real_split
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
