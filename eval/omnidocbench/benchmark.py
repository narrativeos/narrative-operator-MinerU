"""OmniDocBench v1.7 基准常量与标注（分数表唯一来源）。

每张分数表必须带：基准名称 + 版本 + 来源 + 数据 sha256。
这里集中定义，run_eval.py / make_subset.py / 报告全部从这里取。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

BENCHMARK_NAME = "OmniDocBench"
BENCHMARK_VERSION = "v1.7"
# 来源：HuggingFace 数据集 opendatalab/OmniDocBench（评测代码仓 opendatalab/OmniDocBench main）。
HF_DATASET_REPO = "opendatalab/OmniDocBench"
HF_DATASET_COMMIT = "aa1ee96d106dbe53d0ae59474d75c6e6d9b53fec"
EVAL_REPO = "opendatalab/OmniDocBench"
GT_FILENAME = "OmniDocBench.json"
# 下载时实测的 GT 标注文件 sha256（v1.7，1651 页）。download_assets.py 下载后核对。
GT_SHA256 = "a45cd84b04ad8b793e775089640e6b681209abea33ead54c1828ddca35fae496"
FULL_PAGES = 1651
# 官方 Overall 口径（v1.7 榜单 README）：((1−TextEd)×100 + TEDS + CDM) / 3
OVERALL_FORMULA = "(1 - text_edit) * 100 + table_teds + formula_cdm) / 3"


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def label_header(extra: dict[str, Any] | None = None) -> list[str]:
    """分数表标注头：名称 + 版本 + 来源 + 数据 sha。"""
    lines = [
        f"benchmark: {BENCHMARK_NAME} {BENCHMARK_VERSION}",
        f"source: HuggingFace {HF_DATASET_REPO} @ {HF_DATASET_COMMIT[:12]}",
        f"gt_sha256: {GT_SHA256}",
    ]
    for key, value in (extra or {}).items():
        lines.append(f"{key}: {value}")
    return lines


def benchmark_meta(gt_sha256: str | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "name": BENCHMARK_NAME,
        "version": BENCHMARK_VERSION,
        "source": f"HuggingFace {HF_DATASET_REPO}",
        "hf_commit": HF_DATASET_COMMIT,
        "gt_sha256": gt_sha256 or GT_SHA256,
        "overall_formula": OVERALL_FORMULA,
    }
    return meta


def read_gt(path: str | Path) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)