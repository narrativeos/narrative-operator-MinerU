# Copyright (c) Opendatalab. All rights reserved.
"""MinerU 产品档位与 DocVortex 共享文档类型的稳定入口。"""

from __future__ import annotations
from typing import Iterable, Literal
from docvortex.schema import (
    RawBlockType,
    RAW_ALGORITHM,
    RAW_CAPTION,
    RAW_FOOTNOTE,
    RAW_FORMULA_NUMBER,
    RAW_PHONETIC,
    RAW_ONLY_BLOCK_TYPES,
    FileSuffix,
    FILE_SUFFIXES,
    BlockType,
    BlockTypes,
    PageBlockTypes,
    BLOCK_TYPES,
    PAGE_BLOCK_TYPES,
    PAGE_AUXILIARY_BLOCK_TYPES,
    MERGE_TRANSPARENT_BLOCK_TYPES,
    VISUAL_RELATION_IGNORED_TYPES,
    VISUAL_MAIN_TYPES,
    VISUAL_TYPE_MAPPING,
    BBox,
    IntBBox,
    InlineStyle,
    INLINE_STYLE_ORDER,
    TextSpan,
    EquationInlineSpan,
    CodeInlineSpan,
    NonLinkInlineSpan,
    HyperlinkSpan,
    InlineSpan,
    INLINE_SPAN_ADAPTER,
    INLINE_SPAN_LIST_ADAPTER,
    parse_inline_span,
    parse_inline_spans,
    BlockBase,
    StringContentBlock,
    InlineContentBlock,
    ContinuableTextBlockBase,
    TextBlock,
    RefTextBlock,
    TitleBlockBase,
    DocTitleBlock,
    ParagraphTitleBlock,
    PageAuxTextBlock,
    PageFootnoteBlock,
    ImagePayloadBlock,
    ImagePayloadContentBlock,
    EquationBlock,
    ImageBodyBlock,
    TableBodyBlock,
    ChartBodyBlock,
    CodeBodyBlock,
    AlgorithmBodyBlock,
    ImageAnnotationBlock,
    TableAnnotationBlock,
    ChartAnnotationBlock,
    CodeAnnotationBlock,
    ListChildBlock,
    ListBlock,
    IndexChildBlock,
    IndexBlock,
    ImageChildBlock,
    ImageBlock,
    TableChildBlock,
    TableBlock,
    ChartChildBlock,
    ChartBlock,
    CodeChildBlock,
    CodeBlock,
    PageBlock,
    Block,
    BLOCK_ADAPTER,
    parse_block,
    Producer,
    DocumentModel,
    DocumentMetadata,
    ModelJson,
    PageInfo,
    MiddleJson,
)

Tier = Literal[
    "flash",
    "basic",
    "standard",
    "advanced",
]

TIERS: tuple[Tier, ...] = (
    "flash",
    "basic",
    "standard",
    "advanced",
)

TIER_ORDER: dict[Tier, int] = {
    "flash": 0,
    "basic": 1,
    "standard": 2,
    "advanced": 3,
}

ServerTier = Literal[
    "flash",
    "basic",
    "standard",
    "advanced",
]

SERVER_TIERS: tuple[ServerTier, ...] = (
    "flash",
    "basic",
    "standard",
    "advanced",
)

# 启动模式包含自动推荐；实体档位与上限映射仍只包含四个解析档位。
ServerStartupTier = Literal["auto", "flash", "basic", "standard", "advanced"]
SERVER_STARTUP_TIERS: tuple[ServerStartupTier, ...] = ("auto", *SERVER_TIERS)

TIERS_BY_SERVER_TIER: dict[ServerTier, tuple[Tier, ...]] = {
    "flash": ("flash",),
    "basic": ("flash", "basic"),
    # 上限包含自身及全部较低档位；standard 上限不再隐含 advanced（ADR-0017 与
    # docs/next/cli/mineru-kit-api-server.md §3），需要 advanced 时显式用 advanced 上限。
    "standard": ("flash", "basic", "standard"),
    "advanced": ("flash", "basic", "standard", "advanced"),
}

# Doclib 托管质量档位是服务上限，与下方的模型准备配置分开。
ManagedServerTier = Literal["basic", "standard", "advanced"]
MANAGED_SERVER_TIERS: tuple[ManagedServerTier, ...] = ("basic", "standard", "advanced")

DeploymentTier = Literal[
    "basic",
    "standard",
]

