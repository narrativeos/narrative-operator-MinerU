# Copyright (c) Opendatalab. All rights reserved.
"""UTF-8 落盘前的字节编码与代理对清理（fork 共享 leaf）。"""

from __future__ import annotations

import json


def sanitize_surrogates(value: str) -> str:
    """把孤立代理码位替换为 U+FFFD，保证字符串可安全编码为 UTF-8。"""
    return "".join("\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in value)


def sanitize_json_for_utf8(value: object) -> object:
    """递归清理 JSON 结构里的字符串，保持容器形状不变。"""
    if isinstance(value, str):
        return sanitize_surrogates(value)
    if isinstance(value, list):
        return [sanitize_json_for_utf8(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_json_for_utf8(item) for item in value]
    if isinstance(value, dict):
        return {sanitize_json_for_utf8(key): sanitize_json_for_utf8(item) for key, item in value.items()}
    return value


def text_utf8_bytes(value: str) -> bytes:
    """文本 → UTF-8 字节。"""
    return sanitize_surrogates(value).encode("utf-8")


def json_utf8_bytes(value: object) -> bytes:
    """JSON 可序列化对象 → UTF-8 字节。"""
    return json.dumps(sanitize_json_for_utf8(value), ensure_ascii=False).encode("utf-8")


__all__ = [
    "json_utf8_bytes",
    "sanitize_json_for_utf8",
    "sanitize_surrogates",
    "text_utf8_bytes",
]
