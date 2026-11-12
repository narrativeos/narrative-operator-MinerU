"""mineru-kit command modules.

控制台入口只导入 :mod:`._base`；命令实现按属性访问时才加载。这样 ``mineru-kit --help``
与 ``mineru-kit hardware --help`` 不会把 fastapi / httpx / mineru.parser / mineru.config
拖进进程，服务与模型依赖留在真正启动服务的命令里（AGENTS.md 的惰性加载规范）。
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

# 显式映射，不用注册表：入口可以静态追踪。
COMMAND_MODULES = (
    "api_server",
    "file_parse_server",
    "hardware",
    "models",
    "parse",
    "queue",
    "router",
    "vlm_server",
    "webui",
)

if TYPE_CHECKING:  # pragma: no cover - 仅供静态检查，运行时不导入命令实现
    from . import (  # noqa: F401
        api_server,
        file_parse_server,
        hardware,
        models,
        parse,
        queue,
        router,
        vlm_server,
        webui,
    )

__all__ = list(COMMAND_MODULES)


def __getattr__(name: str) -> Any:
    """惰性加载命令模块；只有实际用到某个命令时才导入它。"""
    if name in COMMAND_MODULES:
        module = import_module(f".{name}", __name__)
        globals()[name] = module
        return module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
