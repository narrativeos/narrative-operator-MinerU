# Copyright (c) Opendatalab. All rights reserved.
"""把「模型侧有、产物里没有」的块单独打出来，并判断它是否落在某个图块里。

用法::

    .venv/bin/python scripts/probe_missing_blocks.py <pdf> --pages 11-30 --effort high
"""

from __future__ import annotations

import argparse
import io
import json
import re
from typing import Any

CJK = re.compile(r"[\u4e00-\u9fff]")


def norm(text: str) -> str:
    """去掉所有空白，用于包含检查。"""
    return "".join(text.split())


def strings_of(node: Any, sink: list[str]) -> None:
    """收集块里所有像正文的字符串，绕开块形状差异。"""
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


def bbox_of(block: dict[str, Any]) -> list[float]:
    """块坐标，取不到就返回空。"""
    raw = block.get("bbox")
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        return [round(float(value), 3) for value in raw]
    return []


def overlap(inner: list[float], outer: list[float]) -> float:
    """inner 面积里被 outer 盖住的比例（两侧都是归一化 0-1 坐标）。"""
    if len(inner) != 4 or len(outer) != 4:
        return 0.0
    width = max(0.0, inner[2] - inner[0]) * max(0.0, inner[3] - inner[1])
    if width <= 0:
        return 0.0
    inter = max(0.0, min(inner[2], outer[2]) - max(inner[0], outer[0])) * max(
        0.0, min(inner[3], outer[3]) - max(inner[1], outer[1])
    )
    return inter / width


def main() -> int:
    """跑一次指定档位，逐页打印丢失块及其与图块的包含关系。"""
    from pypdf import PdfReader, PdfWriter

    from loguru import logger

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
    middle, model = doc_analyze(buffer.getvalue(), effort=args.effort, parse_mode="auto", file_suffix="pdf")
    total_lost = 0
    for position, page in enumerate(model.pages):
        artifact_page = middle.pages[position]
        artifact = norm(json.dumps(artifact_page.model_dump(mode="json"), ensure_ascii=False))
        dump = artifact_page.model_dump(mode="json")
        picture_boxes: list[tuple[str, list[float]]] = []

        def collect_pictures(blocks: object) -> None:
            for block in blocks or []:
                if not isinstance(block, dict):
                    continue
                if str(block.get("type")) in ("image", "chart"):
                    picture_boxes.append((str(block.get("type")), bbox_of(block)))
                collect_pictures(block.get("blocks"))

        collect_pictures(dump.get("blocks"))
        for block in page:
            strings: list[str] = []
            strings_of(block, strings)
            missing = [text for text in strings if text not in artifact]
            if not missing:
                continue
            box = bbox_of(block)
            covered = max((ratio for kind, picture in picture_boxes if (ratio := overlap(box, picture)) > 0), default=0.0)
            container = next((kind for kind, picture in picture_boxes if overlap(box, picture) >= 0.5), "无")
            total_lost += sum(len(text) for text in missing)
            print(
                f"\n页 {first + position}: 模型块 type={block.get('type')} bbox={box} "
                f"落点图块={container}（覆盖 {covered * 100:.0f}%）丢 {sum(len(text) for text in missing)} 字"
            )
            for text in missing[:3]:
                print(f"    丢: {text[:78]!r}")
    print(f"\neffort={args.effort} 合计丢 {total_lost} 字")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
