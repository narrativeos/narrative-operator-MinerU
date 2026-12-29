"""OmniDocBench v1.7 回归门：解析（MinerU 本地链路）→ 打分（omnidocbench-eval）→ 对照基线。

两阶段，可分开跑（解析在 GPU 机、打分可在装了 omnidocbench-eval 的任一 3.10-3.11 环境）：

    # 1) 解析：对范围内每页图像跑 MinerU（默认 basic 档=本地小模型链路，
    #    即榜单口径的 MinerU-Pipeline 对应物），产出 <stem>.md
    python run_eval.py parse --data-dir data --tier basic [--scope subset|full]

    # 2) 打分：调用独立环境的 omnidocbench-eval 出分项表，--gate 时对照基线
    python run_eval.py score --data-dir data \
        --eval-python /path/to/odbeval-venv/bin/python \
        --eval-repo /path/to/OmniDocBench [--gate baseline.json] [--tol ...]

分数表标注（主人的规则：名称+版本+来源+sha）由 benchmark.py 统一供给。
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark import (  # noqa: E402
    benchmark_meta,
    label_header,
    sha256_file,
)

HERE = Path(__file__).resolve().parent
DEFAULT_TOLERANCE = {
    # 分项容忍度：编辑距离类是“越低越好”，TEDS/CDM 是“越高越好”。
    "text_edit": 0.005,
    "table_teds": 1.0,
    "formula_cdm": 1.0,
    "reading_order_edit": 0.005,
    "overall": 0.5,
}


# ---------------------------------------------------------------- parsing


def _pipeline_identity() -> dict[str, Any]:
    import mineru  # noqa: PLC0415

    from mineru.version import __version__  # noqa: PLC0415

    commit = ""
    repo_root = Path(mineru.__file__).resolve().parent.parent
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            commit = result.stdout.strip()
    except Exception:  # noqa: BLE001 - commit 只是标注，拿不到不阻塞
        pass
    return {
        "name": "MinerU (narrative-operator fork)",
        "version": __version__,
        "commit": commit,
    }


def _parse_phase(args: argparse.Namespace) -> int:
    from mineru.parser import parse  # noqa: PLC0415 - 重依赖在函数体内按需导入

    data_dir: Path = args.data_dir
    preds_dir: Path = args.preds_dir
    preds_dir.mkdir(parents=True, exist_ok=True)

    if args.scope == "subset":
        manifest_path = HERE / "subset" / "manifest.json"
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)
        pages = [p["image_path"] for p in manifest["pages"]]
        scope_note = f"subset ({len(pages)} pages, seed={manifest['subset']['seed']})"
    else:
        with open(data_dir / "OmniDocBench.json", encoding="utf-8") as fh:
            gt = json.load(fh)
        pages = [e["page_info"]["image_path"] for e in gt]
        scope_note = f"full ({len(pages)} pages)"

    if args.shard:
        shard_i, shard_n = (int(x) for x in args.shard.split("/"))
        pages = [p for idx, p in enumerate(pages) if idx % shard_n == shard_i]
        scope_note += f" shard={shard_i}/{shard_n}"

    # 核对锁：解析过的页必须与 manifest sha 一致
    lock: dict[str, str] = {}
    lock_path = data_dir / "assets_lock.json"
    if lock_path.exists():
        with open(lock_path, encoding="utf-8") as fh:
            lock = json.load(fh)

    identity = _pipeline_identity()
    meta = {
        **benchmark_meta(),
        "scope": scope_note,
        "tier": args.tier,
        "ocr_mode": args.ocr_mode,
        "pipeline": identity,
        "host": platform.node(),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    state_path = preds_dir / "_run_state.json"
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=1)

    images_dir = data_dir / "images"
    skipped = 0
    t0 = time.time()
    for idx, relpath in enumerate(pages, 1):
        stem = Path(relpath).stem
        out_path = preds_dir / f"{stem}.md"
        locked = lock.get(relpath)
        if locked:
            actual = sha256_file(images_dir / relpath)
            if actual != locked:
                print(f"sha mismatch {relpath}: lock={locked[:12]} actual={actual[:12]}", file=sys.stderr)
                return 2
        if out_path.exists() and out_path.stat().st_size > 0 and not args.force:
            skipped += 1
            continue
        image_path = images_dir / relpath
        t_page = time.time()
        result = parse(image_path, tier=args.tier, ocr_mode=args.ocr_mode, image_analysis=False)
        # 原子写入：两个解析进程（full 与 subset）共享 preds 目录时不会互相撞出半截文件。
        tmp_out = out_path.with_suffix(out_path.suffix + ".part")
        tmp_out.write_text(result.markdown(), encoding="utf-8")
        tmp_out.rename(out_path)
        elapsed = time.time() - t0
        eta = elapsed / idx * (len(pages) - idx)
        print(
            f"[{idx}/{len(pages)}] {relpath} {time.time() - t_page:.1f}s (skipped_so_far={skipped}, eta={eta / 60:.0f}min)",
            flush=True,
        )
    print(f"parse done: {len(pages)} pages, {skipped} resumed from cache")
    return 0


# ---------------------------------------------------------------- scoring


def _render_config(args: argparse.Namespace, preds_dir: Path) -> Path:
    import yaml  # noqa: PLC0415

    template = HERE / "end2end_gate.yaml"
    with open(template, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    task = cfg["end2end_eval"]
    if args.scope == "subset":
        task["dataset"]["ground_truth"]["data_path"] = str((HERE / "subset" / "OmniDocBench_subset.json").resolve())
    else:
        task["dataset"]["ground_truth"]["data_path"] = str((args.data_dir / "OmniDocBench.json").resolve())
    # 评测进程 cwd 在 result 子目录，必须全部绝对路径。
    task["dataset"]["prediction"]["data_path"] = str(preds_dir.resolve())
    out_path = (preds_dir / "gate_config.yaml").resolve()
    with open(out_path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(cfg, fh, sort_keys=False, allow_unicode=True)
    return out_path


def _score_phase(args: argparse.Namespace) -> int:
    preds_dir: Path = args.preds_dir
    if not preds_dir.exists():
        print(f"missing predictions: {preds_dir} (run parse first)", file=sys.stderr)
        return 2
    md_count = len(list(preds_dir.glob("*.md")))
    if md_count == 0:
        print(f"no prediction markdown under {preds_dir}", file=sys.stderr)
        return 2
    config_path = _render_config(args, preds_dir)
    results_dir = preds_dir / "result"
    results_dir.mkdir(parents=True, exist_ok=True)

    # src/cli.py 是再导出模块（无 __main__ 块），用 -c 入口等价于 omnidocbench-eval 命令。
    cmd = [
        args.eval_python,
        "-c",
        "from src.cli import main; main()",
        "--config",
        str(config_path),
    ]
    print("running:", " ".join(cmd), f"(cwd={results_dir})")
    proc = subprocess.run(cmd, cwd=results_dir, capture_output=True, text=True)
    sys.stdout.write(proc.stdout[-4000:])
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr[-4000:])
        return proc.returncode

    # save_name 与官方 build_save_name 一致：<preds 目录名>_<match_method>
    save_name = f"{preds_dir.name}_quick_match"
    metric_path = results_dir / "result" / f"{save_name}_metric_result.json"
    if not metric_path.exists():
        candidates = sorted(results_dir.glob("result/*_metric_result.json"))
        if not candidates:
            print(f"missing metric result under {results_dir}", file=sys.stderr)
            return 2
        metric_path = candidates[0]
    with open(metric_path, encoding="utf-8") as fh:
        raw = json.load(fh)

    scores = _extract_scores(raw)
    # 解析阶段写的 _run_state.json 带 pipeline/host 标注，打分表要用同一标注。
    run_state: dict[str, Any] = {}
    state_path = preds_dir / "_run_state.json"
    if state_path.exists():
        with open(state_path, encoding="utf-8") as fh:
            run_state = json.load(fh)
    report = {
        **benchmark_meta(),
        "scope": args.scope,
        "match_method": "quick_match",
        "pipeline": run_state.get("pipeline", {}),
        "host": run_state.get("host", ""),
        "tier": run_state.get("tier", ""),
        "parse_started_at": run_state.get("started_at", ""),
        "scores": scores,
        "eval": {
            "repo": args.eval_repo,
            "commit": _git_commit(Path(args.eval_repo)),
            "python": args.eval_python,
            "cdm_available": "formula_cdm" in scores,
        },
    }
    out_json = preds_dir / "results.json"
    with open(out_json, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)

    _print_table(report, scores)
    print(f"\nresults written: {out_json}")

    if args.gate:
        return _gate(report, Path(args.gate), args.tol)
    return 0


def _git_commit(repo: Path) -> str:
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, timeout=10)
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def _extract_scores(raw: dict[str, Any]) -> dict[str, float]:
    """从 omnidocbench-eval 的 metric_result.json 提取分项分。

    聚合键随评测器实现而异（Edit_dist 用 ALL_page_avg，TEDS/CDM 用 all），
    这里按候选键顺序取第一个可用值。
    """

    def _to_float(value: Any) -> float | None:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return None
        return result if result == result else None  # NaN

    def _get(section: str, metric: str, keys: list[str]) -> float | None:
        node = raw.get(section, {}).get("all", {}).get(metric, {})
        for key in keys:
            value = _to_float(node.get(key))
            if value is not None:
                return value
        return None

    scores: dict[str, float] = {}
    text_edit = _get("text_block", "Edit_dist", ["ALL_page_avg", "all"])
    table_teds = _get("table", "TEDS", ["all", "ALL"])
    cdm = _get("display_formula", "CDM", ["all", "ALL"])
    reading_order = _get("reading_order", "Edit_dist", ["ALL_page_avg", "all"])
    if text_edit is not None:
        scores["text_edit"] = text_edit
    if table_teds is not None:
        # 榜单口径：TEDS/CDM 以 0-100 计，编辑距离保持 0-1。
        scores["table_teds"] = table_teds * 100.0
    if cdm is not None:
        scores["formula_cdm"] = cdm * 100.0
    if reading_order is not None:
        scores["reading_order_edit"] = reading_order
    if text_edit is not None and table_teds is not None and cdm is not None:
        scores["overall"] = ((1 - text_edit) * 100 + table_teds * 100 + cdm * 100) / 3
    return scores


def _print_table(report: dict[str, Any], scores: dict[str, float]) -> None:
    for line in label_header(
        {
            "scope": report["scope"],
            "pipeline": f"{report.get('pipeline', {}).get('name', 'n/a')} "
            f"{report.get('pipeline', {}).get('version', '?')} "
            f"tier={report.get('tier', '?')}",
            "match": report["match_method"],
            "cdm": "available" if report["eval"]["cdm_available"] else "NOT available (CDM_plain exported)",
        }
    ):
        print(line)
    order = [
        ("overall", "Overall", "+"),
        ("text_edit", "Text EditDist", "-"),
        ("table_teds", "Table TEDS", "+"),
        ("formula_cdm", "Formula CDM", "+"),
        ("reading_order_edit", "ReadingOrder EditDist", "-"),
    ]
    print(f"{'metric':<24}{'score':>10}")
    for key, label, _ in order:
        if key in scores:
            print(f"{label:<24}{scores[key]:>10.4f}")


def _gate(report: dict[str, Any], baseline_path: Path, tol_arg: str | None) -> int:
    with open(baseline_path, encoding="utf-8") as fh:
        baseline = json.load(fh)
    # 按报告 scope 选对照：subset 报告对 gate_baseline（CI 子集基准），
    # full 报告对 reproduced（全量复测基准）；缺失时互相回退。
    scope = str(report.get("scope", ""))
    if scope.startswith("subset"):
        ref_block = baseline.get("gate_baseline") or baseline.get("reproduced") or baseline
    else:
        ref_block = baseline.get("reproduced") or baseline.get("gate_baseline") or baseline
    ref = ref_block["scores"]
    ref_scope = ref_block.get("scope", "?")
    tolerance = dict(DEFAULT_TOLERANCE)
    if tol_arg:
        for item in tol_arg.split(","):
            key, _, value = item.partition("=")
            tolerance[key.strip()] = float(value)

    scores = report["scores"]
    failures: list[str] = []
    print(f"\n--- gate check vs baseline ({ref_scope}) ---")
    for key in ("overall", "text_edit", "table_teds", "formula_cdm", "reading_order_edit"):
        if key not in ref or key not in scores:
            continue
        tol = tolerance.get(key, 0.0)
        if key in ("text_edit", "reading_order_edit"):
            ok = scores[key] <= ref[key] + tol
            print(f"{key:<24} {scores[key]:.4f}  vs {ref[key]:.4f} +{tol}  {'PASS' if ok else 'FAIL'}")
        else:
            ok = scores[key] >= ref[key] - tol
            print(f"{key:<24} {scores[key]:.4f}  vs {ref[key]:.4f} -{tol}  {'PASS' if ok else 'FAIL'}")
        if not ok:
            failures.append(key)
    if failures:
        print(f"GATE FAIL: {', '.join(failures)}")
        return 1
    print("GATE PASS")
    return 0


# ---------------------------------------------------------------- cli


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="phase", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", type=Path, default=HERE / "data")
    common.add_argument("--preds-dir", type=Path, default=None, help="预测输出目录（默认 <data-dir>/preds）")
    common.add_argument("--scope", choices=["subset", "full"], default="subset")

    p_parse = sub.add_parser("parse", parents=[common])
    p_parse.add_argument("--tier", default="basic", help="MinerU 档位；86.47 复现口径=basic（本地小模型链路）")
    p_parse.add_argument("--ocr-mode", dest="ocr_mode", default="auto")
    p_parse.add_argument("--force", action="store_true", help="重解析已缓存页")
    p_parse.add_argument("--shard", default=None, help="分片 i/N（页序号取模），多进程共享 preds 目录提速")

    p_score = sub.add_parser("score", parents=[common])
    p_score.add_argument("--eval-python", default="omnidocbench-eval-python", help="装了 omnidocbench-eval 的 python 解释器")
    p_score.add_argument("--eval-repo", default=str(HERE / "omnidocbench"), help="OmniDocBench 代码仓路径")
    p_score.add_argument("--gate", default=None, help="baseline.json 路径；给出则做回归门判定")
    p_score.add_argument("--tol", default=None, help="覆盖容忍度，如 text_edit=0.01,overall=1.0")

    args = parser.parse_args()
    if args.preds_dir is None:
        args.preds_dir = args.data_dir / "preds"

    if args.phase == "parse":
        return _parse_phase(args)
    return _score_phase(args)


if __name__ == "__main__":
    raise SystemExit(main())
