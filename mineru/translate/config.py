# Copyright (c) Opendatalab. All rights reserved.
"""文档翻译配置入口：TranslateConfig 定义在 mineru.config，此处重导出。"""

from __future__ import annotations

from ..config import TranslateConfig

# 缓存键与 prompt 校验共用的版本标识；prompt 变更时必须递增。
PROMPT_VERSION = "v1"

__all__ = ["PROMPT_VERSION", "TranslateConfig"]
