# Copyright (c) Opendatalab. All rights reserved.
"""监控快照的文本渲染。

刻意无颜色、无第三方依赖：同一快照渲染出的文本对任何调用方都一样，`--once` / ``--json``
在管道、CI、Windows 上的输出与终端一致。HTML 渲染不在这里 —— 内置页面是 api-server 的
前端，读的是 :func:`mineru.monitor.snapshot.server_state` 折算出的同一份事实。
"""

from __future__ import annotations

from typing import Any

from .snapshot import QUEUE_STATUSES, MODEL_STATUS_LOADED, MODEL_STATUS_LOADING, MODEL_STATUS_UNLOADED, VIEWS

DEFAULT_VIEW = "overview"
DEFAULT_WIDTH = 96

MODEL_STATUS_LABELS: dict[str, str] = {
    MODEL_STATUS_LOADED: "已加载",
    MODEL_STATUS_LOADING: "加载中",
    MODEL_STATUS_UNLOADED: "未加载",
}


def human_duration(seconds: float | None) -> str:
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
            ["up  " if item.get("ok") else "down", str(item["name"]), f":{item['port']}", str(item.get("detail", ""))]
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

    if view in {"overview", "models"}:
        lines += ["", *_models_lines(snapshot)]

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
                    human_duration(item["age_s"]),
                    human_duration(item["duration_s"]),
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
    if max((len(line) for line in lines), default=0) > width:
        lines = [line[: width - 1] + "…" if len(line) > width else line for line in lines]
    return "\n".join(lines)


def _models_lines(snapshot: dict[str, Any]) -> list[str]:
    """模型段落：状态来自服务进程内的判定，CLI 只是转述。"""
    models = snapshot.get("models") or {}
    status = models.get("status")
    label = MODEL_STATUS_LABELS.get(status, "未知") if status else "未知"
    lines = [f"models: {label}"]
    detail: list[str] = []
    if models.get("source") == "api":
        detail.append("来源 api-server")
    elif models.get("source") == "router":
        detail.append("来源 router")
    elif models.get("source") == "process":
        detail.append("来源 本进程")
    ttl = models.get("idle_ttl_s")
    if isinstance(ttl, int) and ttl > 0:
        detail.append(f"空闲 {ttl}s 后卸载")
    elif status == MODEL_STATUS_LOADED:
        detail.append("常驻到退出")
    elif status == MODEL_STATUS_UNLOADED:
        detail.append("下个任务按需加载")
    unloaded = models.get("unloaded")
    if isinstance(unloaded, dict) and any(unloaded.values()):
        detail.append("已卸载 " + " ".join(f"{key}={value}" for key, value in sorted(unloaded.items())))
    vlm = models.get("vlm")
    if isinstance(vlm, dict):
        # 独立 VLM 服务自己那份显存不在本进程；不说清就会出现「本页已卸载、显存一条没降」。
        detail.append(
            {
                "sleeping": "VLM 服务已休眠（显存已归还）",
                "resident": "VLM 服务仍常驻",
            }.get(str(vlm.get("status")), "VLM 服务休眠状态未知")
        )
    tiers = models.get("tiers")
    if isinstance(tiers, dict):
        # 模型档位的显式参数：配置值与 auto 推断结果都展示，避免「为什么用了这档」不可见。
        detail.append(f"OCR 档位 {tiers.get('ocr_tier_decision', '?')}")
        detail.append(f"公式模型 {tiers.get('formula_variant_decision', '?')}")
    if detail:
        lines.append("      " + "  ".join(detail))
    return lines


__all__ = ["DEFAULT_VIEW", "DEFAULT_WIDTH", "MODEL_STATUS_LABELS", "human_duration", "render_view"]
