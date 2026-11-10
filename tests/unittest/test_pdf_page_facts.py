# Copyright (c) Opendatalab. All rights reserved.
"""页级 PDF 原始事实（`extensions["mineru_pdf_pages"]`）用例。"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from mineru.backend.analysis.contracts import AnalysisResult
from mineru.backend.analysis.pdf import pipeline
from mineru.backend.analysis.pdf.page_facts import (
    PAGE_FACTS_KEY,
    PAGE_FACTS_VERSION,
    PageFacts,
    build_page_facts_extension,
    collect_page_facts,
    remap_page_facts,
    validate_page_facts,
)
from mineru.backend.analyze import _build_model_json


class _Box:
    """按 docvortex 的 BBox 用法提供 4 元素解包。"""

    def __init__(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self._values = (x0, y0, x1, y1)

    def __iter__(self) -> Any:
        return iter(self._values)


class _StubDocument:
    """只实现 collect_page_facts 用到的公开方法。"""

    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages = pages

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def page_size(self, page_idx: int) -> tuple[float, float]:
        return self.pages[page_idx]["size"]

    def page_rotation(self, page_idx: int) -> int:
        return self.pages[page_idx].get("rotation", 0)

    def page_char_count(self, page_idx: int) -> int:
        value = self.pages[page_idx]["chars"]
        if isinstance(value, Exception):
            raise value
        return value

    def get_page_image_bboxes(self, page_idx: int) -> list[Any]:
        return self.pages[page_idx].get("images", [])


SCANNED = {"size": (900.0, 1224.0), "chars": 0, "images": [_Box(0.0, 0.0, 900.0, 1224.0)]}
VECTOR = {"size": (900.0, 1224.0), "chars": 2830, "images": [_Box(0.0, 0.0, 45.0, 45.0)]}
BROKEN = {"size": (612.0, 792.0), "chars": RuntimeError("textpage 读不动")}


class TestCollect:
    def test_scanned_page_is_raster_only(self) -> None:
        facts = collect_page_facts(_StubDocument([SCANNED]), parse_mode="txt")
        assert facts["0"]["raster_only"] is True
        assert facts["0"]["text_layer_chars"] == 0
        assert facts["0"]["image_coverage"] == pytest.approx(1.0)
        assert facts["0"]["parse_mode"] == "txt"

    def test_vector_page_is_not_raster_only(self) -> None:
        facts = collect_page_facts(_StubDocument([VECTOR]), parse_mode="ocr")
        assert facts["0"]["raster_only"] is False
        assert facts["0"]["text_layer_chars"] == 2830
        assert facts["0"]["image_coverage"] < 0.01

    def test_unreadable_page_is_skipped_not_zeroed(self) -> None:
        """读不动的页缺席，而不是被记成「没有文字层」——后者会被当成按页选模式的依据。"""
        facts = collect_page_facts(_StubDocument([VECTOR, BROKEN]), parse_mode="txt")
        assert set(facts) == {"0"}

    def test_zero_area_page_has_no_coverage(self) -> None:
        facts = collect_page_facts(_StubDocument([{"size": (0.0, 0.0), "chars": 0}]), parse_mode="txt")
        assert facts["0"]["image_coverage"] == 0.0
        assert facts["0"]["raster_only"] is False

    def test_source_index_defaults_to_output_index(self) -> None:
        facts = collect_page_facts(_StubDocument([VECTOR, SCANNED]), parse_mode="txt")
        assert [entry["source_page_idx"] for entry in facts.values()] == [0, 1]


class TestExtension:
    def test_payload_carries_a_version(self) -> None:
        facts = collect_page_facts(_StubDocument([SCANNED]), parse_mode="txt")
        payload = build_page_facts_extension(facts)
        assert payload["version"] == PAGE_FACTS_VERSION
        assert validate_page_facts(payload)["0"].raster_only is True

    def test_version_mismatch_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="版本不匹配"):
            validate_page_facts({"version": 99, "pages": {}})

    def test_unknown_field_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            validate_page_facts({"version": PAGE_FACTS_VERSION, "pages": {"0": {"width_pt": 1}}})

    def test_resolved_mode_only(self) -> None:
        with pytest.raises(ValueError):
            PageFacts(
                width_pt=1, height_pt=1, text_layer_chars=0, image_coverage=0,
                raster_only=True, source_page_idx=0, parse_mode="auto",  # type: ignore[arg-type]
            )

    def test_remap_uses_the_page_index_map(self) -> None:
        facts = {"0": {"source_page_idx": 0}, "1": {"source_page_idx": 1}}
        assert remap_page_facts(facts, [41, 42]) == {"0": {"source_page_idx": 41}, "1": {"source_page_idx": 42}}

    def test_remap_without_map_is_a_no_op(self) -> None:
        facts = {"0": {"source_page_idx": 0}}
        assert remap_page_facts(facts, None) is facts


class TestWiring:
    def test_model_json_carries_the_extension(self) -> None:
        """事实必须落在文档扩展里，而不是页对象里——PageInfo 是严格模型。"""
        result = AnalysisResult([[]], effort="flash", parse_mode="txt", elapsed=0.1, page_facts={"0": {"width_pt": 1.0}})
        model_json = _build_model_json(result, "pdf", None, _properties())
        assert PAGE_FACTS_KEY in model_json.extensions
        assert model_json.extensions[PAGE_FACTS_KEY]["pages"] == {"0": {"width_pt": 1.0}}

    def test_pipeline_passes_the_resolved_mode(self) -> None:
        source = inspect.getsource(pipeline._build_pdf_analysis_result)
        assert "parse_mode=state.parse_mode" in source


def _properties() -> Any:
    from docvortex.schema import DocumentProperties

    return DocumentProperties()


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
