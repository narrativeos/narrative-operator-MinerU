#!/usr/bin/env python3
# Copyright (c) Opendatalab. All rights reserved.
"""DocVortex 补丁体检（ADR-0039 D6 / backlog D-16）。

`block_id` 填充与 EPUB 指纹剔除由 `narrativeos/DocVortex` 的补丁分支长期维护，**不提上游 PR**。
这类安排最容易坏在"上游发了新版本、pin 抬了、补丁里的两处必须跟随的点没人复核"——而它坏掉是
静默的：`block_id` 不再填充时 MinerU 仍然跑，epub 的 `urn:uuid` 则会随 schema 字段变化漂移。

这个脚本把 D6 里"必须复核的两处"变成机器检查：

1. pyproject 里 pin 的 commit == 已安装 docvortex 的来源 commit（防止装了旧包或改了 pin 没重装）；
2. 已安装的包里那两处**确实存在**，用的是可 grep 的锚点而不是行号。

用法（在项目根目录）：

    .venv/bin/python scripts/ci/check_docvortex_patch.py            # 体检
    .venv/bin/python scripts/ci/check_docvortex_patch.py --pin <sha> # 临时改 pin 做自检
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = REPO_ROOT / "pyproject.toml"

# 补丁必须落在这些位置。用锚点而非行号：行号每次 rebase 都会动，锚点漂移才是要报警的东西。
REQUIRED_POINTS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "postprocess/visual.py",
        ("regroup_visual_blocks", '"block_id"'),
        "视觉块重组处必须继承 block_id，缺了就没有生产者记账（重组后父块丢失标识）",
    ),
    (
        "render/_internal/epub/renderer.py",
        ("_drop_block_ids", "urn:uuid"),
        "EPUB 内容指纹必须剔除 block_id，否则每个 epub 的 urn:uuid 会随记账字段变化而漂移",
    ),
)


def pinned_commit() -> str:
    """从 pyproject 的 git pin 里取 commit sha。"""
    data: dict[str, Any] = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    for requirement in data.get("project", {}).get("dependencies", []):
        match = re.search(r"docvortex\s*@\s*git\+[^@]+@([0-9a-f]{7,40})", str(requirement), re.IGNORECASE)
        if match:
            return match.group(1).lower()
    raise SystemExit("pyproject 里找不到 docvortex 的 git pin；这条检查的前提是 pin 到 commit。")


def installed_source(package: Path) -> dict[str, Any]:
    """读取已安装包记录的来源（pip 对 VCS 安装会写 direct_url.json）。"""
    for meta in sorted(package.parent.glob("docvortex-*.dist-info")):
        record = meta / "direct_url.json"
        if record.is_file():
            return json.loads(record.read_text(encoding="utf-8"))
    return {}


def check(pin: str, package: Path) -> list[str]:
    problems: list[str] = []
    source = installed_source(package)
    # pip 写成 vcs_info.commit_id（平铺），uv 早期写成 vcs_info.git.resolved_commit——两种都认。
    vcs = source.get("vcs_info", {})
    installed = str(vcs.get("commit_id", "") or vcs.get("git", {}).get("resolved_commit", "")).lower()
    if not installed:
        problems.append("已安装的 docvortex 没有记录来源 commit（可能是 pip 缓存或本地可编辑安装）；无法核对 pin。")
    elif not installed.startswith(pin):
        problems.append(f"pin 是 {pin[:12]}，已安装的是 {installed[:12]}——改了 pin 没重装，或装的是别的分支。")
    for relative, anchors, why in REQUIRED_POINTS:
        target = package / relative
        if not target.is_file():
            problems.append(f"{relative} 不存在——DocVortex 的结构变了，补丁的落点需要重新定位。")
            continue
        text = target.read_text(encoding="utf-8")
        missing = [anchor for anchor in anchors if anchor not in text]
        if missing:
            problems.append(f"{relative} 里缺少锚点 {' / '.join(missing)}：{why}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pin", default=None, help="覆盖 pyproject 里的 pin（自检用）")
    parser.add_argument("--package", default=None, help="覆盖 docvortex 包目录（自检用）")
    args = parser.parse_args()

    pin = (args.pin or pinned_commit()).lower()
    if args.package:
        package = Path(args.package)
    else:
        spec = importlib.util.find_spec("docvortex")
        if spec is None or not spec.submodule_search_locations:
            print("docvortex 未安装，无法体检。", file=sys.stderr)
            return 2
        package = Path(list(spec.submodule_search_locations)[0])
    print(f"pin={pin[:12]}  package={package}")
    problems = check(pin, package)
    for problem in problems:
        print(f"  [drift] {problem}")
    if problems:
        print("DocVortex 补丁体检未通过：按 ADR-0039 D6 的流程 rebase 补丁并重装，再来跑这一条。")
        return 1
    print("DocVortex 补丁体检通过：pin 与已安装来源一致，两处必须跟随的点都在。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
