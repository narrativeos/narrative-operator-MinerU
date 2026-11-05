"""MinerU 只读监控页 — `mineru-kit monitor` 与 `./setup.sh monitor` 的实现。

分层沿用 Strata 的做法:

- **快照**（:func:`collect_snapshot`）是纯标准库的只读采集，机器可读、带
  ``schema_version``；渲染只吃快照，不自己发请求。
- **渲染**（:func:`render_view`）无颜色、无第三方依赖，因此 `--once` / ``--json``
  在无 TTY、CI、Windows 上都一致。
- **实时刷新**（``--watch``）只做「清屏 + 重渲染」，不引入 TUI 依赖；非 TTY 直接拒绝。

数据源全部是公开端点与本地只读文件：`/v1/health`、`/v1/tiers`、任务队列 SQLite、
`nvidia-smi`。任何一项缺失都记进 ``warnings``，不让整页失败。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import typer

from ..queue.store import default_queue_db_path
from .launch import DEFAULT_PORTS, HEALTH_PATHS, probe

VIEWS: tuple[str, ...] = ("overview", "services", "jobs", "gpu")
DEFAULT_VIEW = "overview"
DEFAULT_INTERVAL = 2.0
INTERVAL_RANGE = (0.5, 30.0)
DEFAULT_WIDTH = 96
HTTP_TIMEOUT_SECONDS = 2.0

# 队列里值得在监控页展示的状态；取自 mineru.queue.types 的常量集合，静态列出。
QUEUE_STATUSES: tuple[str, ...] = ("pending", "running", "done", "failed", "canceled")


# --------------------------------------------------------------------------- 采集


def _http_json(port: int, path: str, timeout: float = HTTP_TIMEOUT_SECONDS) -> dict[str, Any]:
    """只读 GET；返回 {ok, status, data, detail}，任何异常都降级为 detail。"""
    import urllib.error
    import urllib.request

    url = f"http://127.0.0.1:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - 固定 loopback URL
            body = response.read()
        try:
            data = json.loads(body)
        except ValueError:
            data = {}
        return {"ok": True, "status": response.status, "data": data if isinstance(data, dict) else {}, "url": url}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code, "data": {}, "url": url, "detail": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001 - 监控页不能因单个端点失败而崩
        return {"ok": False, "status": None, "data": {}, "url": url, "detail": f"{exc.__class__.__name__}"}


def collect_services() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, port in DEFAULT_PORTS.items():
        entry = probe(port, HEALTH_PATHS[name], timeout=HTTP_TIMEOUT_SECONDS)
        rows.append({"name": name, "port": port, **entry})
    return rows


def collect_api(ports: dict[str, int] | None = None) -> dict[str, Any]:
    """api-server 的自述信息；路由服务复用同一形状，故两处都能读。"""
    ports = ports or DEFAULT_PORTS
    for key in ("api", "router"):
        port = int(ports.get(key, DEFAULT_PORTS[key]))
        health = _http_json(port, HEALTH_PATHS[key])
        if not health["ok"]:
            continue
        tiers = _http_json(port, "/v1/tiers")
        data = health["data"]
        return {
            "source": key,
            "port": port,
            "version": data.get("version"),
            "features": data.get("features") or {},
            "tiers": [item.get("id") for item in (tiers.get("data") or {}).get("data", []) if isinstance(item, dict)],
        }
    return {"source": None, "port": None, "version": None, "features": {}, "tiers": []}


def collect_gpu() -> dict[str, Any]:
    """只依赖 nvidia-smi；缺失即记 warning，不做跨厂商猜测。"""
    binary = shutil.which("nvidia-smi")
    if binary is None:
        return {"source": None, "devices": [], "warning": "nvidia-smi 不可用（非 NVIDIA 环境或未安装驱动）"}
    try:
        completed = subprocess.run(
            [binary, "--query-gpu=index,name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return {"source": "nvidia-smi", "devices": [], "warning": f"nvidia-smi 调用失败：{exc.__class__.__name__}"}
    devices: list[dict[str, Any]] = []
    for line in completed.stdout.strip().splitlines():
        fields = [item.strip() for item in line.split(",")]
        if len(fields) < 5:
            continue
        index, name, used, total, util = fields[:5]
        devices.append(
            {
                "index": index,
                "name": name,
                "memory_used_mib": _as_int(used),
                "memory_total_mib": _as_int(total),
                "util_percent": _as_int(util),
            }
        )
    return {"source": "nvidia-smi", "devices": devices}


def _as_int(value: str) -> int | None:
    try:
        return int(float(value))
    except ValueError:
        return None


def queue_db_path() -> Path:
    """与 api-server 同源：``MINERU_QUEUE_DB`` / ``MINERU_HOME`` / ``~/.mineru/queue.db``。"""
    return Path(default_queue_db_path())


def collect_queue(limit: int = 8) -> dict[str, Any]:
    path = queue_db_path()
    result: dict[str, Any] = {"path": str(path), "exists": path.exists(), "counts": {}, "recent": []}
    if not result["exists"]:
        return result
    try:
        # 只读 URI：监控页绝不写队列库，也不会创建缺失文件。
        with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=1.0) as conn:
            counts = dict(conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status"))
            result["counts"] = {status: int(counts.get(status, 0)) for status in QUEUE_STATUSES}
            result["counts"]["total"] = int(sum(counts.values()))
            rows = conn.execute(
                "SELECT id, type, status, created_at, started_at, done_at, error_code "
                "FROM tasks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        result["warning"] = f"队列库不可读：{exc.__class__.__name__}"
        return result
    now_ms = int(time.time() * 1000)
    for task_id, task_type, status, created_at, started_at, done_at, error_code in rows:
        result["recent"].append(
            {
                "id": task_id,
                "type": task_type,
                "status": status,
                "age_s": None if created_at is None else round((now_ms - int(created_at)) / 1000, 1),
                "duration_s": None if not started_at or not done_at else round((int(done_at) - int(started_at)) / 1000, 1),
                "error": error_code,
            }
        )
    return result


def collect_snapshot(*, queue_limit: int = 8, ports: dict[str, int] | None = None) -> dict[str, Any]:
    ports = ports or DEFAULT_PORTS
    services = collect_services()
    # 服务不可达已在服务表里逐行显示；warnings 只留给“这一页缺了什么信息”。
    warnings: list[str] = []
    gpu = collect_gpu()
    if gpu.get("warning"):
        warnings.append(str(gpu["warning"]))
    queue = collect_queue(limit=queue_limit)
    if queue.get("warning"):
        warnings.append(str(queue["warning"]))
    pinned = os.getenv("CUDA_VISIBLE_DEVICES")
    return {
        "schema_version": 1,
        "ok": any(service["ok"] for service in services),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "gpu": {
            "pinned": pinned if pinned not in (None, "") else "未固定（全部可见）",
            "source": gpu["source"],
            "devices": gpu["devices"],
        },
        "services": services,
        "api": collect_api(ports),
        "queue": queue,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- 渲染


def _human_duration(seconds: float | None) -> str:
    """时长列用人类可读单位，避免监控页满屏小数秒。"""
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds:.1f}s"
    if seconds < 3600:
        return f"{seconds / 60:.1f}m"
    return f"{seconds / 3600:.1f}h"


def _table(headers: list[str], rows: list[list[str]], aligns: list[str] | None = None) -> list[str]:
    aligns = aligns or ["<"] * len(headers)
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    spec = "  ".join(f"{{:{align}{width}}}" for align, width in zip(aligns, widths))
    lines = [spec.format(*headers), " ".join("-" * width for width in widths)]
    lines += [spec.format(*(cell.ljust(width) for cell, width in zip(row, widths))) for row in rows]
    return lines


def render_view(snapshot: dict[str, Any], view: str = DEFAULT_VIEW, *, width: int = DEFAULT_WIDTH) -> str:
    """把快照渲染成一页文本；同一快照多次渲染结果完全一致。"""
    if view not in VIEWS:
        raise ValueError(f"未知视图: {view}")
    lines: list[str] = []
    stamp = str(snapshot.get("generated_at", ""))
    api = snapshot.get("api") or {}
    header = f"MinerU monitor  {stamp}"
    if api.get("version"):
        header += f"  version {api['version']}"
    lines.append(header)
    lines.append(f"visible GPU: {str((snapshot.get('gpu') or {}).get('pinned', '-'))}")

    if view in {"overview", "services"}:
        rows = [
            [
                "up  " if item["ok"] else "down",
                str(item["name"]),
                f":{item['port']}",
                str(item["detail"]),
            ]
            for item in snapshot.get("services", [])
        ]
        lines += ["", *_table(["", "service", "port", "detail"], rows, ["<", "<", "<", "<"])]
        if api.get("source"):
            features = api.get("features") or {}
            lines += [
                "",
                f"api: :{api['port']} ({api['source']})  sources: {', '.join(features.get('sources', [])) or '-'}",
                f"     formats: {', '.join(features.get('output_formats', [])) or '-'}",
                f"     tiers:   {', '.join(api.get('tiers') or []) or '-'}",
            ]
        elif view == "services":
            lines += ["", "api: 未发现可用的 api-server / router"]

    if view in {"overview", "jobs"}:
        queue = snapshot.get("queue") or {}
        counts = queue.get("counts") or {}
        lines += [
            "",
            f"queue: {queue.get('path')}  ({counts.get('total', 0)} 条)",
            "  " + "  ".join(f"{status}={counts.get(status, 0)}" for status in QUEUE_STATUSES),
        ]
        if queue.get("recent"):
            rows = [
                [
                    str(item["id"])[:18],
                    str(item["type"]),
                    str(item["status"]),
                    _human_duration(item["age_s"]),
                    _human_duration(item["duration_s"]),
                    str(item["error"] or ""),
                ]
                for item in queue["recent"]
            ]
            lines += ["", *_table(["task", "type", "status", "age", "duration", "error"], rows, ["<", "<", "<", ">", ">", "<"])]

    if view in {"overview", "gpu"}:
        devices = (snapshot.get("gpu") or {}).get("devices") or []
        lines.append("")
        if not devices:
            lines.append("gpu: 无数据（nvidia-smi 不可用）")
        else:
            rows = [
                [
                    str(device["index"]),
                    str(device["name"]),
                    f"{device['memory_used_mib']}/{device['memory_total_mib']} MiB",
                    "-" if device["util_percent"] is None else f"{device['util_percent']}%",
                ]
                for device in devices
            ]
            lines += _table(["gpu", "name", "memory", "util"], rows, ["<", "<", ">", ">"])

    for warning in snapshot.get("warnings") or []:
        lines.append(f"warn: {warning}")
    max_width = max((len(line) for line in lines), default=0)
    if max_width > width:
        lines = [line[: width - 1] + "…" if len(line) > width else line for line in lines]
    return "\n".join(lines)


# --------------------------------------------------------------------------- 入口


def _print_json(snapshot: dict[str, Any]) -> None:
    print(json.dumps({"schema_version": 1, "ok": snapshot["ok"], "snapshot": snapshot}, ensure_ascii=False))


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mineru-kit monitor",
        description="MinerU 只读监控页：服务状态、GPU、任务队列。不启动、不修改任何东西。",
    )
    parser.add_argument("--view", default=DEFAULT_VIEW, choices=list(VIEWS), help="展示哪一页")
    parser.add_argument("--once", action="store_true", help="打印一帧后退出（无 TTY 时的用法）")
    parser.add_argument("--watch", action="store_true", help="按 --interval 反复重绘同一页")
    parser.add_argument("--interval", type=float, default=float(os.getenv("MINERU_MONITOR_INTERVAL", str(DEFAULT_INTERVAL))))
    parser.add_argument("--width", type=int, default=int(os.getenv("MINERU_MONITOR_WIDTH", str(DEFAULT_WIDTH))))
    parser.add_argument("--output", choices=("human", "json"), default="human")
    parser.add_argument("--json", action="store_true", help="--output json 的别名（与 --watch 互斥）")
    parser.add_argument("--tasks", type=int, default=8, help="任务列表最多显示多少条（1-50）")
    return parser


def run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        options = parser.parse_args(argv)
    except SystemExit as exc:  # argparse 已打印用法/错误
        return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 2)

    machine = options.output == "json" or options.json
    if not INTERVAL_RANGE[0] <= options.interval <= INTERVAL_RANGE[1]:
        print(f"monitor: --interval 必须在 {INTERVAL_RANGE[0]}-{INTERVAL_RANGE[1]} 秒之间", file=sys.stderr)
        return 2
    if not 1 <= options.tasks <= 50:
        print("monitor: --tasks 必须在 1-50 之间", file=sys.stderr)
        return 2
    if machine and options.watch:
        print("monitor: --json 只能配合 --once；实时刷新请用 --watch（人类可读输出）", file=sys.stderr)
        return 2
    if options.watch and not stdout_is_tty():
        print("monitor: --watch 需要终端；非 TTY 请用 --once", file=sys.stderr)
        return 2

    if not options.watch:
        snapshot = collect_snapshot(queue_limit=options.tasks)
        if machine:
            _print_json(snapshot)
        else:
            print(render_view(snapshot, options.view, width=options.width))
        return 0 if snapshot["ok"] else 1

    try:
        while True:
            snapshot = collect_snapshot(queue_limit=options.tasks)
            _clear_screen()
            print(render_view(snapshot, options.view, width=options.width))
            print(f"\n每 {options.interval:g}s 刷新；Ctrl+C 退出（此页只读，不会影响任何服务）")
            time.sleep(options.interval)
    except KeyboardInterrupt:
        print()
        return 130


def monitor_cmd(
    view: str = typer.Option(DEFAULT_VIEW, "--view", help="overview / services / jobs / gpu"),
    once: bool = typer.Option(False, "--once", help="打印一帧后退出"),
    watch: bool = typer.Option(False, "--watch", help="按间隔反复重绘"),
    interval: float = typer.Option(DEFAULT_INTERVAL, "--interval", help="刷新间隔秒数"),
    width: int = typer.Option(DEFAULT_WIDTH, "--width", help="渲染宽度"),
    output: str = typer.Option("human", "--output", help="human 或 json"),
    json_output: bool = typer.Option(False, "--json", help="--output json 的别名"),
    tasks: int = typer.Option(8, "--tasks", help="任务列表条数上限"),
) -> None:
    """以只读方式渲染 MinerU 监控页。"""
    argv = ["--view", view, "--interval", str(interval), "--width", str(width), "--output", output, "--tasks", str(tasks)]
    argv += ["--once"] if once else []
    argv += ["--watch"] if watch else []
    argv += ["--json"] if json_output else []
    raise typer.Exit(run(argv))


def main() -> None:
    """供 ``python -m mineru.kit.monitor`` 直接调用。"""
    app = typer.Typer(add_completion=False, help="MinerU 只读监控页")
    app.command(context_settings={"ignore_unknown_options": True})(monitor_cmd)
    app()


if __name__ == "__main__":
    main()