DEPLOYMENT_TIERS: tuple[DeploymentTier, ...] = (
    "basic",
    "standard",
)


DEFAULT_QUALITY_TIER_SELECTION_ORDER: tuple[Tier, ...] = ("standard", "basic")
DEFAULT_TASK_TIER_SELECTION_ORDER: tuple[Tier, ...] = ("standard", "basic", "flash", "advanced")
QUALITY_TIERS: frozenset[Tier] = frozenset(("basic", "standard", "advanced"))
CACHED_TIER_SELECTION_ORDER: tuple[Tier, ...] = ("advanced", "standard", "basic", "flash")
PARSING_RULE_TIER_SELECTION_ORDER: tuple[Tier, ...] = (*DEFAULT_QUALITY_TIER_SELECTION_ORDER, "flash")


def validate_tier(tier: str | None) -> Tier:
    """校验公开 tier 取值，保证入口只接受 flash/basic/standard/advanced。"""
    normalized = (tier or "").strip().lower()
    if normalized in TIERS:
        return normalized  # type: ignore[return-value]
    raise ValueError(f"Unsupported tier '{tier}'. Supported tiers: {', '.join(TIERS)}")


# OCR/文本抽取模式。SDK 函数与类、CLI、Tasks/jobs 请求体、gradio 共用这一个词表：
# 早先它在七处各写了一遍字面量，新取值只会加在其中一处而不报错。
OcrMode = Literal[
    "auto",
    "txt",
    "ocr",
]

OCR_MODES: tuple[OcrMode, ...] = (
    "auto",
    "txt",
    "ocr",
)


def validate_ocr_mode(ocr_mode: str | None, *, allow_none: bool = False) -> OcrMode | None:
    """校验公开的 OCR 模式取值；`allow_none` 下 None 表示“不指定，由服务端默认”。"""
    if ocr_mode is None and allow_none:
        return None
    # 非字符串也要按非法取值报错，而不是抛 AttributeError。
    normalized = ocr_mode.strip().lower() if isinstance(ocr_mode, str) else ""
    if normalized in OCR_MODES:
        return normalized  # type: ignore[return-value]
    raise ValueError(f"Unsupported OCR mode '{ocr_mode}'. Supported modes: {', '.join(OCR_MODES)}")


def _validated_tier_set(available_tiers: Iterable[object] | str) -> set[Tier]:
    if isinstance(available_tiers, str):
        return {validate_tier(available_tiers)}
    return {validate_tier(str(item)) for item in available_tiers}


def select_default_task_tier(available_tiers: Iterable[object] | str) -> Tier | None:
    """共享 Tasks 与界面的默认选档；仅剩 Advanced 时才自动选择该档位。"""
    available = _validated_tier_set(available_tiers)
    return next((tier for tier in DEFAULT_TASK_TIER_SELECTION_ORDER if tier in available), None)


def select_default_quality_tier(available_tiers: Iterable[object] | str) -> Tier | None:
    """Select the default quality tier from discovered parse-server capabilities."""
    available = _validated_tier_set(available_tiers)
    for candidate in DEFAULT_QUALITY_TIER_SELECTION_ORDER:
        if candidate in available:
            return candidate
    return None


def select_highest_cached_tier(available_tiers: Iterable[object] | str) -> Tier | None:
    """Select the highest already-cached tier without creating a new parse."""
    available = _validated_tier_set(available_tiers)
    for candidate in CACHED_TIER_SELECTION_ORDER:
        if candidate in available:
            return candidate
    return None


def select_parsing_rule_tier(available_tiers: Iterable[object] | str | None = None) -> Tier:
    """Select parsing-rule default tier, allowing flash as a final fallback."""
    available = _validated_tier_set(available_tiers or PARSING_RULE_TIER_SELECTION_ORDER)
    for candidate in PARSING_RULE_TIER_SELECTION_ORDER:
        if candidate in available:
            return candidate
    return "flash"


class ContentType:
    """MinerU 推理及兼容输出使用的内容标签。"""

    IMAGE = "image"
    TABLE = "table"
    CHART = "chart"
    TEXT = "text"
    INTERLINE_EQUATION = "interline_equation"
    INLINE_EQUATION = "inline_equation"
    EQUATION = "equation"
    HYPERLINK = "hyperlink"


