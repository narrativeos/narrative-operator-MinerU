# Copyright (c) Opendatalab. All rights reserved.
"""服务端口表与只读探测。

启动器（``mineru.kit.launch``）用这里的端口表分配与避让，监控页用 :func:`probe` 判断服务
是否可达 —— 两边共用同一套判定，避免 status 与 monitor 各算一次。

只依赖标准库：本模块会被「依赖尚未安装」的只读路径导入。
"""

from __future__ import annotations

import socket
import urllib.error
import urllib.request
from typing import Any

# 各服务的默认端口；与 setup.sh / mineru-kit 的 --port 默认值一致。
SERVICE_PORTS: dict[str, int] = {"webui": 8400, "api": 8401, "vlm": 8402, "router": 8403}

# 每个服务的只读健康端点。
HEALTH_PATHS: dict[str, str] = {"api": "/v1/health", "router": "/v1/health", "vlm": "/v1/models", "webui": "/"}

DEFAULT_TIMEOUT = 2.0


def probe(port: int, path: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """单个服务端点的只读探测；ok = 端口在听且返回不是 5xx。

    status 与监控页共用这里的判定：先确认 TCP 能连上，再发一次 GET 看状态码。
    """
    url = f"http://127.0.0.1:{port}{path}"
    result: dict[str, Any] = {"url": url, "listening": False, "status": None, "ok": False, "detail": "无监听"}
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            result["listening"] = True
    except OSError as exc:
        result["detail"] = f"无监听（{exc.__class__.__name__}）"
        return result
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - 固定 loopback URL
            result["status"] = response.status
            result["detail"] = f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        result["status"] = exc.code
        result["detail"] = f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 - 探测失败只影响展示，不能掀翻整页
        result["detail"] = f"{exc.__class__.__name__}: {exc}"
    result["ok"] = bool(result["listening"] and (result["status"] or 0) < 500)
    return result


__all__ = ["DEFAULT_TIMEOUT", "HEALTH_PATHS", "SERVICE_PORTS", "probe"]
