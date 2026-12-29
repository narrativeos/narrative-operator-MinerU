"""构建 OmniDocBench v1.7 冻结回归子集（确定性分层抽样）+ GT 切片 + manifest。

抽样口径（写进 manifest，作为 CI 抽查子集的口径说明）：
- 分层键：page_attribute.subset × page_attribute.language（覆盖 v1.7 全部 4 个
  subset 与全部语言档）；按全集比例分配名额，逐层按 image_path 排序后用
  random.Random(seed) 抽取 —— 同一 seed + 同一 GT 文件必得同一子集。
- 保底：含表格页 ≥ --min-table、含行间公式页 ≥ --min-formula（不足则从未选页
  中按同样确定性顺序补足），保证表格/公式/阅读序分项在子集上有样本量。
- 不做页面难度加权：难度分布继承全集（subset 标签即官方难度分层）。

产出（eval/omnidocbench/subset/，manifest 入库、图像不入库）：
- manifest.json            页面清单 + 每页 sha256 + 口径元数据
- OmniDocBench_subset.json 子集 GT 切片（供 omnidocbench-eval 直接消费）

用法：
    python make_subset.py [--pages 120] [--seed 20261216] [--data-dir data]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark import benchmark_meta, read_gt, sha256_file  # noqa: E402

TABLE_CATEGORY = "table"
FORMULA_CATEGORY = "equation_isolated"


def _page_key(entry: dict[str, Any]) -> tuple[str, str]:
    attr = entry["page_info"]["page_attribute"]
    return (attr.get("subset", "unknown"), attr.get("language", "unknown"))


def _has_table(entry: dict[str, Any]) -> bool:
    return any(d.get("category_type") == TABLE_CATEGORY for d in entry["layout_dets"])


def _has_formula(entry: dict[str, Any]) -> bool:
    return any(d.get("category_type") == FORMULA_CATEGORY for d in entry["layout_dets"])


def build_subset(
    entries: list[dict[str, Any]],
    n_pages: int,
    seed: int,
    min_table: int,
    min_formula: int,
) -> list[dict[str, Any]]:
    """确定性分层抽样。返回选中条目的 image_path 列表。"""
    rng = random.Random(seed)
    by_stratum: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for entry in entries:
        by_stratum[_page_key(entry)].append(entry)
    for bucket in by_stratum.values():
        bucket.sort(key=lambda e: e["page_info"]["image_path"])

    strata = sorted(by_stratum.keys())
    total = len(entries)
    quotas: dict[tuple[str, str], int] = {}
    assigned = 0
    for idx, key in enumerate(strata):
        if idx == len(strata) - 1:
            quota = n_pages - assigned  # 余数给最后一个层，保证总数精确
        else:
            quota = round(n_pages * len(by_stratum[key]) / total)
            quota = max(quota, 1)
            quota = min(quota, len(by_stratum[key]))
        quotas[key] = quota
        assigned += quota

    chosen: list[dict[str, Any]] = []
    for key in strata:
        pool = list(by_stratum[key])
        take = min(quotas[key], len(pool))
        picks = rng.sample(pool, take)
        chosen.extend(picks)

    chosen_paths = {e["page_info"]["image_path"] for e in chosen}
    rest = [e for e in entries if e["page_info"]["image_path"] not in chosen_paths]
    rest.sort(key=lambda e: e["page_info"]["image_path"])

    def top_up(predicate, target: int) -> None:
        have = sum(1 for e in chosen if predicate(e))
        for entry in rest:
            if have >= target:
                break
            if predicate(entry) and entry["page_info"]["image_path"] not in chosen_paths:
                chosen.append(entry)
                chosen_paths.add(entry["page_info"]["image_path"])
                have += 1

    top_up(_has_table, min_table)
    top_up(_has_formula, min_formula)
    chosen.sort(key=lambda e: e["page_info"]["image_path"])
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="GT 所在目录")
    parser.add_argument("--out-dir", type=Path, default=Path("subset"))
    parser.add_argument("--pages", type=int, default=120)
    parser.add_argument("--seed", type=int, default=20261216)
    parser.add_argument("--min-table", type=int, default=30)
    parser.add_argument("--min-formula", type=int, default=30)
    args = parser.parse_args()

    gt_path = args.data_dir / "OmniDocBench.json"
    if not gt_path.exists():
        print(f"missing GT: {gt_path} (run download_assets.py first)", file=sys.stderr)
        return 2
    gt_sha = sha256_file(gt_path)
    entries = read_gt(gt_path)
    chosen = build_subset(entries, args.pages, args.seed, args.min_table, args.min_formula)

    chosen_paths = [e["page_info"]["image_path"] for e in chosen]
    chosen_set = set(chosen_paths)
    gt_slice = [e for e in entries if e["page_info"]["image_path"] in chosen_set]

    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    gt_slice_path = out_dir / "OmniDocBench_subset.json"
    with open(gt_slice_path, "w", encoding="utf-8") as fh:
        json.dump(gt_slice, fh, ensure_ascii=False, indent=1)

    lock: dict[str, str] = {}
    lock_path = args.data_dir / "assets_lock.json"
    if lock_path.exists():
        with open(lock_path, encoding="utf-8") as fh:
            lock = json.load(fh)

    pages = []
    for entry in chosen:
        relpath = entry["page_info"]["image_path"]
        local = args.data_dir / "images" / relpath
        digest = lock.get(relpath)
        if digest is None and local.exists():
            digest = sha256_file(local)
        pages.append(
            {
                "image_path": relpath,
                "sha256": digest,
                "page_attribute": entry["page_info"]["page_attribute"],
                "has_table": _has_table(entry),
                "has_formula": _has_formula(entry),
            }
        )

    meta = benchmark_meta(gt_sha)
    n_table = sum(1 for p in pages if p["has_table"])
    n_formula = sum(1 for p in pages if p["has_formula"])
    manifest = {
        **meta,
        "subset": {
            "name": "regression-gate",
            "pages": len(pages),
            "full_pages": len(entries),
            "seed": args.seed,
            "min_table": n_table,
            "min_formula": n_formula,
            "sampling": (
                "stratified by page_attribute.subset x language (proportional, floor 1/stratum), "
                "deterministic random.Random(seed) over image_path-sorted pools, then "
                f"deterministic top-up to >= {args.min_table} table pages and "
                f">= {args.min_formula} formula pages; difficulty distribution inherits the full set"
            ),
            "strata_coverage": sorted({str(_page_key(e)) for e in chosen}),
        },
        "pages": pages,
    }
    manifest_path = out_dir / "manifest.json"
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=1)

    print(f"subset manifest: {manifest_path} ({len(pages)} pages, {n_table} w/ table, {n_formula} w/ formula)")
    print(f"subset GT slice: {gt_slice_path} (gt_sha256 {gt_sha[:12]}...)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())