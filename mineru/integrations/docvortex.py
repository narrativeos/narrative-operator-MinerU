"""校验 MinerU 产品扩展，共享文档协议由 DocVortex 统一维护。"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from docvortex.errors import DocumentError
from pydantic import BaseModel, ConfigDict, JsonValue
from docvortex.schema import DocumentProperties, FileSuffix, MiddleJson, ModelJson
from docvortex.document.contracts import HtmlSourceContext

from ..backend.analysis.pdf.page_facts import PAGE_FACTS_KEY, validate_page_facts
from ..errors import InvalidRequestError
from .chinesechars_font import CHINESECHARS_FONT_EXTENSION, validate_chinesechars_font
from .typography import TYPOGRAPHY_EXTENSION, validate_typography
from ..types import Tier


@contextmanager
def translate_document_errors(*, native_input: bool = False) -> Iterator[None]:
    """只映射共享引擎已确认的输入错误，不将程序错误或模型失败泛化成坏文件。"""
    from lxml.etree import XMLSyntaxError

    try:
        yield
    except DocumentError as exc:
        code = "file_corrupted" if exc.code == "open_failed" else exc.code
        if code in {"resource_limit", "file_corrupted", "file_encrypted", "file_type_unsupported", "file_too_large"}:
            raise InvalidRequestError(code, exc.message, exc.param) from exc
        raise
    except (BadZipFile, ParseError, XMLSyntaxError) as exc:
        if not native_input:
            raise
        raise InvalidRequestError("file_corrupted", str(exc), "input") from exc
    except ValueError as exc:
        # 分页异常只能来自已加载的可选模块；旧版本和禁用路径无需尝试导入它。
        if sys.modules.get("docvortex.document.image_pagination") is not None:
            from docvortex.document.image_pagination import ImagePaginationLimitError

            if isinstance(exc, ImagePaginationLimitError):
                raise InvalidRequestError("resource_limit", str(exc), "input") from exc
        raise


@contextmanager
def translate_resource_limit() -> Iterator[None]:
    """将共享文档资源限制映射为产品输入错误，其他文档异常保留原有处理。"""
    try:
        yield
    except DocumentError as exc:
        if exc.code == "resource_limit":
            raise InvalidRequestError(exc.code, exc.message, exc.param) from exc
        raise


class MinerUMetadata(BaseModel):
    """仅记录实际执行的产品档位和最终文字提取模式。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    tier: Literal["flash", "basic", "standard", "advanced"]
    parse_mode: Literal["txt", "ocr"]


MINERU_METADATA_KEY = "mineru"


def build_metadata(*, effort: str, parse_mode: str) -> dict[str, JsonValue]:
    """将分析结果的实际 effort 映射为产品档位，不记录请求值。"""
    tiers = {"flash": "flash", "medium": "basic", "high": "standard", "xhigh": "advanced"}
    if effort not in tiers:
        raise ValueError(f"Unsupported actual analyze effort: {effort}")
    metadata = MinerUMetadata.model_validate({"tier": tiers[effort], "parse_mode": parse_mode})
    return {"mineru": metadata.model_dump(mode="json")}


def read_source_properties(
    data: bytes,
    suffix: FileSuffix,
    source_context: HtmlSourceContext | None = None,
) -> DocumentProperties:
    """提取原始属性，资源限制立即终止处理，其他属性失败仅记录诊断。"""
    from docvortex import extract_metadata
    from loguru import logger

    try:
        with translate_resource_limit():
            result = extract_metadata(data, file_suffix=suffix, source_context=source_context)
    except DocumentError as exc:
        logger.warning("metadata_unavailable: source metadata skipped: {}", exc)
        return DocumentProperties()
    for diagnostic in result.diagnostics:
        logger.warning("metadata_diagnostic: {}", diagnostic.message)
    return result.metadata.document or DocumentProperties()


def actual_parse_tier(document: object, *, fallback: Tier) -> Tier:
    """从解析结果里取**实际**执行档位，取不到就退回调用方给出的有效档位。

    档位由 `build_metadata` 写进文档的 `extensions["mineru"]`，记录的是实际 effort 映射出的
    产品档位，不是请求值；上游 Tasks 面把它逐文件回上到 `files[i].parse.tier`。原生文档路径
    可能不写这段扩展，那时有效档位就是答案，所以这里是回退而不是报错。扩展可能挂在文档上、
    也可能挂在 metadata 里（两种构造路径都存在），读取只做最小容忍。
    """
    for holder in (document, getattr(document, "metadata", None)):
        extensions = None
        if isinstance(holder, dict):
            extensions = holder.get("extensions")
        elif holder is not None:
            extensions = getattr(holder, "extensions", None)
        raw = extensions.get(MINERU_METADATA_KEY) if isinstance(extensions, dict) else None
        if isinstance(raw, dict):
            try:
                return MinerUMetadata.model_validate(raw).tier
            except ValueError:
                return fallback
    return fallback


def with_mineru_metadata(document: ModelJson | MiddleJson, metadata: MinerUMetadata) -> None:
    """附加产品扩展并保留其他应用信息，不修改文档生产者。"""
    document.extensions = {**document.extensions, "mineru": metadata.model_dump(mode="json")}


def validate_mineru_metadata(document: ModelJson | MiddleJson) -> None:
    """只校验已存在的 MinerU 扩展，原生及其他生产者文档可直接消费。"""
    if "mineru" in document.extensions:
        MinerUMetadata.model_validate(document.extensions["mineru"])
    if PAGE_FACTS_KEY in document.extensions:
        validate_page_facts(document.extensions[PAGE_FACTS_KEY])
    if TYPOGRAPHY_EXTENSION in document.extensions:
        # 排版扩展的 page_idx 是输出页索引，只在文档确实带该键时校验成员关系。
        validate_typography(
            document.extensions[TYPOGRAPHY_EXTENSION],
            page_indices=[page.page_idx for page in document.pages],
        )
    if CHINESECHARS_FONT_EXTENSION in document.extensions:
        # 双轴识别扩展的 crops/pending 键式含输出页索引，同口径校验成员关系。
        validate_chinesechars_font(
            document.extensions[CHINESECHARS_FONT_EXTENSION],
            page_indices=[page.page_idx for page in document.pages],
        )


__all__ = [
    "MINERU_METADATA_KEY",
    "actual_parse_tier",
    "read_source_properties",
    "translate_resource_limit",
    "translate_document_errors",
    "MinerUMetadata",
    "build_metadata",
    "with_mineru_metadata",
    "validate_mineru_metadata",
]
