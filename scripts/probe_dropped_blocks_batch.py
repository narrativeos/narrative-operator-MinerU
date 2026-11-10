# Copyright (c) Opendatalab. All rights reserved.
"""在**多页批次**里抓「被规范化丢弃」的块：单页跑不会复现，必须整批。

用法::

    .venv/bin/python scripts/probe_dropped_blocks_batch.py <pdf> --pages 11-30 --effort high
"""

from __future__ import annotations

import argparse
import io
from typing import Any

CALLS: list[dict[str, Any]] = []


def main() -> int:
    """整批跑一次，打印每次规范化调用丢掉的块。"""
    from pypdf import PdfReader, PdfWriter

    from loguru import logger

    import mineru.backend.analysis.pdf.normalization as normalization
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

    logger.remove()
    original = normalization._is_valid_pdf_text_block
    original_normalize = normalization._normalize_pdf_model_list
    call = {"n": 0}

    def traced(block: dict[str, Any]) -> bool:
        valid = original(block)
        if not valid:
            content = block.get("content")
            text = content if isinstance(content, str) else str(content)
            CALLS.append(
                {
                    "call": call["n"],
                    "type": block.get("type"),
                    "bbox": block.get("bbox"),
                    "lines": (block.get("lines") or [{}])[:1],
                    "chars": len("".join(text.split())),
                    "head": text[:44],
                }
            )
        return valid

    def traced_normalize(model_list):
        before = len(CALLS)
        result = original_normalize(model_list)
        for item in CALLS[before:]:
            item["call"] = call["n"]
        call["n"] += 1
        return result

    normalization._is_valid_pdf_text_block = traced
    normalization._normalize_pdf_model_list = traced_normalize
    doc_analyze(buffer.getvalue(), effort=args.effort, parse_mode="auto", file_suffix="pdf")
    normalization._is_valid_pdf_text_block = original
    normalization._normalize_pdf_model_list = original_normalize

    print(f"\n整批 {first}-{last} 页、effort={args.effort}：被丢弃块共 {len(CALLS)} 个")
    for item in CALLS:
        print(
            f"   第{item['call']}次规范化 type={item['type']} 块框={item['bbox']} "
            f"行框={item['lines']} {item['chars']}字 {item['head']!r}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
