# Copyright (c) Opendatalab. All rights reserved.
"""flash 按页回退（ADR-0042 S2）用例。

判据来自还原度实测：混排文档里「整页位图且无文字层」的页必须走 OCR，其余页保留原生文字层结果。
这里只测接线与边界，模型本身不在用例里跑。
"""

from __future__ import annotations

import inspect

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


class TestWindowModeSplit:
    """非 flash 档位的按页分支：同一批窗口按位图页切段，每段用自己的配置。"""

    @staticmethod
    def _windows(spans: list[tuple[int, int]]) -> list[window._ProcessingWindow]:
        total = len(spans)
        return [window._ProcessingWindow(index=i, total=total, start=a, end=b) for i, (a, b) in enumerate(spans)]

    def test_empty_mask_keeps_the_plan_identical(self) -> None:
        source = self._windows([(0, 63), (64, 100)])
        split = window._split_windows_by_page_mode(source, [], default_mode="txt")
        assert [(item.index, item.total, item.start, item.end, mode) for item, mode in split] == [
            (0, 2, 0, 63, "txt"),
            (1, 2, 64, 100, "txt"),
        ]

    def test_window_is_split_at_raster_boundaries(self) -> None:
        split = window._split_windows_by_page_mode(self._windows([(0, 9)]), [3, 4, 7], default_mode="txt")
        assert [(item.start, item.end, mode) for item, mode in split] == [
            (0, 2, "txt"),
            (3, 4, "ocr"),
            (5, 6, "txt"),
            (7, 7, "ocr"),
            (8, 9, "txt"),
        ]

    def test_indices_outside_the_plan_are_ignored(self) -> None:
        split = window._split_windows_by_page_mode(self._windows([(0, 3)]), [99], default_mode="txt")
        assert [(item.start, item.end, mode) for item, mode in split] == [(0, 3, "txt")]

    def test_default_ocr_mode_is_not_split(self) -> None:
        """整本已经是 ocr 时不需要切段：位图页本来就是 ocr。"""
        source = self._windows([(0, 9)])
        assert [(item.start, item.end, mode) for item, mode in window._split_windows_by_page_mode(source, [1, 2], default_mode="ocr")] == [
            (0, 9, "ocr")
        ]

    def test_both_window_paths_use_the_split(self) -> None:
        """同步与异步必须一视同仁，否则 SDK 与 api-server 会在同一文档上给不同结果。"""
        sync_source = inspect.getsource(window.process_pdf_windows)
        async_source = inspect.getsource(window.aio_process_pdf_windows)
        assert "_split_windows_by_page_mode" in sync_source and "_split_windows_by_page_mode" in async_source
        assert "ocr_page_indices=state.ocr_page_indices" in inspect.getsource(pipeline.analyze_pdf)
        assert "ocr_page_indices=state.ocr_page_indices" in inspect.getsource(pipeline.aio_analyze_pdf)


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

    def _prepare(self, facts: dict[str, dict[str, Any]], parse_mode: str, effort: str = "flash") -> pipeline._PDFAnalysis:
        document = _StubDocument(facts)
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(pipeline, "PDFDocument", lambda _bytes: document)
        state = pipeline._PDFAnalysis()
        try:
            pipeline._prepare_analysis(state, b"%PDF", effort, parse_mode, None)
        finally:
            monkeypatch.undo()
        return state

    def test_non_flash_tiers_also_get_a_per_page_plan(self) -> None:
        """medium 及以上也是按页定分支，模型本来就在跑，不额外加载。"""
        loads = self.loads
        state = self._prepare({"0": SCANNED_FACT, "1": VECTOR_FACT}, "auto", effort="medium")
        assert state.flash_txt_mode is False
        assert state.ocr_page_indices == (0,)
        assert loads["hybrid"] == 1 and loads["acquire"] == 1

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
