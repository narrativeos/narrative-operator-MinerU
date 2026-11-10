"""大幅面页面的几何诊断。

页图进 OCR 检测前会被按长边预算缩放，字高实际由「字号 × 960 / 页面长边(pt)」决定：渲染 dpi
高低在这一步被约掉。这个诊断只报事实，不断言正文一定丢——整页拍平送检才受此限制，按块裁切
识别不受影响。
"""

from __future__ import annotations

import io
from typing import Any

import pytest
from loguru import logger
from pypdf import PdfWriter

from mineru.backend.analysis.pdf.images import (
    estimate_det_body_height_px,
    load_images_from_pdf_bytes_range,
    log_page_geometry_resolution_bound,
)

# 1772x3347pt 大幅面页面。3500px 渲染上限是实测值（由渲染回传的 scale 反推），不从
# docvortex.document.pdf.raster 导入——它不在声明过的 DocVortex API 面上。
_LARGE_PAGE_SIZE_PT = (1772, 3347)
_RENDER_EDGE_CAP_PX = 3500
_CAPPED_SCALE = _RENDER_EDGE_CAP_PX / _LARGE_PAGE_SIZE_PT[1]
_LARGE_PAGE_PIXEL_SIZE = (1854, _RENDER_EDGE_CAP_PX)
_MARKER = "大幅面页面几何"


def _pdf_bytes(pages: list[tuple[int, int]]) -> bytes:
    writer = PdfWriter()
    for width, height in pages:
        writer.add_blank_page(width=width, height=height)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class _LogCapture:
    """收集 loguru 日志行，用于断言诊断真的发出。"""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def __enter__(self) -> "_LogCapture":
        self._sink = logger.add(self.lines.append, level="DEBUG", format="{message}")
        return self

    def __exit__(self, *_exc: Any) -> None:
        logger.remove(self._sink)

    @property
    def geometry_notes(self) -> list[str]:
        return [line for line in self.lines if _MARKER in line]


class _FakeImage:
    """只提供 ``size`` 的最小替身，诊断只读这一个属性。"""

    def __init__(self, size: tuple[int, int]) -> None:
        self.size = size


class TestEstimate:
    def test_a4_at_default_dpi_keeps_body_text_legible(self) -> None:
        """A4 @200dpi：正文进检测约 12px，远高于提示阈值。"""

        height_px = estimate_det_body_height_px(200 / 72, (1654, 2339))
        assert height_px is not None
        assert 11.0 < height_px < 13.0

    def test_large_format_geometry_leaves_three_pixels(self) -> None:
        """1772x3347pt：字高由页面点尺度决定，约 3px。"""

        height_px = estimate_det_body_height_px(_CAPPED_SCALE, _LARGE_PAGE_PIXEL_SIZE)
        assert height_px is not None
        assert height_px < 4.0

    def test_render_dpi_does_not_change_the_estimate(self) -> None:
        """渲染 dpi 在 det 预算这一步被约掉：同一页面点尺度给出同一字高。"""

        capped = estimate_det_body_height_px(_CAPPED_SCALE, _LARGE_PAGE_PIXEL_SIZE)
        uncapped = estimate_det_body_height_px(200 / 72, (round(1772 * 200 / 72), round(3347 * 200 / 72)))
        assert capped is not None and uncapped is not None
        assert abs(capped - uncapped) < 0.2

    def test_unusable_inputs_return_none(self) -> None:
        assert estimate_det_body_height_px(0.0, (100, 100)) is None
        assert estimate_det_body_height_px(1.0, (0, 0)) is None


class TestGeometryNote:
    def test_normal_page_is_silent(self) -> None:
        images = [{"img_pil": _FakeImage((1654, 2339)), "scale": 200 / 72}]
        with _LogCapture() as logs:
            log_page_geometry_resolution_bound(images, start_page_id=3, dpi=200)
        assert logs.geometry_notes == []

    def test_large_format_page_reports_geometry_without_claiming_loss(self) -> None:
        images = [{"img_pil": _FakeImage(_LARGE_PAGE_PIXEL_SIZE), "scale": _CAPPED_SCALE}]
        with _LogCapture() as logs:
            log_page_geometry_resolution_bound(images, start_page_id=7, dpi=200)
        assert len(logs.geometry_notes) == 1
        line = logs.geometry_notes[0]
        assert "page_idx=7" in line
        assert "3347pt" in line
        assert "det 的长边预算" in line
        assert "整页拍平送检时" in line
        assert "按块裁切识别不受此影响" in line
        assert "整体丢失" not in line

    def test_capped_render_is_reported_as_a_note_only(self) -> None:
        """渲染被上限压过要写明，但根因仍是 det 预算，不能倒过来。"""

        images = [{"img_pil": _FakeImage(_LARGE_PAGE_PIXEL_SIZE), "scale": _CAPPED_SCALE}]
        with _LogCapture() as logs:
            log_page_geometry_resolution_bound(images, start_page_id=0, dpi=300)
        line = logs.geometry_notes[0]
        assert "渲染被上限压到 75dpi（请求 300dpi）" in line
        assert "det 的长边预算" in line

    def test_payload_without_pixel_size_is_skipped(self) -> None:
        with _LogCapture() as logs:
            log_page_geometry_resolution_bound([{"img_base64": "AAAA", "scale": 1.0}], start_page_id=0)
        assert logs.geometry_notes == []

    def test_missing_or_broken_entries_do_not_raise(self) -> None:
        with _LogCapture() as logs:
            log_page_geometry_resolution_bound(None)
            log_page_geometry_resolution_bound([{}, {"scale": 0}, {"img_pil": _FakeImage((0, 0)), "scale": 2.0}])
        assert logs.geometry_notes == []


class TestRenderFunnel:
    """诊断必须挂在真实渲染入口上，只测 helper 会漏掉整条链路。"""

    def test_large_format_page_notes_through_the_render_call(self) -> None:
        with _LogCapture() as logs:
            images = load_images_from_pdf_bytes_range(
                pdf_bytes=_pdf_bytes([_LARGE_PAGE_SIZE_PT]),
                start_page_id=0,
                end_page_id=0,
            )
        scale = float(images[0]["scale"])
        assert abs(scale - _CAPPED_SCALE) < 1e-6
        assert 74 < 72 * scale < 76
        assert len(logs.geometry_notes) == 1
        assert "page_idx=0" in logs.geometry_notes[0]

    def test_a4_page_does_not_note_through_the_render_call(self) -> None:
        with _LogCapture() as logs:
            images = load_images_from_pdf_bytes_range(
                pdf_bytes=_pdf_bytes([(595, 842), (595, 842)]),
                start_page_id=0,
                end_page_id=1,
            )
        assert [round(float(item["scale"]), 4) for item in images] == [2.7778, 2.7778]
        assert logs.geometry_notes == []

    def test_page_indices_are_absolute(self) -> None:
        """页号必须是文档绝对页号，不是窗口内序号。"""

        pages = [(595, 842)] * 5 + [_LARGE_PAGE_SIZE_PT]
        with _LogCapture() as logs:
            load_images_from_pdf_bytes_range(
                pdf_bytes=_pdf_bytes(pages),
                start_page_id=5,
                end_page_id=5,
            )
        assert len(logs.geometry_notes) == 1
        assert "page_idx=5" in logs.geometry_notes[0]


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
