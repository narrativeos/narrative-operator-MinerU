"""flash 原生 txt 路径的丢页护栏用例。"""

from __future__ import annotations

from typing import Any

import pytest
from loguru import logger

from mineru.backend.analysis.pdf.text.raster_guard import find_empty_raster_pages, warn_empty_raster_pages


def _text_block(text: str, bbox: list[float] | None = None) -> dict[str, Any]:
    return {
        "type": "text",
        "bbox": bbox or [0.1, 0.1, 0.9, 0.2],
        "lines": [{"spans": [{"type": "text", "content": text}]}],
    }


def _image_block(bbox: list[float]) -> dict[str, Any]:
    return {"type": "image_block", "bbox": bbox}


def _page(*blocks: dict[str, Any]) -> list[dict[str, Any]]:
    return list(blocks)


FULL_PAGE = [0.0, 0.0, 1.0, 1.0]


class _LogCapture:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __enter__(self) -> "_LogCapture":
        self._sink = logger.add(self.lines.append, level="INFO", format="{message}")
        return self

    def __exit__(self, *_exc: object) -> None:
        logger.remove(self._sink)

    @property
    def warnings(self) -> list[str]:
        return [line for line in self.lines if "这些页无文本" in line]


class TestFinder:
    def test_full_page_raster_without_text_is_listed(self) -> None:
        assert find_empty_raster_pages([_page(_image_block(FULL_PAGE))]) == [0]

    def test_page_with_text_is_not_listed(self) -> None:
        assert find_empty_raster_pages([_page(_text_block("正文"), _image_block([0.2, 0.2, 0.5, 0.5]))]) == []

    def test_small_illustration_without_text_is_not_listed(self) -> None:
        """插图占页面积不到一半时不算整页扫描，避免给普通书页制造噪声。"""
        assert find_empty_raster_pages([_page(_image_block([0.2, 0.2, 0.6, 0.6]))]) == []

    def test_empty_span_text_counts_as_no_text(self) -> None:
        assert find_empty_raster_pages([_page(_text_block(""), _image_block(FULL_PAGE))]) == [0]

    def test_page_without_blocks_is_not_listed(self) -> None:
        """完全空白的页没有任何位图，归空白页而不是丢字页。"""
        assert find_empty_raster_pages([_page()]) == []


class TestWarning:
    def test_mixed_document_warns_with_pages_and_remedy(self) -> None:
        model_list = [_page(_text_block("前言")), _page(_image_block(FULL_PAGE)), _page(_image_block(FULL_PAGE))]
        with _LogCapture() as logs:
            pages = warn_empty_raster_pages(model_list, where="pdf pages 1-3")
        assert pages == [1, 2]
        assert len(logs.warnings) == 1
        line = logs.warnings[0]
        assert "页 2, 3" in line
        assert "ocr_mode=ocr" in line
        assert "basic" not in line  # 实测 basic/auto 在扫描件上更差，不能推荐它

    def test_photo_only_document_stays_silent(self) -> None:
        """整本都是照片时没字可识，不该告警。"""
        model_list = [_page(_image_block(FULL_PAGE)) for _ in range(3)]
        with _LogCapture() as logs:
            pages = warn_empty_raster_pages(model_list, where="pdf pages 1-3")
        assert pages == [0, 1, 2]
        assert logs.warnings == []

    def test_all_text_document_stays_silent(self) -> None:
        with _LogCapture() as logs:
            assert warn_empty_raster_pages([_page(_text_block("甲")), _page(_text_block("乙"))]) == []
        assert logs.warnings == []


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
