# Copyright (c) Opendatalab. All rights reserved.
"""年鉴第 19 页丢字块排查：逐档位跑一次，把管线里跟「丢」有关的日志一起收出来。"""

from __future__ import annotations

import sys
from typing import Any

PDF = "/tmp/popo_api/c5286b8e566746d4/extracted/山东年鉴2019_origin.pdf"
PAGE = "19-19"
KEYWORDS = ("garbled", "乱码", "geometry", "det", "raster", "dropped", "dropped=", "bbox_fallback", "warning")


def collect(result: Any) -> dict[str, Any]:
    """从一页产物里数出字符、块类型与块内行数。"""
    stats: dict[str, Any] = {"chars": 0, "blocks": {}, "lines": 0}
    acc: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, str):
            acc.append(node)
        elif isinstance(node, dict):
            if "type" in node and isinstance(node.get("type"), int):
                stats["blocks"][str(node["type"])] = stats["blocks"].get(str(node["type"]), 0) + 1
            for key, value in node.items():
                if key in ("content", "lines", "spans", "blocks", "type"):
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    dump = result.pages[0].model_dump(mode="json")
    walk(dump)
    stats["chars"] = len("".join("".join(acc).split()))
    return stats


if __name__ == "__main__":
    from loguru import logger

    from mineru.parser import parse

    logger.remove()
    for tier in ("flash", "basic", "standard"):
        for mode in ("auto", "ocr"):
            captured: list[str] = []
            sink = logger.add(captured.append, level="INFO", format="{message}")
            try:
                result = parse(PDF, tier=tier, ocr_mode=mode, page_range=PAGE)
            finally:
                logger.remove(sink)
            stats = collect(result)
            hits = [line for line in captured if any(word in line.lower() for word in KEYWORDS)]
            print(f"\n{tier}:{mode} → {stats['chars']} 字，块类型计数 {stats['blocks']}")
            for line in hits[:6]:
                print("   log:", line[:150])
    sys.stdout.flush()
