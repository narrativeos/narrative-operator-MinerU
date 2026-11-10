# Copyright (c) Opendatalab. All rights reserved.
"""年鉴第 19 页：同一页在不同页范围下的产出对照，并把管线里所有「丢块」日志带出来。"""

from __future__ import annotations

import json
import sys

PDF = "/tmp/popo_api/c5286b8e566746d4/extracted/山东年鉴2019_origin.pdf"
TARGET = 19
SPECS = ("19-19", "18-20", "15-25", "1-30", "1-45")


def page_chars(page: object) -> int:
    """一页产物里的去空白字符数。"""
    acc: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, str):
            acc.append(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key in ("content", "lines", "spans", "blocks"):
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    walk(page.model_dump(mode="json"))
    return len("".join("".join(acc).split()))


def block_kinds(page: object) -> dict[str, int]:
    """按 block 类型数块数，用 middle_json 的 pdf_info 形状。"""
    dump = page.model_dump(mode="json")
    kinds: dict[str, int] = {}
    for block in dump.get("pdf_info", {}).get("blocks", []) or dump.get("blocks", []) or []:
        kind = str(block.get("type"))
        kinds[kind] = kinds.get(kind, 0) + 1
    return kinds


if __name__ == "__main__":
    from loguru import logger

    from mineru.parser import parse

    logger.remove()
    for spec in SPECS:
        captured: list[str] = []
        sink = logger.add(captured.append, level="INFO", format="{message}")
        try:
            result = parse(PDF, tier="flash", ocr_mode="auto", page_range=spec)
        finally:
            logger.remove(sink)
        position = TARGET - int(spec.split("-")[0])
        target = result.pages[position] if 0 <= position < len(result.pages) else None
        facts = (result.middle_json.extensions or {}).get("mineru_pdf_pages", {}).get("pages", {})
        fact = facts.get(str(position), {})
        total = sum(page_chars(page) for page in result.pages)
        print(f"\npage_range={spec:<7} p{TARGET}={page_chars(target) if target else '-'} 字，"
              f"整批 {total} 字 / {len(result.pages)} 页，分支={fact.get('parse_mode')}，"
              f"块 {json.dumps(block_kinds(target), ensure_ascii=False) if target else '-'}")
        dropped = [line for line in captured if "garbled" in line or "dropped" in line or "fallback" in line]
        for line in dict.fromkeys(dropped):
            print("   丢块日志:", line[:160])
    sys.stdout.flush()
