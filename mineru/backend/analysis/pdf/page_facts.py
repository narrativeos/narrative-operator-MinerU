# Copyright (c) Opendatalab. All rights reserved.
"""页级 PDF 原始事实。

MiddleJson 的 ``PageInfo`` 是严格模型，只有 ``page_idx`` 与 ``blocks``，页级附加信息不能塞进页对象。
这里沿用 ``extensions["mineru_page_types"]`` 的先例，把**原始 PDF 侧的事实**写成文档级扩展
``extensions["mineru_pdf_pages"]``，键是输出页索引，便于下游判断某一页的输出为什么长这样。

写的是事实不是结论：页面尺寸、旋转、自带文本层字符数、点阵图覆盖、这一页当时按哪条分支执行。
``text_layer_chars`` 尤其关键——它就是「这一页有没有自带文字层」的客观依据，也是 ``auto`` 需要按页
选模式的依据（见 ``docs/next/decisions/0042-per-page-parse-mode.md``）。本模块只读取 DocVortex 公开
API（``page_size`` / ``page_char_count`` / ``get_page_image_bboxes`` / ``page_rotation``），不碰私有模块。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..contracts import ResolvedParseMode

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:  # pragma: no cover - 仅类型引用，避免模块导入期拖入重依赖
    from docvortex.document.pdf import PDFDocument

PAGE_FACTS_KEY = "mineru_pdf_pages"
PAGE_FACTS_VERSION = 1

# 点阵图覆盖达到页面面积的该比例时，标记为 raster_only（整页更像一张位图而不是排版页面）。
_RASTER_ONLY_COVERAGE = 0.5


class PageFacts(BaseModel):
    """一页的原始 PDF 侧事实，字段缺失表示“没读到”，不等于 0。"""

    model_config = ConfigDict(extra="forbid")

    width_pt: float = Field(ge=0, description="页面宽度（点，未考虑旋转）")
    height_pt: float = Field(ge=0, description="页面高度（点，未考虑旋转）")
    rotation: int = Field(default=0, description="页面字典声明的标准旋转角")
    text_layer_chars: int = Field(ge=0, description="页面自带文本层的字符数；0 表示没有文字层")
    image_coverage: float = Field(ge=0, description="点阵图 bbox 面积之和占页面面积的比例（不合并重叠）")
    raster_only: bool = Field(description="没有文字层且点阵图覆盖过半页")
    source_page_idx: int = Field(ge=0, description="该页在原始 PDF 中的页索引（抽页解析时与输出索引不同）")
    parse_mode: ResolvedParseMode = Field(description="本次执行该页时实际跑的解析分支：txt 使用文字层，ocr 走 OCR")


def _image_coverage(document: PDFDocument, page_idx: int, width_pt: float, height_pt: float) -> float:
    """点阵图覆盖比例；页面面积为 0 时返回 0，不猜测。"""
    page_area = width_pt * height_pt
    if page_area <= 0:
        return 0.0
    try:
        boxes = document.get_page_image_bboxes(page_idx)
    except Exception:  # noqa: BLE001 - 图形对象读取失败时不阻塞解析， coverage 记 0
        return 0.0
    covered = 0.0
    for box in boxes:
        try:
            x0, y0, x1, y1 = box
        except (TypeError, ValueError):
            continue
        covered += max(0.0, float(x1) - float(x0)) * max(0.0, float(y1) - float(y0))
    return round(min(covered / page_area, 4.0), 4)


def collect_page_facts(
    document: PDFDocument,
    *,
    parse_mode: ResolvedParseMode,
    page_index_map: list[int] | None = None,
) -> dict[str, dict[str, Any]]:
    """收集本次解析涉及各页的原始事实，供写入 ``extensions[PAGE_FACTS_KEY]``。

    Args:
        document: 已打开的共享文档实例，在关闭前调用。
        parse_mode: 本次执行使用的解析分支。整本文档共用一个分支时逐页记同一个值；按页选分支落地后
            由调用方按页传入真实值。
        page_index_map: 输出页索引到原始页索引的映射（``page_range`` 抽页解析时非空）。

    Returns:
        ``{str(输出页索引): PageFacts 字段字典}``，读不到任何一页时返回空字典。
        写入扩展前用 :func:`build_page_facts_extension` 包上版本号。
    """
    page_count = document.page_count
    facts: dict[str, dict[str, Any]] = {}
    for output_idx in range(page_count):
        source_idx = page_index_map[output_idx] if page_index_map and output_idx < len(page_index_map) else output_idx
        try:
            width_pt, height_pt = document.page_size(source_idx)
            rotation = int(document.page_rotation(source_idx))
            chars = int(document.page_char_count(source_idx))
        except Exception:  # noqa: BLE001 - 页面读不动就让事实缺席，解析本身另有错误路径
            continue
        coverage = _image_coverage(document, source_idx, width_pt, height_pt)
        entry = PageFacts(
            width_pt=round(float(width_pt), 2),
            height_pt=round(float(height_pt), 2),
            rotation=rotation,
            text_layer_chars=chars,
            image_coverage=coverage,
            raster_only=chars == 0 and coverage >= _RASTER_ONLY_COVERAGE,
            source_page_idx=source_idx,
            parse_mode=parse_mode,
        )
        facts[str(output_idx)] = entry.model_dump(mode="json")
    return facts


def with_page_modes(
    facts: dict[str, dict[str, Any]],
    page_modes: dict[int, ResolvedParseMode] | None,
) -> dict[str, dict[str, Any]]:
    """把按页分支的结果写回事实的 ``parse_mode``。

    按页回退跳过后，整本解析分支不再等于每一页实际跑的分支；这一字段是输出的唯一真相。
    只改已有页的 parse_mode，不新增条目。
    """
    if not page_modes:
        return facts
    patched = dict(facts)
    for index, mode in page_modes.items():
        key = str(index)
        if key in patched:
            patched[key] = {**patched[key], "parse_mode": mode}
    return patched


def pages_needing_ocr(facts: dict[str, dict[str, Any]]) -> list[int]:
    """按页回退的候选页：整页位图且没有文字层。

    只看 raster_only 而不看「输出为空」：前者是输入事实，后者得先跑一遍才知道。空白页既没文字层
    也没位图，不在候选里，不会为它加载 OCR 模型。
    """
    return sorted(int(index) for index, entry in facts.items() if entry.get("raster_only"))


def build_page_facts_extension(facts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """包成扩展载荷，版本号让消费方能判断字段集。"""
    return {"version": PAGE_FACTS_VERSION, "pages": facts}


def remap_page_facts(facts: dict[str, dict[str, Any]], page_index_map: list[int] | None) -> dict[str, dict[str, Any]]:
    """把 ``source_page_idx`` 从抽页后的文档索引换回原始 PDF 页索引。

    页范围解析走的是重写后的文档，收集时两者相同；这一步与 layout geometry 的 remap 同一时机。
    """
    if not page_index_map or not facts:
        return facts
    remapped: dict[str, dict[str, Any]] = {}
    for index, entry in facts.items():
        output_idx = int(index)
        source_idx = page_index_map[output_idx] if output_idx < len(page_index_map) else output_idx
        remapped[index] = {**entry, "source_page_idx": source_idx}
    return remapped


def validate_page_facts(facts: object) -> dict[str, PageFacts]:
    """严格校验 ``extensions[PAGE_FACTS_KEY]``，非法结构直接报错而不是静默放过。"""
    if not isinstance(facts, dict):
        raise ValueError(f"{PAGE_FACTS_KEY} 必须是对象，实际是 {type(facts).__name__}")
    version = facts.get("version")
    if version != PAGE_FACTS_VERSION:
        raise ValueError(f"{PAGE_FACTS_KEY} 版本不匹配: {version!r} != {PAGE_FACTS_VERSION}")
    pages = facts.get("pages")
    if not isinstance(pages, dict):
        raise ValueError(f"{PAGE_FACTS_KEY}.pages 必须是对象")
    return {str(index): PageFacts.model_validate(entry) for index, entry in pages.items()}


__all__ = [
    "PAGE_FACTS_KEY",
    "PAGE_FACTS_VERSION",
    "PageFacts",
    "build_page_facts_extension",
    "collect_page_facts",
    "pages_needing_ocr",
    "remap_page_facts",
    "validate_page_facts",
    "with_page_modes",
]
