# Copyright (c) Opendatalab. All rights reserved.
"""PDF 还原度探针：同一份文件在不同通道设置下的可比指标。

判据是「对这份 PDF 的还原有多准」，不是「输出了多少字」。四类指标：

- **文本还原**：逐页字符数，与两个参照对比——页面自带的文本层字符数（born-digital 页的客观参照），
  以及参照配置的逐页文本（扫描页没有客观参照，用实测最好的配置当参照，并明确标注是参照而非真值）。
- **顺序还原**：逐页与参照文本做序列相似度，衡量阅读顺序与切分是否一致。
- **结构还原**：块数、保留的图块数、带几何信息的块数。
- **代价**：墙钟耗时与是否加载了 OCR/VLM 资源。

用法::

    .venv/bin/python scripts/probe_pdf_fidelity.py <pdf> --pages 1-45 \
        --config flash:auto --config flash:ocr --config basic:ocr --adaptive --reference basic:ocr

``--adaptive`` 是 D-21 里「按页选模式」方案的**离线仿真**：按每页文本层字符数决定该页走 txt 还是 ocr，
把连续同模式的页合成一段一次跑完。仿真结果代表该方案的质量上限，不含其在引擎里的模型加载代价。
"""

from __future__ import annotations

import argparse
import difflib
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium


def _parse_range(spec: str, page_count: int) -> list[int]:
    """解析闭区间页范围（支持 ``1-5``、``r1``、``all``），返回 0 起始页索引。"""
    if not spec or spec == "all":
        return list(range(page_count))
    indices: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_text, _, end_text = part.partition("-")
            flip = start_text.startswith("r") or end_text.startswith("r")
            start = int(start_text.lstrip("r"))
            end = int(end_text.lstrip("r"))
            if flip:
                start, end = page_count - start + 1, page_count - end + 1
            indices.extend(range(start, end + 1))
        else:
            index = int(part.lstrip("r"))
            if part.startswith("r"):
                index = page_count - index + 1
            indices.append(index)
    return [index for index in indices if 1 <= index <= page_count]


def text_layer_chars(pdf_path: Path, page_indices: list[int]) -> dict[int, int]:
    """每页自带文本层的字符数——born-digital 页的客观参照，不经过任何模型。"""
    with pdfium.PdfDocument(str(pdf_path)) as doc:
        return {index: len(doc[index - 1].get_textpage().get_text_range()) for index in page_indices}


def _collect_text(node: object, chunks: list[str]) -> None:
    """递归收集 ``content`` 字符串。

    不按 lines/spans 的固定层数取文本：4.x 里不同来源的块形态不一样，写死层数会像早期那版探针
    一样把有字的页算成 0 字。与 raster_guard 同因。
    """
    if isinstance(node, str):
        chunks.append(node)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key in ("content", "lines", "spans", "blocks"):
                _collect_text(value, chunks)
    elif isinstance(node, (list, tuple)):
        for item in node:
            _collect_text(item, chunks)


def page_stats(result: Any, page_indices: list[int]) -> list[dict[str, Any]]:
    """从 ParseResult 里抽每页的文本与结构指标。"""
    by_index = {}
    for position, page in enumerate(result.pages):
        dump = page.model_dump(mode="json")
        blocks = dump.get("blocks") or []
        chunks: list[str] = []
        _collect_text(blocks, chunks)
        image_blocks = sum(1 for block in blocks if str(block.get("type")).startswith("image"))
        with_geometry = sum(1 for block in blocks if block.get("bbox"))
        by_index[position] = {
            "page": page_indices[position],
            "chars": len("".join(chunks)),
            "text": "".join(chunks),
            "blocks": len(blocks),
            "image_blocks": image_blocks,
            "blocks_with_geometry": with_geometry,
        }
    return [by_index[position] for position in sorted(by_index)]


def run_config(pdf_path: Path, page_indices: list[int], tier: str, ocr_mode: str) -> list[dict[str, Any]]:
    """跑一个通道设置并返回逐页指标。"""
    from mineru.parser import parse

    started = time.monotonic()
    spec = f"{page_indices[0]}-{page_indices[-1]}"
    result = parse(pdf_path, tier=tier, ocr_mode=ocr_mode, page_range=spec)
    stats = page_stats(result, page_indices)
    for stat in stats:
        stat["elapsed_s"] = round(time.monotonic() - started, 1)
    return stats


def run_adaptive(pdf_path: Path, page_indices: list[int], tier: str, layer: dict[int, int]) -> list[dict[str, Any]]:
    """按页选模式的仿真：文本层有字走 txt，没有走 ocr，连续同模式的页合成一段。"""
    runs: list[tuple[str, list[int]]] = []
    for index in page_indices:
        mode = "txt" if layer.get(index, 0) > 0 else "ocr"
        if runs and runs[-1][0] == mode:
            runs[-1][1].append(index)
        else:
            runs.append((mode, [index]))
    stats: list[dict[str, Any]] = []
    for mode, group in runs:
        print(f"    adaptive 段 {group[0]}-{group[-1]} -> ocr_mode={mode}", file=sys.stderr)
        stats.extend(run_config(pdf_path, group, tier, mode))
    return stats


