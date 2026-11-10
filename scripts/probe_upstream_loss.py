# Copyright (c) Opendatalab. All rights reserved.
"""用 upstream 4.1.7 代码跑同一批页，统计「模型侧有、产物里没有」的中文串。

必须在 upstream 解包目录存在时用 fork 的 venv 运行::

    PYTHONPATH=/tmp/up417 .venv/bin/python scripts/probe_upstream_loss.py <pdf> --pages 11-30
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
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


def main() -> int:
    """加载 upstream 包并逐档统计。"""
    sys.meta_path = [finder for finder in sys.meta_path if type(finder).__name__ != "_EditableFinder"]
    upstream_root = "/tmp/up417"
    if upstream_root not in sys.path:
        sys.path.insert(0, upstream_root)

    from pypdf import PdfReader, PdfWriter

    from loguru import logger

    from mineru.backend.analyze import doc_analyze

    import mineru

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("--pages", required=True)
    parser.add_argument("--efforts", default="flash,high")
    args = parser.parse_args()

    print(f"使用代码: {mineru.__file__}")
    logger.remove()
    first, last = (int(value) for value in args.pages.split("-"))
    reader = PdfReader(args.pdf)
    writer = PdfWriter()
    for index in range(first - 1, last):
        writer.add_page(reader.pages[index])
    buffer = io.BytesIO()
    writer.write(buffer)
    data = buffer.getvalue()

    for effort in args.efforts.split(","):
        middle, model = doc_analyze(data, effort=effort, parse_mode="auto", file_suffix="pdf")
        whole = norm(json.dumps([page.model_dump(mode="json") for page in middle.pages], ensure_ascii=False))
        total = 0
        detail: list[tuple[int, int, str]] = []
        for position, page in enumerate(model.pages):
            raw_page = page.model_dump(mode="json") if hasattr(page, "model_dump") else page
            strings: list[str] = []
            strings_of(raw_page, strings)
            page_lost = 0
            for text in strings:
                if text not in whole:
                    page_lost += len(text)
                    if page_lost == len(text):
                        detail.append((first + position, len(text), text[:40]))
            total += page_lost
        print(f"upstream effort={effort}: 真丢 {total} 字")
        for item in detail:
            print(f"   页{item[0]} 丢{item[1]}字 {item[2]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
