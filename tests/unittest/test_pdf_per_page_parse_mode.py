# Copyright (c) Opendatalab. All rights reserved.
"""flash 按页回退（ADR-0042 S2）用例。

判据来自还原度实测：混排文档里「整页位图且无文字层」的页必须走 OCR，其余页保留原生文字层结果。
这里只测接线与边界，模型本身不在用例里跑。
"""

from __future__ import annotations

from typing import Any

import pytest

import mineru.backend.analysis.pdf.pipeline as pipeline
import mineru.backend.analysis.pdf.window as window
import mineru.model.runtime.hybrid as hybrid_runtime
from mineru.backend.analysis.pdf.page_facts import pages_needing_ocr, with_page_modes

SCANNED_FACT = {"raster_only": True, "text_layer_chars": 0}
VECTOR_FACT = {"raster_only": False, "text_layer_chars": 2830}


def _page(marker: str) -> list[dict[str, Any]]:
    return [{"type": "text", "bbox": [0, 0, 1, 1], "content": marker}]


class TestRuns:
    def test_contiguous_pages_form_one_run(self) -> None:
        assert window._contiguous_runs([3, 4, 5], 64) == [(3, 5)]

    def test_gaps_split_runs(self) -> None:
        assert window._contiguous_runs([0, 1, 5, 9], 64) == [(0, 1), (5, 5), (9, 9)]

    def test_long_run_is_capped_by_window_size(self) -> None:
        assert window._contiguous_runs(range(0, 10), 4) == [(0, 3), (4, 7), (8, 9)]

    def test_unsorted_and_repeated_indices_are_normalized(self) -> None:
        assert window._contiguous_runs([7, 2, 2, 3], 64) == [(2, 3), (7, 7)]

    def test_empty_input_yields_no_runs(self) -> None:
        assert window._contiguous_runs([], 64) == []


class TestPlan:
    def test_only_raster_only_pages_are_candidates(self) -> None:
        facts = {"0": SCANNED_FACT, "1": VECTOR_FACT, "2": {"raster_only": False, "text_layer_chars": 0}}
        assert pages_needing_ocr(facts) == [0]

    def test_page_modes_patch_only_existing_pages(self) -> None:
        facts = {"0": {**SCANNED_FACT, "parse_mode": "txt"}, "1": {**VECTOR_FACT, "parse_mode": "txt"}}
        patched = with_page_modes(facts, {0: "ocr", 9: "ocr"})
        assert patched["0"]["parse_mode"] == "ocr"
        assert patched["1"]["parse_mode"] == "txt"
        assert set(patched) == {"0", "1"}

    def test_empty_mode_map_returns_the_same_mapping(self) -> None:
        facts = {"0": SCANNED_FACT}
        assert with_page_modes(facts, None) is facts


class TestSplice:
    def test_only_repaired_pages_are_replaced(self, monkeypatch: pytest.MonkeyPatch) -> None:
        native = [_page("p0"), _page("p1"), _page("p2"), _page("p3")]
        calls: list[tuple[int, int]] = []

        def fake_window(_bytes, _document, win, **_kwargs):
            calls.append((win.start, win.end))
            return [_page(f"ocr{index}") for index in range(win.start, win.end + 1)]

        monkeypatch.setattr(window, "_process_pdf_window", fake_window)
        merged = window._repair_raster_only_pages(
            b"%PDF", object(), native, [1, 2], page_count=4, effort="flash", image_analysis=True, hybrid_model=object()
        )
        assert calls == [(1, 2)]
        assert [page[0]["content"] for page in merged] == ["p0", "ocr1", "ocr2", "p3"]

    def test_failed_segment_keeps_native_pages(self, monkeypatch: pytest.MonkeyPatch) -> None:
        native = [_page("p0"), _page("p1")]

        def boom(*_args, **_kwargs):
            raise RuntimeError("det 崩了")

        monkeypatch.setattr(window, "_process_pdf_window", boom)
        merged = window._repair_raster_only_pages(
            b"%PDF", object(), native, [1], page_count=2, effort="flash", image_analysis=True, hybrid_model=object()
        )
        assert [page[0]["content"] for page in merged] == ["p0", "p1"]

    def test_missing_model_context_leaves_result_untouched(self) -> None:
        native = [_page("p0"), _page("p1")]
        merged = window._repair_raster_only_pages(
            b"%PDF", object(), native, [1], page_count=2, effort="flash", image_analysis=True, hybrid_model=None
        )
        assert merged == native


