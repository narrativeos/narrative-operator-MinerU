#!/usr/bin/env python3
# Copyright (c) Opendatalab. All rights reserved.
"""上游 Tasks 面对齐门禁（ADR-0041 P4）。

被整文件跳过的上游 Tasks 测试里，每一条差异此前都只能靠人临时解禁去数——这几轮里正是这个
做法出过错：拿两次运行的**总数**相比造出假回归，还有一次文档改动被探针脚本的恢复动作抹掉、
commit message 因此失实。这个脚本把「数一遍」变成机器活：

* 用 ``MINERU_PARITY_PROBE=1`` 把延后的那几个文件**放开来跑**（conftest 认这个开关）；
* 按**测试身份**（``文件::用例[参数]``）记录失败集合，而不是按计数——计数会因参数化变体在
  xdist 下的分布不同而漂移；
* 与 ``tests/unittest/parity_baseline.json`` 比对，出现新增失败或新增转绿都算 drift。

新增失败要修；新增转绿要更新基线并顺手看是不是某条差异该从 ADR 的延后清单里划掉。

用法：

    .venv/bin/python scripts/ci/check_tasks_parity.py            # 校验
    .venv/bin/python scripts/ci/check_tasks_parity.py --update    # 重写基线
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
BASELINE = REPO_ROOT / "tests" / "unittest" / "parity_baseline.json"
PROBE_ENV = "MINERU_PARITY_PROBE"


def _probe_targets() -> list[str]:
    """从 conftest 读延后文件名，避免两处清单各写一份。"""
    sys.path.insert(0, str(REPO_ROOT / "tests" / "unittest"))
    import conftest  # noqa: PLC0415

    return [f"tests/unittest/{module}.py" for module in conftest.PARITY_PROBE_MODULES]


def _run_probe(target: list[str], workers: int) -> dict[str, Any]:
    """跑一轮探针，返回失败身份集合与计数。"""
    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as handle:
        report = Path(handle.name)
    env = {**os.environ, PROBE_ENV: "1"}
    command = [sys.executable, "-m", "pytest", *target, "-q", "-n", str(workers), "--no-cov", f"--junitxml={report}"]
    try:
        subprocess.run(command, cwd=REPO_ROOT, env=env, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        root = ET.parse(report).getroot()
        failures: list[str] = []
        passed = 0
        for case in root.iter("testcase"):
            module = (case.get("classname") or "").split(".")[-1] or "?"
            identity = f"{module}::{case.get('name', '?')}"
            if case.find("failure") is not None or case.find("error") is not None:
                failures.append(identity)
            elif case.find("skipped") is None:
                passed += 1
        return {"failed": sorted(failures), "passed": passed}
    finally:
        report.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="用本轮结果重写基线")
    parser.add_argument("-n", "--workers", type=int, default=8)
    args = parser.parse_args()

    result = _run_probe(_probe_targets(), args.workers)
    if args.update:
        payload = json.dumps({"failed": result["failed"], "passed": result["passed"]}, indent=2, ensure_ascii=False)
        BASELINE.write_text(payload + "\n", encoding="utf-8")
        print(f"baseline written: {len(result['failed'])} failing, {result['passed']} passing")
        return 0

    if not BASELINE.is_file():
        print("no baseline; run with --update first")
        return 2
    stored = json.loads(BASELINE.read_text(encoding="utf-8"))
    before, after = set(stored["failed"]), set(result["failed"])
    new_failures, newly_passing = sorted(after - before), sorted(before - after)
    print(f"failing {len(after)} (baseline {len(before)}) | passing {result['passed']} (baseline {stored.get('passed', '?')})")
    for identity in new_failures:
        print(f"  NEW FAILURE  {identity}")
    for identity in newly_passing:
        print(f"  NOW PASSING  {identity}")
    if new_failures or newly_passing:
        print("drift: 修新增失败；对新增转绿执行 --update 并检查 ADR 延后清单是否该缩短")
        return 1
    print("parity gate: no drift")
    return 0


if __name__ == "__main__":
    sys.exit(main())