def compare(stats: list[dict[str, Any]], reference: list[dict[str, Any]], layer: dict[int, int]) -> dict[str, Any]:
    """相对参照的还原度指标。"""
    ref_by_page = {item["page"]: item for item in reference}
    ratios: list[float] = []
    vector_pages = [item for item in stats if layer.get(item["page"], 0) > 0]
    scanned_pages = [item for item in stats if layer.get(item["page"], 0) == 0]
    for item in stats:
        ref_text = ref_by_page.get(item["page"], {}).get("text", "")
        if not ref_text and not item["text"]:
            ratios.append(1.0)
            continue
        if not ref_text or not item["text"]:
            ratios.append(0.0)
            continue
        ratios.append(difflib.SequenceMatcher(None, ref_text, item["text"]).ratio())
    return {
        "chars": sum(item["chars"] for item in stats),
        "reference_chars": sum(item["chars"] for item in reference),
        "text_layer_chars": sum(layer.get(item["page"], 0) for item in stats),
        "vector_chars": sum(item["chars"] for item in vector_pages),
        "vector_layer_chars": sum(layer.get(item["page"], 0) for item in vector_pages),
        "scanned_chars": sum(item["chars"] for item in scanned_pages),
        "empty_pages": sum(1 for item in stats if item["chars"] == 0),
        "blocks": sum(item["blocks"] for item in stats),
        "image_blocks": sum(item["image_blocks"] for item in stats),
        "order_ratio": round(statistics.fmean(ratios), 4) if ratios else 0.0,
        "elapsed_s": max((item.get("elapsed_s", 0) for item in stats), default=0),
    }


def main() -> int:
    """解析参数、跑配置矩阵并打印可比表。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("--pages", default="")
    parser.add_argument("--config", action="append", default=[], help="tier:ocr_mode，可重复")
    parser.add_argument("--adaptive", action="store_true", help="追加按页选模式的仿真段")
    parser.add_argument("--adaptive-tier", default="flash")
    parser.add_argument("--reference", default="", help="参照配置名，默认取第一个")
    parser.add_argument("--json", default="", help="可选：把逐页明细写成 JSON")
    args = parser.parse_args()

    pdf_path = Path(args.pdf)
    with pdfium.PdfDocument(str(pdf_path)) as doc:
        page_count = len(doc)
    page_indices = _parse_range(args.pages, page_count)
    layer = text_layer_chars(pdf_path, page_indices)
    print(f"文件 {pdf_path.name} 共 {page_count} 页，本次 {page_indices[0]}-{page_indices[-1]} 共 {len(page_indices)} 页")
    print(f"其中带文本层 {sum(1 for value in layer.values() if value)} 页，无文本层 {sum(1 for value in layer.values() if not value)} 页")

    results: dict[str, list[dict[str, Any]]] = {}
    for spec in args.config:
        tier, _, mode = spec.partition(":")
        print(f"  运行 {spec} …", file=sys.stderr)
        results[spec] = run_config(pdf_path, page_indices, tier, mode or "auto")
    if args.adaptive:
        name = f"{args.adaptive_tier}:adaptive"
        print(f"  运行 {name} …", file=sys.stderr)
        results[name] = run_adaptive(pdf_path, page_indices, args.adaptive_tier, layer)

    reference_name = args.reference or next(iter(results))
    reference = results[reference_name]
    print(f"\n参照 = {reference_name}（扫描页没有客观真值，参照只是实测最好的一列，不当成真值）\n")
    header = f"{'配置':<22}{'总字符':>9}{'矢量段':>9}{'/文本层':>9}{'扫描段':>9}{'空页':>6}{'块':>7}{'图块':>7}{'顺序':>8}{'秒':>7}"
    print(header)
    for name, stats in results.items():
        row = compare(stats, reference, layer)
        layer_hit = f"{row['vector_chars']}/{row['vector_layer_chars']}" if row["vector_layer_chars"] else "-"
        print(
            f"{name:<22}{row['chars']:>9}{row['vector_chars']:>9}{layer_hit:>9}"
            f"{row['scanned_chars']:>9}{row['empty_pages']:>6}{row['blocks']:>7}"
            f"{row['image_blocks']:>7}{row['order_ratio']:>8}{row['elapsed_s']:>7}"
        )
    if args.json:
        Path(args.json).write_text(json.dumps({"pages": results, "layer": layer}, ensure_ascii=False), encoding="utf-8")
        print(f"逐页明细 -> {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
