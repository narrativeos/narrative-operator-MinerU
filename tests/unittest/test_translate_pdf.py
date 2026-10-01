"""翻译管线集成测试：翻译后的 MiddleJson 可渲染 Markdown 与原布局 PDF。"""

from __future__ import annotations

from io import BytesIO

from pypdf import PdfReader
from docvortex.schema import Producer

from mineru.integrations.docvortex import build_metadata
from mineru.render import PdfLayout, render_markdown, render_pdf
from mineru.translate import TranslateConfig, extract_units, translate_middle_json
from mineru.types import (
    BlockType,
    EquationInlineSpan,
    MiddleJson,
    PageInfo,
    TableAnnotationBlock,
    TableBodyBlock,
    TableBlock,
    TextBlock,
    TextSpan,
)


def _pdf_middle() -> MiddleJson:
    """构造带 PDF 几何与版式扩展的严格 MiddleJson。"""
    page = PageInfo(
        page_idx=0,
        blocks=[
            TextBlock(
                type=BlockType.TEXT,
                index=0,
                bbox=[0.1, 0.1, 0.9, 0.3],
                content=[
                    TextSpan(type="text", content="The quick brown fox "),
                    EquationInlineSpan(type="equation_inline", content="v=at"),
                    TextSpan(type="text", content=" jumps over the lazy dog."),
                ],
            ),
        ],
    )
    return MiddleJson(
        pages=[page],
        is_full_document=True,
        metadata={"file_suffix": "pdf", "producer": Producer(name="mineru", version="test")},
        extensions={
            **build_metadata(effort="flash", parse_mode="txt"),
            "docvortex_layout": {
                "version": 1,
                "pages": [{"page_idx": 0, "width_pt": 400, "height_pt": 600}],
            },
        },
    )


class _FakeEngine:
    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = mapping

    async def translate(self, text: str) -> str:
        return self.mapping[text]

    async def close(self) -> None:
        pass


def _config() -> TranslateConfig:
    return TranslateConfig(api_key="test-key", model="test-model")


def test_translate_then_render_markdown_and_original_pdf() -> None:
    """译文写回后，Markdown 与原布局 PDF 均包含译文且公式保留。"""
    middle = _pdf_middle()
    units = extract_units(middle)
    assert len(units) == 1
    engine = _FakeEngine({units[0].text: "敏捷的棕色狐狸{v0}跳过了懒狗。"})
    result = translate_middle_json(middle, _config(), engine=engine)
    assert result.stats.translated == 1
    assert result.stats.fallbacks == 0

    markdown = render_markdown(result.middle_json)
    assert "敏捷的棕色狐狸" in markdown
    assert "v=at" in markdown

    pdf_bytes = render_pdf(result.middle_json, layout=PdfLayout.ORIGINAL)
    text = PdfReader(BytesIO(pdf_bytes)).pages[0].extract_text()
    assert "敏捷的棕色狐狸" in text


def test_translate_preserves_page_geometry_for_pdf() -> None:
    """翻译不改变版式几何，PDF 页面尺寸保持原样。"""
    middle = _pdf_middle()
    units = extract_units(middle)
    engine = _FakeEngine({units[0].text: "译文段落。"})
    result = translate_middle_json(middle, _config(), engine=engine)

    layout = result.middle_json.extensions["docvortex_layout"]
    assert layout["pages"][0]["width_pt"] == 400
    assert layout["pages"][0]["height_pt"] == 600
    assert result.middle_json.pages[0].blocks[0].bbox == middle.pages[0].blocks[0].bbox

    pdf_bytes = render_pdf(result.middle_json, layout=PdfLayout.ORIGINAL)
    page = PdfReader(BytesIO(pdf_bytes)).pages[0]
    assert (float(page.mediabox.width), float(page.mediabox.height)) == (400.0, 600.0)


def _table_middle() -> MiddleJson:
    """构造含公式/代码/链接单元格的表格 MiddleJson。"""
    page = PageInfo(
        page_idx=0,
        blocks=[
            TableBlock(
                type=BlockType.TABLE,
                index=0,
                bbox=[0.1, 0.1, 0.9, 0.5],
                content=[
                    TableBodyBlock(
                        type=BlockType.TABLE_BODY,
                        index=0,
                        bbox=[0.1, 0.1, 0.9, 0.5],
                        content=(
                            "<table><tr>"
                            "<td>Name and <eq>x^2</eq></td>"
                            "<td>Value <code>a+b</code></td>"
                            '<td><a href="https://example.com">link</a></td>'
                            "</tr></table>"
                        ),
                    ),
                    TableAnnotationBlock(
                        type=BlockType.TABLE_CAPTION,
                        index=0,
                        content=[TextSpan(type="text", content="Table caption")],
                    ),
                ],
            ),
        ],
    )
    return MiddleJson(
        pages=[page],
        is_full_document=True,
        metadata={"file_suffix": "pdf", "producer": Producer(name="mineru", version="test")},
        extensions=build_metadata(effort="flash", parse_mode="txt"),
    )


def test_translate_table_renders_markdown_with_protected_elements() -> None:
    """表格译文渲染为 Markdown 时公式/代码/链接结构保留，文字被翻译。"""
    middle = _table_middle()
    units = extract_units(middle)
    mapping = {
        u.text: u.text.replace("Name", "名称").replace("Value", "数值").replace("link", "链接").replace("Table caption", "表注")
        for u in units
    }
    result = translate_middle_json(middle, _config(), engine=_FakeEngine(mapping))
    assert result.stats.translated == len(units)
    assert result.stats.failed == 0
    assert result.stats.fallbacks == 0

    markdown = render_markdown(result.middle_json)
    # 受保护元素保留
    assert "$x^2$" in markdown
    assert "`a+b`" in markdown
    assert "[链接](https://example.com)" in markdown
    # 译文写入
    assert "名称" in markdown
    assert "数值" in markdown
    assert "表注" in markdown
