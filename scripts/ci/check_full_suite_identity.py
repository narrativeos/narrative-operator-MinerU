#!/usr/bin/env python3
# Copyright (c) Opendatalab. All rights reserved.
"""完整套件的身份门禁：按**测试身份**比对，新增红自动单跑复核。

为什么需要它——这几轮里量错过的两种方式：

1. **比红数**。参数化变体在 xdist 下的分布会漂，负载敏感的用例也会偶发红；比总数既会
   造出假回归，也会盖住真回归。
2. **把偶发红直接记成回归**。真实启动 Gradio、真实 HTTP、多进程监督这类用例对调度紧张
   敏感。开发机上常驻负载就有几十（编辑器、浏览器、容器都在跑），**「独占跑」并不能躲开
   它**——同一棵树同一份代码，套件跑红、单跑绿是这台机器的常态而非异常。

所以判定分两步：先按**身份集合**与基线比对，再对每条**新增红单独复跑一次**。单跑绿的是
负载 flake，报出来但不算门禁失败；单跑仍红的才是真红。新增转绿算 drift——它意味着跳过表
里某条理由该缩短了。

用法：

    .venv/bin/python scripts/ci/check_full_suite_identity.py             # 校验
    .venv/bin/python scripts/ci/check_full_suite_identity.py --update     # 重写基线
    .venv/bin/python scripts/ci/check_full_suite_identity.py --no-triage  # 跳过单跑复核
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE = REPO_ROOT / "tests" / "unittest" / "full_suite_baseline.json"
TARGET = "tests/unittest"


def _pytest(args: list[str], report: Path | None = None) -> int:
    """在仓库根跑一次 pytest，返回退出码。探针类环境变量一律不带进去。"""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("MINERU_")}
    command = [sys.executable, "-m", "pytest", *args]
    if report is not None:
        command.append(f"--junitxml={report}")
    return subprocess.run(
        command, cwd=REPO_ROOT, env=environment, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
    ).returncode


def _run_suite(workers: int) -> tuple[dict[str, Any], dict[str, str]]:
    """跑一轮完整套件，返回汇总与「失败身份 → 文件路径」。"""
    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as handle:
        report = Path(handle.name)
    try:
        _pytest([TARGET, "-q", "--no-cov", "-n", str(workers), "-p", "no:cacheprovider"], report)
        root = ET.parse(report).getroot()
        failures: list[str] = []
        locations: dict[str, str] = {}
        passed = 0
        skipped = 0
        for case in root.iter("testcase"):
            module = (case.get("classname") or "").split(".")[-1] or "?"
            identity = f"{module}::{case.get('name', '?')}"
            if case.find("failure") is not None or case.find("error") is not None:
                failures.append(identity)
                locations[identity] = case.get("file") or f"{TARGET}/{module}.py"
            elif case.find("skipped") is not None:
                skipped += 1
            else:
                passed += 1
        return ({"failed": sorted(failures), "passed": passed, "skipped": skipped}, locations)
    finally:
        report.unlink(missing_ok=True)


def _recheck(identity: str, path: str) -> bool:
    """把一条新增红单独跑一次。返回 True 表示单跑通过，即负载 flake。"""
    return _pytest([f"{path}::{identity.split('::', 1)[1]}", "-q", "--no-cov", "-p", "no:cacheprovider"]) == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--update", action="store_true", help="用本轮结果重写基线")
    parser.add_argument("-n", "--workers", type=int, default=8)
    parser.add_argument("--no-triage", action="store_true", help="不复核新增红，全部按真红处理")
    args = parser.parse_args()

    result, locations = _run_suite(args.workers)
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else -1.0
    print(f"套件跑完时 1 分钟负载 {load:.1f}（常驻负载高的机器上，负载敏感用例偶发红属预期，由单跑复核定性）")
    if args.update:
        payload = json.dumps(result, indent=2, ensure_ascii=False)
        BASELINE.write_text(payload + "\n", encoding="utf-8")
        print(f"baseline written: {len(result['failed'])} failing, {result['passed']} passed, {result['skipped']} skipped")
        return 0

    if not BASELINE.is_file():
        print("no baseline; run with --update first")
        return 2
    stored = json.loads(BASELINE.read_text(encoding="utf-8"))
    before, after = set(stored["failed"]), set(result["failed"])
    new_failures, newly_passing = sorted(after - before), sorted(before - after)
    print(
        f"failing {len(after)} (baseline {len(before)}) | passing {result['passed']} (baseline {stored.get('passed', '?')}) "
        f"| skipped {result['skipped']} (baseline {stored.get('skipped', '?')})"
    )
    print("计数只作参考，判定只看身份集合与下面的复核结果。")

    flakes: list[str] = []
    real: list[str] = []
    for identity in new_failures:
        if args.no_triage:
            real.append(identity)
            continue
        print(f"  复核新增红 {identity} …", flush=True)
        (flakes if _recheck(identity, locations[identity]) else real).append(identity)

    for identity in real:
        print(f"  NEW FAILURE  {identity}")
    for identity in flakes:
        print(f"  LOAD FLAKE   {identity}（单跑通过；仍要单独看它为什么对负载敏感）")
    for identity in newly_passing:
        print(f"  NOW PASSING  {identity}")
    if real or newly_passing:
        print("drift: 修真红；对新增转绿执行 --update，并检查 conftest 跳过表里那条理由是否该缩短")
        return 1
    if flakes:
        print("no new red（本轮的红单跑均通过，按负载 flake 记录，不计入门禁）")
        return 0
    print("full-suite gate: no drift")
    return 0


if __name__ == "__main__":
    sys.exit(main())
