# Copyright (c) Opendatalab. All rights reserved.
"""SQLite 翻译缓存：按 (源文, 语言对, 模型, prompt 版本) 命中译文。

缓存是 LLM 翻译成本控制的命脉，也支持同一文档换目标语言时复用解析结果。
连接按操作打开，避免跨线程/跨事件循环共享 sqlite3 连接。
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS translation_cache (
    cache_key TEXT PRIMARY KEY,
    source_text TEXT NOT NULL,
    translation TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
)
"""


def make_cache_key(*, lang_in: str, lang_out: str, model: str, prompt_version: str, text: str) -> str:
    """构造确定性缓存键；任一影响译文的参数变化都会产生新键。"""
    payload = "\x00".join([lang_in, lang_out, model, prompt_version, text])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class TranslationCache:
    """线程安全的 SQLite 翻译缓存；路径父目录按需创建。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._path, timeout=30)
        connection.execute(_SCHEMA)
        return connection

    def get(self, cache_key: str) -> str | None:
        """命中返回译文，未命中返回 None。"""
        with self._lock:
            connection = self._connect()
            try:
                row = connection.execute(
                    "SELECT translation FROM translation_cache WHERE cache_key = ?", (cache_key,)
                ).fetchone()
            finally:
                connection.close()
        return row[0] if row is not None else None

    def set(self, cache_key: str, source_text: str, translation: str) -> None:
        """写入或覆盖一条译文。"""
        with self._lock:
            connection = self._connect()
            try:
                connection.execute(
                    "INSERT OR REPLACE INTO translation_cache (cache_key, source_text, translation) VALUES (?, ?, ?)",
                    (cache_key, source_text, translation),
                )
                connection.commit()
            finally:
                connection.close()


__all__ = ["TranslationCache", "make_cache_key"]
