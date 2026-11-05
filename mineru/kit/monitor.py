"""MinerU 只读监控页的 CLI 面 — `mineru-kit monitor` 与 `./setup.sh monitor`。

采集与判定不在这里：快照来自 :func:`mineru.monitor.collect_snapshot`，文本渲染来自
:func:`mineru.monitor.render_view`，api-server 内置的 `/monitor` 页读的是同一份快照折算
出的 `/monitor/state`。本文件只负责命令行那一层：

- 参数解析与取值范围校验（越界一律 rc=2，不动任何服务）；
- `--once` / `--watch` / `--json` 三种输出方式（`--watch` 只做「清屏 + 重渲染」，非 TTY 直接
  拒绝，不引入 TUI 依赖）；
- 退出码：`0` 至少一个服务可达、`1` 全部不可达、`2` 参数错、`130` Ctrl+C。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Any

import typer

from ..monitor import DEFAULT_VIEW, DEFAULT_WIDTH, VIEWS, collect_snapshot, render_view

DEFAULT_INTERVAL = 2.0
INTERVAL_RANGE = (0.5, 30.0)
DEFAULT_TASKS = 8
TASKS_RANGE = (1, 50)

EXIT_OK = 0
EXIT_NO_SERVICE = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130


def stdout_is_tty() -> bool:
    """单独抽出 TTY 判定，测试不需要替换 sys.stdout。"""
    stream = sys.stdout
    return bool(stream is not None and stream.isatty())


def _clear_screen() -> None:
    # 不用 curses/blessed；Windows 走 cls，其余终端用 ANSI 清屏 + 归位。
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "cls"], shell=False, check=False)
    else:
        sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def _print_json(snapshot: dict[str, Any]) -> None:
    print(
        json.dumps(
            {"schema_version": snapshot["schema_version"], "ok": snapshot["ok"], "snapshot": snapshot}, ensure_ascii=False
        )
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mineru-kit monitor",
        description="MinerU 只读监控页：服务状态、模型、GPU、任务队列。不启动、不修改任何东西。",
    )
    parser.add_argument("--view", default=DEFAULT_VIEW, choices=list(VIEWS), help="展示哪一页")
    parser.add_argument("--once", action="store_true", help="打印一帧后退出（无 TTY 时的用法）")
    parser.add_argument("--watch", action="store_true", help="按 --interval 反复重绘同一页")
    parser.add_argument("--interval", type=float, default=float(os.getenv("MINERU_MONITOR_INTERVAL", str(DEFAULT_INTERVAL))))
    parser.add_argument("--width", type=int, default=int(os.getenv("MINERU_MONITOR_WIDTH", str(DEFAULT_WIDTH))))
    parser.add_argument("--output", choices=("human", "json"), default="human")
    parser.add_argument("--json", action="store_true", help="--output json 的别名（与 --watch 互斥）")
    parser.add_argument(
        "--tasks", type=int, default=DEFAULT_TASKS, help=f"任务列表最多显示多少条（{TASKS_RANGE[0]}-{TASKS_RANGE[1]}）"
    )
    return parser


def run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        options = parser.parse_args(argv)
    except SystemExit as exc:  # argparse 已打印用法/错误
        return exc.code if isinstance(exc.code, int) else (EXIT_OK if exc.code is None else EXIT_USAGE)

    machine = options.output == "json" or options.json
    if not INTERVAL_RANGE[0] <= options.interval <= INTERVAL_RANGE[1]:
        print(f"monitor: --interval 必须在 {INTERVAL_RANGE[0]}-{INTERVAL_RANGE[1]} 秒之间", file=sys.stderr)
        return EXIT_USAGE
    if not TASKS_RANGE[0] <= options.tasks <= TASKS_RANGE[1]:
        print(f"monitor: --tasks 必须在 {TASKS_RANGE[0]}-{TASKS_RANGE[1]} 之间", file=sys.stderr)
        return EXIT_USAGE
    if machine and options.watch:
        print("monitor: --json 只能配合 --once；实时刷新请用 --watch（人类可读输出）", file=sys.stderr)
        return EXIT_USAGE
    if options.watch and not stdout_is_tty():
        print("monitor: --watch 需要终端；非 TTY 请用 --once", file=sys.stderr)
        return EXIT_USAGE

    if not options.watch:
        snapshot = collect_snapshot(queue_limit=options.tasks)
        if machine:
            _print_json(snapshot)
        else:
            print(render_view(snapshot, options.view, width=options.width))
        return EXIT_OK if snapshot["ok"] else EXIT_NO_SERVICE

    try:
        while True:
            snapshot = collect_snapshot(queue_limit=options.tasks)
            _clear_screen()
            print(render_view(snapshot, options.view, width=options.width))
            print(f"\n每 {options.interval:g}s 刷新；Ctrl+C 退出（此页只读，不会影响任何服务）")
            time.sleep(options.interval)
    except KeyboardInterrupt:
        print()
        return EXIT_INTERRUPTED


def monitor_cmd(
    view: str = typer.Option(DEFAULT_VIEW, "--view", help=" / ".join(VIEWS)),
    once: bool = typer.Option(False, "--once", help="打印一帧后退出"),
    watch: bool = typer.Option(False, "--watch", help="按间隔反复重绘"),
    interval: float = typer.Option(DEFAULT_INTERVAL, "--interval", help="刷新间隔秒数"),
    width: int = typer.Option(DEFAULT_WIDTH, "--width", help="渲染宽度"),
    output: str = typer.Option("human", "--output", help="human 或 json"),
    json_output: bool = typer.Option(False, "--json", help="--output json 的别名"),
    tasks: int = typer.Option(DEFAULT_TASKS, "--tasks", help="任务列表条数上限"),
) -> None:
    """以只读方式渲染 MinerU 监控页。"""
    argv = ["--view", view, "--interval", str(interval), "--width", str(width), "--output", output, "--tasks", str(tasks)]
    argv += ["--once"] if once else []
    argv += ["--watch"] if watch else []
    argv += ["--json"] if json_output else []
    raise typer.Exit(run(argv))


def main() -> None:
    """保留模块直跑能力：``python -m mineru.kit.monitor``。"""
    app = typer.Typer(add_completion=False, help="MinerU 只读监控页")
    app.command(context_settings={"ignore_unknown_options": True})(monitor_cmd)
    app()


if __name__ == "__main__":
    main()
