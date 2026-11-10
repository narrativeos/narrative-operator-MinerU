# Copyright (c) Opendatalab. All rights reserved.
"""第 19 页因果测试：只改 det 的 limit_side_len，看小字说明能不能回来。"""

from __future__ import annotations

import sys

PDF = "/tmp/popo_api/c5286b8e566746d4/extracted/山东年鉴2019_origin.pdf"
PAGE = "19-19"
LIMITS = (960, 1440, 1920, 2600)


def chars_of(page: object) -> tuple[int, int]:
    """(去空白字符数, 文本块数)。"""
    acc: list[str] = []
    blocks: list[object] = []

    def walk(node: object) -> None:
        if isinstance(node, str):
            acc.append(node)
        elif isinstance(node, dict):
            if node.get("type") == "text":
                blocks.append(node)
            for key, value in node.items():
                if key in ("content", "lines", "spans", "blocks"):
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    walk(page.model_dump(mode="json"))
    return len("".join("".join(acc).split())), len(blocks)


if __name__ == "__main__":
    from loguru import logger

    import mineru.model.ocr.pp_ocr_v6_onnx as ocr
    from mineru.parser import parse

    target = int(sys.argv[1]) if len(sys.argv) > 1 else 960
    original = ocr.TextDetectorONNX.__init__

    def patched(self, *args: object, limit_side_len: int = 960, **kwargs: object) -> None:
        original(self, *args, limit_side_len=target, **kwargs)

    ocr.TextDetectorONNX.__init__ = patched
    logger.remove()
    logger.add(sys.stderr, level="ERROR")
    result = parse(PDF, tier="flash", ocr_mode="auto", page_range=PAGE)
    total, blocks = chars_of(result.pages[0])
    print(f"det limit_side_len={target} → {total} 字 / 文本块 {blocks}")
    sys.stdout.flush()
