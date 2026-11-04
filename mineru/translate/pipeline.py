# Copyright (c) Opendatalab. All rights reserved.
"""翻译管线：抽取 → 缓存/引擎翻译 → 占位符校验 → 写回。

失败策略是优雅降级：单个单元翻译失败或占位符校验失败时保留原文，
不中断整本翻译；全部统计信息通过 TranslationStats 返回。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from loguru import logger

from ..types import MiddleJson
from .cache import TranslationCache, make_cache_key
from .config import PROMPT_VERSION, TranslateConfig
from .engine import TranslateEngine
from .extract import TranslatableUnit, extract_units
from .restore import restore_units

ProgressCallback = Callable[[int, int], None]


@dataclass
class TranslationStats:
    """一次翻译运行的统计信息。"""

    total_units: int = 0
    translated: int = 0
    cache_hits: int = 0
    failed: int = 0
    fallbacks: int = 0
    elapsed_seconds: float = field(default=0.0)


@dataclass
class TranslationResult:
    """翻译后的文档与统计信息。"""

    middle_json: MiddleJson
    stats: TranslationStats


async def _translate_unit(
    unit: TranslatableUnit,
    config: TranslateConfig,
    engine: TranslateEngine,
    cache: TranslationCache | None,
) -> tuple[str | None, bool]:
    """翻译单个单元；先查缓存，成功后回写缓存。返回 (译文, 是否缓存命中)。"""
    cache_key: str | None = None
    if cache is not None:
        cache_key = make_cache_key(
            lang_in=config.lang_in,
            lang_out=config.lang_out,
            model=config.model,
            prompt_version=PROMPT_VERSION,
            text=unit.text,
        )
        try:
            cached = cache.get(cache_key)
        except Exception as exc:
            logger.warning("translation cache read failed ({}); treating as miss", type(exc).__name__)
            cached = None
        if cached is not None:
            return cached, True
    translated = await engine.translate(unit.text)
    if cache is not None and cache_key is not None:
        try:
            cache.set(cache_key, unit.text, translated)
        except Exception as exc:
            # 缓存故障不应丢弃已成功的译文：管线对单单元失败才降级为原文。
            logger.warning("translation cache write failed ({}); keeping translated result", type(exc).__name__)
    return translated, False


async def aio_translate_middle_json(
    middle_json: MiddleJson,
    config: TranslateConfig,
    *,
    engine: TranslateEngine | None = None,
    cache: TranslationCache | None = None,
    progress_callback: ProgressCallback | None = None,
) -> TranslationResult:
    """异步翻译入口；不修改传入的 MiddleJson。"""
    started_at = time.monotonic()
    units = extract_units(middle_json)
    stats = TranslationStats(total_units=len(units))
    if not units:
        return TranslationResult(middle_json=middle_json, stats=stats)

    own_engine = engine is None
    active_engine: TranslateEngine
    if own_engine:
        from .engine import OpenAICompatibleEngine

        active_engine = OpenAICompatibleEngine(config)
    else:
        active_engine = engine
    translations: dict[str, str] = {}
    done = 0
    try:
        lock = asyncio.Lock()
        semaphore = asyncio.Semaphore(config.max_concurrency)

        async def process(unit: TranslatableUnit) -> None:
            nonlocal done
            async with semaphore:
                try:
                    translated, cache_hit = await _translate_unit(unit, config, active_engine, cache)
                except Exception as exc:
                    logger.warning("translation failed for unit {}: {}", unit.unit_id, type(exc).__name__)
                    translated, cache_hit = None, False
            async with lock:
                if translated is not None:
                    translations[unit.unit_id] = translated
                    if cache_hit:
                        stats.cache_hits += 1
                done += 1
                if progress_callback is not None:
                    progress_callback(done, len(units))

        await asyncio.gather(*(process(unit) for unit in units))
    finally:
        if own_engine:
            await active_engine.close()

    translated_document, fallbacks = restore_units(middle_json, units, translations)
    stats.translated = len(translations)
    stats.failed = len(units) - len(translations)
    stats.fallbacks = fallbacks
    stats.elapsed_seconds = time.monotonic() - started_at
    return TranslationResult(middle_json=translated_document, stats=stats)


def translate_middle_json(
    middle_json: MiddleJson,
    config: TranslateConfig,
    *,
    engine: TranslateEngine | None = None,
    cache: TranslationCache | None = None,
    progress_callback: ProgressCallback | None = None,
) -> TranslationResult:
    """同步翻译入口，桥接异步管线。"""
    return asyncio.run(
        aio_translate_middle_json(
            middle_json,
            config,
            engine=engine,
            cache=cache,
            progress_callback=progress_callback,
        )
    )


__all__ = [
    "ProgressCallback",
    "TranslationResult",
    "TranslationStats",
    "aio_translate_middle_json",
    "translate_middle_json",
]
