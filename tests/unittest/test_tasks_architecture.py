"""保护 Tasks 共享契约、业务服务与具体部署实现之间的依赖边界。"""

from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("module", ["contracts", "errors", "execution", "service"])
def test_shared_tasks_import_without_http_or_parser_runtime(module: str, tmp_path: Path) -> None:
    """独立导入共享层时不得装载 HTTP、本地解析器或推理运行时。"""
    script = """
import importlib
import sys

importlib.import_module(sys.argv[1])
for name in (
    "fastapi", "starlette", "torch", "transformers", "pypdfium2",
    "mineru.parser", "mineru.backend", "mineru.model", "mineru.config",
):
    assert name not in sys.modules, name
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, f"mineru.tasks.{module}"],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "MINERU_CONFIG": str(tmp_path / "missing.yaml")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_router_import_does_not_load_local_api_server(tmp_path: Path) -> None:
    """Router 通过共享 Tasks 层组装路由，不借用本地 API Server 的实现。"""
    script = """
import sys

from mineru.kit.router.app import create_app
from mineru.kit.router.workers import RouterSettings

for name in (
    "mineru.parser.api_server", "mineru.parser.task_backend", "mineru.parser.task_api",
    "torch", "transformers", "pypdfium2",
):
    assert name not in sys.modules, name
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "MINERU_CONFIG": str(tmp_path / "missing.yaml")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_removed_private_task_api_module_has_no_forwarding_shell() -> None:
    """旧私有模块必须彻底移除，所有内部消费者显式依赖新的职责归属。"""
    old_module = Path(__file__).resolve().parents[2] / "mineru" / "parser" / "task_api.py"
    assert not old_module.exists()


def _imported_modules(path: Path) -> set[str]:
    """解析模块及符号导入，包括函数内导入与相对导入。"""
    package = ".".join(path.relative_to(_ROOT).parts[:-1])
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(importlib.util.resolve_name("." * node.level + (node.module or ""), package))
    return modules


def test_shared_queue_consumers_are_the_allowed_list() -> None:
    """共享队列的消费者清单是显式的（D-14 S3：`mineru/queue` 只对 jobs 侧可见）。

    默认值与错误类型都从 `mineru.tasks.journal` 取，因此 api-server 不再直接引用队列；
    本断言防两件事：上游同步把 `from ..queue import ...` 重新带回 api-server，以及新代码
    把共享队列当成第二个状态机接上（doclib 侧的同名门禁见 test_doclib_architecture）。
    """
    allowed = {
        # jobs 镜像存储与准入；共享队列在运行时路径上的唯一仍入点。
        "mineru/tasks/journal.py",
        # 运维 CLI：直接观察队列文件本身就是它的职责。
        "mineru/kit/commands/queue.py",
        # CLI 本机快照的只读回退（函数内惰性导入）；服务内监控页读 TaskStore。
        "mineru/monitor/snapshot.py",
    }
    consumers = {
        str(path.relative_to(_ROOT))
        for path in sorted((_ROOT / "mineru").rglob("*.py"))
        if not path.is_relative_to(_ROOT / "mineru" / "queue")  # 包内引用不算消费者
        and any(module.split(".")[0:2] == ["mineru", "queue"] for module in _imported_modules(path))
    }
    assert consumers == allowed, f"共享队列的引用面变了：多出 {sorted(consumers - allowed)}，少了 {sorted(allowed - consumers)}"
