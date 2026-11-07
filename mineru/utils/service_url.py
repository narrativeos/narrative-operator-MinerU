# Copyright (c) Opendatalab. All rights reserved.
"""服务地址的规范化：调用方需要的是**源地址**，不是带 ``/v1`` 的接口前缀。

``mineru-kit router --upstream-url`` 与客户端 ``--remote-url`` 都会在自己的后面接
``/v1/...``。把 ``http://host:8000/v1`` 原样当源地址就会请求 ``/v1/v1/health``，探测必然失败，
而这恰恰是最容易被粘错的形态（浏览器里看到的就是 ``/v1``）。这里统一去掉这一段，
其余路径前缀（反向代理挂载点）原样保留。
"""

from __future__ import annotations

import httpx

__all__ = ["normalize_service_url"]


def _strip_v1_suffix(url: httpx.URL) -> httpx.URL:
    """只去掉最后一段恰好是 ``v1`` 的路径；``/mineru`` 之类的挂载点保持不变。"""
    path = url.path.rstrip("/")
    if path == "/v1":
        path = ""
    elif path.endswith("/v1"):
        path = path[: -len("/v1")]
    if path == url.path:
        return url
    return url.copy_with(path=path or None)


def normalize_service_url(url: str) -> str:
    """校验并规范化 HTTP(S) 服务源地址，禁止凭证、查询与片段。"""
    normalized = url.strip()
    try:
        parsed = httpx.URL(normalized)
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.host)
            and not parsed.username
            and not parsed.password
            and "?" not in normalized  # 空查询也拒：`http://h?` 会让来源判定与上游分叉
            and "#" not in normalized
            and "@" not in normalized  # httpx 会把空 userinfo 抹平，必须在原文上拒
            and not parsed.query
            and not parsed.fragment
            and not any(char.isspace() or ord(char) < 32 for char in normalized)
            and "\\" not in normalized
        )
    except (ValueError, httpx.InvalidURL):
        valid = False
    if not valid:
        raise ValueError("Service URL must be an HTTP(S) base URL without credentials, query, or fragment")
    return str(_strip_v1_suffix(parsed)).rstrip("/")
