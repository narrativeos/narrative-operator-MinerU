# Copyright (c) Opendatalab. All rights reserved.
"""把规范化阶段被判「几何非法」而丢弃的文本块当场打出来，确认丢的是量纲还是内容。"""

from __future__ import annotations

import io
import sys
from typing import Any

PAGE_ARGS = ("11", "12", "14", "19", "22")


def main() -> int:
    """逐页跑 high 档，包装校验函数并打印被丢的块。"""
    from pypdf import PdfReader, PdfWriter

    from loguru import logger

    import mineru.backend.analysis.pdf.normalization as normalization
    from mineru.backend.analyze import doc_analyze

    source = sys.argv[1] if len(sys.argv) > 1 else "/tmp/popo_api/c5286b8e566746d4/extracted/山东年鉴2019_origin.pdf"
    logger.remove()
    original = normalization._is_valid_pdf_text_block
    failures: list[dict[str, Any]] = []

    def traced(block: dict[str, Any]) -> bool:
        valid = original(block)
        if not valid:
            content = block.get("content")
            text = content if isinstance(content, str) else str(content)
            failures.append(
                {
                    "type": block.get("type"),
                    "bbox": block.get("bbox"),
                    "lines_sample": (block.get("lines") or [{}])[:1],
                    "chars": len("".join(text.split())),
                    "head": text[:48],
                }
            )
        return valid

    normalization._is_valid_pdf_text_block = traced
    reader = PdfReader(source)
    for page_no in PAGE_ARGS:
        index = int(page_no) - 1
        writer = PdfWriter()
        writer.add_page(reader.pages[index])
        buffer = io.BytesIO()
        writer.write(buffer)
        failures.clear()
        doc_analyze(buffer.getvalue(), effort="high", parse_mode="auto", file_suffix="pdf")
        print(f"\n页 {page_no}: 被判非法并丢弃的块 {len(failures)} 个")
        for item in failures:
            print(
                f"   type={item['type']} bbox={item['bbox']} 行框样例={item['lines_sample']} "
                f"{item['chars']} 字 {item['head']!r}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
