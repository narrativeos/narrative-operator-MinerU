# Copyright (c) Opendatalab. All rights reserved.
"""翻译引擎协议与 OpenAI-compatible 实现。

引擎只负责"一段带占位符的文本 → 译文"，不感知文档结构；
占位符完整性由管线层校验，引擎层只做请求、重试与并发控制。
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, Protocol, runtime_checkable

from loguru import logger

from .config import PROMPT_VERSION, TranslateConfig

_MAX_RETRIES = 3
_RETRY_BACKOFF_S = 0.2

_DEFAULT_PROMPT = (
    "You are a professional document translator. Translate the user's text from {source} to {target}.\n"
    "Rules:\n"
    "1. Preserve every placeholder exactly as written, in its original position: "
    "single tokens like {{v0}}, {{c1}} and paired delimiters like {{l0}}...{{l1}}.\n"
    "2. Translate only the natural language outside the placeholders; "
    "text between paired delimiters must also be translated.\n"
    "3. Do not add, remove, or explain anything. Return only the translated text."
)


def build_system_prompt(config: TranslateConfig) -> str:
    """按配置生成系统提示词；自定义 prompt 必须包含 {source}/{target} 占位。"""
    template = config.prompt or _DEFAULT_PROMPT
    source = "the source language" if config.lang_in == "auto" else config.lang_in
    return template.format(source=source, target=config.lang_out)


@runtime_checkable
class TranslateEngine(Protocol):
    """翻译引擎最小接口；实现必须可重入并支持并发调用。"""

    async def translate(self, text: str) -> str:
        """翻译一段带占位符的文本，返回译文。"""
        ...

    async def close(self) -> None:
        """释放底层资源；幂等。"""
        ...


class OpenAICompatibleEngine:
    """复用 AsyncOpenAI 的 OpenAI-compatible 翻译引擎。"""

    def __init__(self, config: TranslateConfig, client: Any | None = None) -> None:
        config.require_credentials()
        self._config = config
        if client is None:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(api_key=config.api_key or "local", base_url=config.base_url)
        self._client = client
        self._owns_client = client is None
        self._semaphore = asyncio.Semaphore(config.max_concurrency)
        self._system_prompt = build_system_prompt(config)

    async def translate(self, text: str) -> str:
        """带并发限制与重试的单段翻译；重试耗尽后抛出最后一次异常。"""
        request_params: dict[str, Any] = {
            "model": self._config.model,
            "messages": [
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": text},
            ],
            "temperature": self._config.temperature,
        }
        last_error: Exception | None = None
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                async with self._semaphore:
                    completion = await self._client.chat.completions.create(**request_params)
                content = self._extract_content(completion)
                if not content:
                    raise ValueError("translation response content is empty")
                return content
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "translation request failed on attempt {}/{}: {}",
                    attempt,
                    _MAX_RETRIES,
                    type(exc).__name__,
                )
                if attempt < _MAX_RETRIES:
                    await asyncio.sleep(_RETRY_BACKOFF_S * 2 ** (attempt - 1))
        assert last_error is not None
        raise last_error

    async def close(self) -> None:
        """仅关闭由当前实例自行创建的底层异步客户端。"""
        if not self._owns_client:
            return
        close = getattr(self._client, "close", None)
        if not callable(close):
            return
        result = close()
        if inspect.isawaitable(result):
            await result

    @staticmethod
    def _extract_content(completion: Any) -> str:
        choices = getattr(completion, "choices", None)
        if not choices:
            raise ValueError("translation response does not contain choices")
        message = getattr(choices[0], "message", None)
        content = getattr(message, "content", None)
        if not isinstance(content, str):
            raise ValueError("translation response content is not a string")
        return content.strip()


__all__ = ["PROMPT_VERSION", "OpenAICompatibleEngine", "TranslateEngine", "build_system_prompt"]
