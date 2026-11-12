"""ADR-0041 P1 接缝状态钉：Tasks 内核缺哪些符号，一目了然。

`mineru/parser/task_backend.py` 已经在树里，但它依赖 api-server 的执行内核
（`ExecutionStore` 一族）。上游把这块放在自己的 api_server.py 里，fork 的 api-server 仍是
jobs + `mineru/queue` 内核，所以这个模块目前 import 就会失败——它是待接入的死代码，不是
可用能力。这个测试把「缺哪些」写成表：P1 补全后它会要求 import 成功，届时把本文件删掉。
"""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

# P1 需要 mineru.parser.api_server 交出的符号：前 8 个是 task_backend 的字面 import 列表，
# _ExecutionRecord 是 ExecutionStore 内部记录类型（上游跟 ExecutionStore 同文件）。
REQUIRED_FROM_API_SERVER: frozenset[str] = frozenset(
    {
        "FileStore",
        "ExecutionStore",
        "_ExecutionRequest",
        "_ExecutionRecord",
        "_StoredSource",
        "_UrlSource",
        "_require_model_preload_ready",
        "_validate_public_source_policy",
        "submit_execution",
    }
)

# P1 之前确实缺失的集合；补齐后这个常量必须变空。
MISSING_BEFORE_P1: frozenset[str] = frozenset(
    {
        "ExecutionStore",
        "_ExecutionRequest",
        "_ExecutionRecord",
        "_StoredSource",
        "_UrlSource",
        "submit_execution",
    }
)

# 已经可用的 Tasks 侧模块；P1 只补 api-server 这一侧，这些不该再退化。
ALREADY_IMPORTABLE: tuple[str, ...] = (
    "mineru.tasks.contracts",
    "mineru.tasks.errors",
    "mineru.tasks.execution",
    "mineru.tasks.service",
    "mineru.tasks.http",
    "mineru.parser.task_outputs",
    "mineru.parser.server_tiers",
)


def test_tasks_side_modules_are_importable() -> None:
    for name in ALREADY_IMPORTABLE:
        importlib.import_module(name)


def test_task_backend_seam_matches_pinned_status() -> None:
    api_server: ModuleType = importlib.import_module("mineru.parser.api_server")
    missing = frozenset(name for name in REQUIRED_FROM_API_SERVER if not hasattr(api_server, name))

    if missing:
        assert missing == MISSING_BEFORE_P1, f"接缝缺口的形状变了：{sorted(missing)}"
        with pytest.raises(ImportError, match="ExecutionStore"):
            importlib.import_module("mineru.parser.task_backend")
    else:
        # P1 已接入：接缝必须整块可用，且这个状态钉测试该删除。
        importlib.import_module("mineru.parser.task_backend")
