#!/usr/bin/env python3
# Copyright (c) Opendatalab. All rights reserved.
"""DocVortex 补丁体检（ADR-0039 D6 / backlog D-16）。

`block_id` 填充与 EPUB 指纹剔除由 `narrativeos/DocVortex` 的补丁分支长期维护，**不提上游 PR**。
这类安排最容易坏在"上游发了新版本、pin 抬了、补丁里的两处必须跟随的点没人复核"——而它坏掉是
静默的：`block_id` 不再填充时 MinerU 仍然跑，epub 的 `urn:uuid` 则会随 schema 字段变化漂移。

这个脚本把 D6 里"必须复核的两处"变成机器检查：

1. 已安装 docvortex 的来源与 pyproject 当前 pin 一致：git 安装核对来源 commit；
   wheel 安装（已覆盖平台自产 wheel）核对 direct_url 与 pyproject 里的 wheel URL 同一条；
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


def pinned_sources() -> tuple[str, list[str]]:
    """从 pyproject 里取 docvortex 的 git pin 与 wheel 直接 URL。

    两条可能同时存在（按平台 marker 分发的 wheel + 其余平台的 git 回退）；
    体检按已安装形态选用其中一条核对，不要求两条都命中。
    """
    data: dict[str, Any] = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    pin = ""
    urls: list[str] = []
    for requirement in data.get("project", {}).get("dependencies", []):
        text = str(requirement)
        if "docvortex" not in text:
            continue
        match = re.search(r"git\+[^@]+@([0-9a-f]{7,40})", text, re.IGNORECASE)
        if match:
            pin = match.group(1).lower()
        url = re.search(r"https://\S+?\.whl", text)
        if url:
            urls.append(url.group(0))
    if not pin and not urls:
        raise SystemExit("pyproject 里找不到 docvortex 的 git pin 或 wheel URL；无法体检。")
    return pin, urls


def installed_source(package: Path) -> dict[str, Any]:
    """读取已安装包记录的来源（pip 对 VCS / 直接 URL 安装都会写 direct_url.json）。"""
    for meta in sorted(package.parent.glob("docvortex-*.dist-info")):
        record = meta / "direct_url.json"
        if record.is_file():
            return json.loads(record.read_text(encoding="utf-8"))
    return {}


def check(pin: str, wheel_urls: list[str], package: Path) -> list[str]:
    problems: list[str] = []
    source = installed_source(package)
    installed_url = str(source.get("url", ""))
    if installed_url.endswith(".whl"):
        # wheel 安装：无法离线核对 wheel 里的源 commit，能核对的是"装的这条 URL
        # 就是 pyproject 当前引用的那条"——防的是改了 URL / 建了新 Release 没重装。
        if installed_url not in wheel_urls:
            problems.append(
                f"已安装 wheel 来自 {installed_url.rsplit('/', 1)[-1]}，"
                "但 pyproject 里没有这条 wheel URL——改了依赖没重装，或装的是旧 Release。"
            )
    else:
        # git 安装：pip 写成 vcs_info.commit_id（平铺），uv 早期写成 vcs_info.git.resolved_commit——两种都认。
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

    pin, wheel_urls = pinned_sources()
    if args.package:
        package = Path(args.package)
    else:
        spec = importlib.util.find_spec("docvortex")
        if spec is None or not spec.submodule_search_locations:
            print("docvortex 未安装，无法体检。", file=sys.stderr)
            return 2
        package = Path(list(spec.submodule_search_locations)[0])
    label = args.pin or pin or "wheel-only"
    print(f"pin={label[:12]}  package={package}")
    problems = check(pin, wheel_urls, package)
    for problem in problems:
        print(f"  [drift] {problem}")
    if problems:
        print("DocVortex 补丁体检未通过：按 ADR-0039 D6 的流程 rebase 补丁并重装，再来跑这一条。")
        return 1
    print("DocVortex 补丁体检通过：安装来源与 pyproject 一致，两处必须跟随的点都在。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
