# Copyright (c) Opendatalab. All rights reserved.
"""共享确定性文档后处理，并在 MinerU 边界执行可选智能增强。"""

from __future__ import annotations
from docvortex.postprocess.document import model_json_to_middle_json as build_middle_json
from ...config import LLMAidedConfig
from ...types import MiddleJson, ModelJson
from ...utils.async_utils import run_sync
from ...config import ChinesecharsFontConfig
from .chinesechars_font import apply_chinesechars_font
from .llm_aided import aio_apply_llm_aided_postprocess, apply_llm_aided_postprocess


def _maybe_apply_chinesechars_font(
    middle_json: MiddleJson,
    *,
    source_bytes: bytes | None,
    file_suffix: str,
    chinesechars_config: ChinesecharsFontConfig | None,
) -> None:
    """ChineseCharacters 双轴识别挂点（件 198）：仅 PDF 且资产可解析时落键。

    无候选块、未配置目录或包/权重缺件都静默跳过——识别是增量命名空间，
    不是解析必经路径；缺件诊断由 resolve 层记录。
    """
    if source_bytes is None or file_suffix != "pdf":
        return
    from ...config import get_config

    # 显式配置带目录时直用；否则（含 analyze 默认路径的 None）退回全局配置，
    # 全局配置字段缺省时由 resolve 层探测 MINERU_CHINESECHARS_* 环境变量。
    config = (
        chinesechars_config
        if chinesechars_config is not None and (chinesechars_config.package_dir or chinesechars_config.models_dir)
        else get_config().chinesechars_font
    )
    if not config.enabled:
        return
    apply_chinesechars_font(middle_json, source_bytes=source_bytes, config=config)


def model_json_to_middle_json(
    model_json: ModelJson,
    *,
    llm_aided_config: LLMAidedConfig,
    source_bytes: bytes | None = None,
    chinesechars_config: ChinesecharsFontConfig | None = None,
) -> MiddleJson:
    """只由宿主显式启用 LLM，DocVortex 的默认后处理完整且独立。"""
    middle_json = build_middle_json(model_json)
    if model_json.metadata.file_suffix == "pdf":
        apply_llm_aided_postprocess(middle_json, llm_aided_config)
    _maybe_apply_chinesechars_font(
        middle_json,
        source_bytes=source_bytes,
        file_suffix=model_json.metadata.file_suffix,
        chinesechars_config=chinesechars_config,
    )
    return middle_json


async def aio_model_json_to_middle_json(
    model_json: ModelJson,
    *,
    llm_aided_config: LLMAidedConfig,
    source_bytes: bytes | None = None,
    chinesechars_config: ChinesecharsFontConfig | None = None,
) -> MiddleJson:
    """确定性处理在线程执行，可选 LLM 增强直接异步等待。"""
    middle_json = await run_sync(build_middle_json, model_json)
    if model_json.metadata.file_suffix == "pdf":
        await aio_apply_llm_aided_postprocess(middle_json, llm_aided_config)
    if source_bytes is not None and model_json.metadata.file_suffix == "pdf":
        await run_sync(
            _maybe_apply_chinesechars_font,
            middle_json,
            source_bytes=source_bytes,
            file_suffix=model_json.metadata.file_suffix,
            chinesechars_config=chinesechars_config,
        )
    return middle_json


__all__ = ["model_json_to_middle_json", "aio_model_json_to_middle_json"]
