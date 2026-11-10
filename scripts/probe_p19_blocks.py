# Copyright (c) Opendatalab. All rights reserved.
"""年鉴第 19 页：把每档抽到的文字块逐块打出来（含 bbox），用来跟图面人工对照。"""

from __future__ import annotations

import sys

PDF = "/tmp/popo_api/c5286b8e566746d4/extracted/山东年鉴2019_origin.pdf"
PAGE = "19-19"
CONFIGS = (("flash", "auto"), ("basic", "auto"), ("standard", "auto"), ("standard", "ocr"))


def blocks_of(page: object) -> list[dict]:
    """一页里的文本块，带 bbox，用来定位「哪一块没了」。"""
    dump = page.model_dump(mode="json")
    out: list[dict] = []

    def text_of(block: dict) -> str:
        acc: list[str] = []

        def walk(node: object) -> None:
            if isinstance(node, str):
                acc.append(node)
            elif isinstance(node, dict):
                for key, value in node.items():
                    if key in ("content", "lines", "spans"):
                        walk(value)
            elif isinstance(node, (list, tuple)):
                for item in node:
                    walk(item)

        walk(block.get("content", block))
        return "".join(acc)

    def visit(blocks: object) -> None:
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                out.append({"bbox": block.get("bbox") or block.get("lines", [{}])[0].get("bbox") if block.get("lines") else block.get("bbox"),
                            "text": text_of(block)})
            visit(block.get("blocks"))

    visit(dump.get("pdf_info", {}).get("blocks") or dump.get("blocks"))
    return out


if __name__ == "__main__":
    from loguru import logger

    from mineru.parser import parse

    logger.remove()
    for tier, mode in CONFIGS:
        result = parse(PDF, tier=tier, ocr_mode=mode, page_range=PAGE)
        found = blocks_of(result.pages[0])
        total = sum(len("".join(item["text"].split())) for item in found)
        print(f"\n=== {tier}:{mode} → 文本块 {len(found)} 个，去空白 {total} 字")
        for index, item in enumerate(found):
            bbox = item["bbox"]
            box = f"[{bbox[0]:.0f},{bbox[1]:.0f},{bbox[2]:.0f},{bbox[3]:.0f}]" if bbox else "[-]"
            print(f"  #{index} {box} {item['text'][:78]!r}")
    sys.stdout.flush()