class _StubDocument:
    """只实现准备阶段用到的接口。"""

    def __init__(self, facts: dict[str, dict[str, Any]]) -> None:
        self.facts = facts
        self.closed = False

    @property
    def page_count(self) -> int:
        return len(self.facts)

    def page_size(self, page_idx: int) -> tuple[float, float]:
        return 612.0, 792.0

    def page_rotation(self, page_idx: int) -> int:
        return 0

    def page_char_count(self, page_idx: int) -> int:
        return int(self.facts[str(page_idx)]["text_layer_chars"])

    def get_page_image_bboxes(self, page_idx: int) -> list[Any]:
        return [(0.0, 0.0, 612.0, 792.0)] if self.facts[str(page_idx)]["raster_only"] else []

    def classify(self) -> str:
        return "txt"

    def close(self) -> None:
        self.closed = True


class _StubModel:
    def __init__(self) -> None:
        self.device = "cpu"


class TestPrepare:
    @pytest.fixture(autouse=True)
    def _stub_runtime(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.loads: dict[str, int] = {"hybrid": 0, "acquire": 0}
        loads = self.loads

        class Singleton:
            def get_model(self) -> _StubModel:
                loads["hybrid"] += 1
                return _StubModel()

        monkeypatch.setattr(hybrid_runtime, "HybridLocalModelContextSingleton", Singleton)
        monkeypatch.setattr(pipeline, "acquire_document", lambda *_a, **_k: loads.__setitem__("acquire", loads["acquire"] + 1))
        monkeypatch.setattr(pipeline, "release_document", lambda *_a, **_k: None)

    def _prepare(self, facts: dict[str, dict[str, Any]], parse_mode: str) -> pipeline._PDFAnalysis:
        document = _StubDocument(facts)
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(pipeline, "PDFDocument", lambda _bytes: document)
        state = pipeline._PDFAnalysis()
        try:
            pipeline._prepare_analysis(state, b"%PDF", "flash", parse_mode, None)
        finally:
            monkeypatch.undo()
        return state

    def test_mixed_document_plans_a_per_page_split(self) -> None:
        loads = self.loads
        state = self._prepare({"0": SCANNED_FACT, "1": VECTOR_FACT}, "auto")
        assert state.flash_txt_mode is True
        assert state.ocr_page_indices == (0,)
        assert loads["hybrid"] == 1 and loads["acquire"] == 1

    def test_all_vector_document_does_not_load_ocr(self) -> None:
        loads = self.loads
        state = self._prepare({"0": VECTOR_FACT, "1": VECTOR_FACT}, "auto")
        assert state.ocr_page_indices == ()
        assert loads["hybrid"] == 0

    def test_explicit_txt_is_not_overridden(self) -> None:
        """显式 txt 是用户选定的分支，不静默改成按页回退。"""
        loads = self.loads
        state = self._prepare({"0": SCANNED_FACT, "1": VECTOR_FACT}, "txt")
        assert state.ocr_page_indices == ()
        assert loads["hybrid"] == 0
        assert state.flash_txt_mode is True

    def test_facts_are_collected_once_and_shared_with_build(self) -> None:
        loads = self.loads
        state = self._prepare({"0": SCANNED_FACT, "1": VECTOR_FACT}, "auto")
        assert state.page_facts is not None
        model_list = [_page("p0"), _page("p1")]
        result = pipeline._build_pdf_analysis_result(state, model_list, "flash", 0.0)
        assert result.page_facts is not None
        assert result.page_facts["0"]["parse_mode"] == "ocr"
        assert result.page_facts["1"]["parse_mode"] == "txt"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
