# Copyright (c) Opendatalab. All rights reserved.
"""jobs 面的翻译扩展（fork）：请求模型、服务端凭据预检与 ParseResult 翻译。

连接参数只来自服务端 ``translate`` 配置，请求体仅覆盖源/目标语言；凭据缺失在建任务前
就要失败，不能等任务跑完再报错。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ..config import get_config
from .base import ParseResult

_PYDANTIC_CONFIG = ConfigDict(extra="forbid")


class TranslateRequest(BaseModel):
    """fork 扩展：解析任务的翻译参数；连接参数取自服务端 translate 配置。"""

    model_config = _PYDANTIC_CONFIG
    lang_in: str = Field(default="auto", min_length=1, description="Source language hint; 'auto' detects.")
    lang_out: str = Field(default="zh", min_length=1, description="Target language for translation.")


def effective_translate_config(request: TranslateRequest) -> object:
    """把请求里的语言参数套到服务端翻译配置上，返回一份新配置对象。"""
    return get_config().translate.model_copy(update={"lang_in": request.lang_in, "lang_out": request.lang_out})


def require_translate_credentials(request: TranslateRequest) -> None:
    """在建任务前校验服务端翻译凭据；缺失时抛带参数定位的 ``ValueError``。"""
    effective_translate_config(request).require_credentials()


async def translate_parse_result(result: ParseResult, request: TranslateRequest) -> ParseResult:
    """fork 扩展：翻译 ParseResult 的 middle_json，返回译文副本（不修改原结果）。

    凭据缺失时抛出带参数定位的 ValueError，由调用方转换为文件级失败。
    """
    from ..translate import TranslationCache, aio_translate_middle_json

    translate_config = effective_translate_config(request)
    translate_config.require_credentials()
    cache = TranslationCache(translate_config.resolved_cache_path)  # type: ignore[attr-defined]
    translation = await aio_translate_middle_json(result.middle_json, translate_config, cache=cache)  # type: ignore[attr-defined]
    return ParseResult(middle_json=translation.middle_json)


__all__ = [
    "TranslateRequest",
    "effective_translate_config",
    "require_translate_credentials",
    "translate_parse_result",
]