class ContentTypeV2:
    """MinerU Content List V2 的稳定内容标签。"""

    CODE = "code"
    ALGORITHM = "algorithm"
    EQUATION_INTERLINE = "equation_interline"
    IMAGE = "image"
    TABLE = "table"
    CHART = "chart"
    TABLE_SIMPLE = "simple_table"
    TABLE_COMPLEX = "complex_table"
    LIST = "list"
    LIST_TEXT = "text_list"
    LIST_REF = "reference_list"
    INDEX = "index"
    TITLE = "title"
    PARAGRAPH = "paragraph"
    SPAN_TEXT = "text"
    SPAN_EQUATION_INLINE = "equation_inline"
    SPAN_PHONETIC = "phonetic"
    SPAN_MD = "md"
    SPAN_CODE_INLINE = "code_inline"
    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"
    PAGE_NUMBER = "page_number"
    PAGE_ASIDE_TEXT = "page_aside_text"
    PAGE_FOOTNOTE = "page_footnote"


__all__ = [
    "RawBlockType",
    "RAW_ALGORITHM",
    "RAW_CAPTION",
    "RAW_FOOTNOTE",
    "RAW_FORMULA_NUMBER",
    "RAW_PHONETIC",
    "RAW_ONLY_BLOCK_TYPES",
    "FileSuffix",
    "FILE_SUFFIXES",
    "BlockType",
    "ContentType",
    "ContentTypeV2",
    "BlockTypes",
    "PageBlockTypes",
    "BLOCK_TYPES",
    "PAGE_BLOCK_TYPES",
    "PAGE_AUXILIARY_BLOCK_TYPES",
    "MERGE_TRANSPARENT_BLOCK_TYPES",
    "VISUAL_RELATION_IGNORED_TYPES",
    "VISUAL_MAIN_TYPES",
    "VISUAL_TYPE_MAPPING",
    "BBox",
    "IntBBox",
    "InlineStyle",
    "INLINE_STYLE_ORDER",
    "TextSpan",
    "EquationInlineSpan",
    "CodeInlineSpan",
    "NonLinkInlineSpan",
    "HyperlinkSpan",
    "InlineSpan",
    "INLINE_SPAN_ADAPTER",
    "INLINE_SPAN_LIST_ADAPTER",
    "parse_inline_span",
    "parse_inline_spans",
    "BlockBase",
    "StringContentBlock",
    "InlineContentBlock",
    "ContinuableTextBlockBase",
    "TextBlock",
    "RefTextBlock",
    "TitleBlockBase",
    "DocTitleBlock",
    "ParagraphTitleBlock",
    "PageAuxTextBlock",
    "PageFootnoteBlock",
    "ImagePayloadBlock",
    "ImagePayloadContentBlock",
    "EquationBlock",
    "ImageBodyBlock",
    "TableBodyBlock",
    "ChartBodyBlock",
    "CodeBodyBlock",
    "AlgorithmBodyBlock",
    "ImageAnnotationBlock",
    "TableAnnotationBlock",
    "ChartAnnotationBlock",
    "CodeAnnotationBlock",
    "ListChildBlock",
    "ListBlock",
    "IndexChildBlock",
    "IndexBlock",
    "ImageChildBlock",
    "ImageBlock",
    "TableChildBlock",
    "TableBlock",
    "ChartChildBlock",
    "ChartBlock",
    "CodeChildBlock",
    "CodeBlock",
    "PageBlock",
    "Block",
    "BLOCK_ADAPTER",
    "parse_block",
    "Producer",
    "DocumentModel",
    "DocumentMetadata",
    "ModelJson",
    "PageInfo",
    "MiddleJson",
    "Tier",
    "TIERS",
    "OcrMode",
    "OCR_MODES",
    "validate_ocr_mode",
    "TIER_ORDER",
    "ServerTier",
    "SERVER_TIERS",
    "ServerStartupTier",
    "SERVER_STARTUP_TIERS",
    "TIERS_BY_SERVER_TIER",
    "ManagedServerTier",
    "MANAGED_SERVER_TIERS",
    "DeploymentTier",
    "DEPLOYMENT_TIERS",
    "DEFAULT_QUALITY_TIER_SELECTION_ORDER",
    "DEFAULT_TASK_TIER_SELECTION_ORDER",
    "QUALITY_TIERS",
    "CACHED_TIER_SELECTION_ORDER",
    "PARSING_RULE_TIER_SELECTION_ORDER",
    "validate_tier",
    "select_default_quality_tier",
    "select_default_task_tier",
    "select_highest_cached_tier",
    "select_parsing_rule_tier",
]
