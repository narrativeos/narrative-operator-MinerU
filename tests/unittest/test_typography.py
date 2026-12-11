# Copyright (c) Opendatalab. All rights reserved.
"""docvortex_typography v1 的 MinerU 消费面用例（ADR D5 契约）。

覆盖：六件套校验（字段/取值域/source 枚举）、extract_typography 读取、
校验门面挂接、书级排版风格档案聚合（含栅格 visual-proxy 降权）、
以及无 typography 的 2.0 存量结果向后兼容。
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from mineru.integrations.docvortex import validate_mineru_metadata  # noqa: E402
from mineru.integrations.typography import (  # noqa: E402
    TYPOGRAPHY_EXTENSION,
    extract_typography,
    validate_typography,
)
from mineru.types import MiddleJson  # noqa: E402

from scripts.layout_quality import service  # noqa: E402
from scripts.layout_quality.typography import (  # noqa: E402
    VISUAL_PROXY_DISCOUNT,
    book_style_profile,
    extract_typography_pages,
    per_page_style_profile,
)


def _run(**overrides: Any) -> dict:
    """一个合法的文本层 run（pdf-native 三字段 + 嵌入），可整体覆盖字段。"""
    base = {
        "bbox": [0.1, 0.1, 0.5, 0.12],
        "char_count": 100,
        "font_family_raw": "ABCDEE+KaiTi",
        "font_family": "KaiTi",
        "size_pt": 10.5,
        "weight": 400,
        "font_embedded": True,
        "source": {"family": "pdf-native", "size": "pdf-native", "weight": "pdf-native"},
    }
    base.update(overrides)
    return base


def _extension(*, pages: list[dict] | None = None) -> dict:
    return {
        "version": 1,
        "pages": pages if pages is not None else [{"page_idx": 0, "runs": [_run()]}],
    }


# ---------------------------------------------------------------------------
# validate_typography：六件套字段 / 取值域 / source 枚举
# ---------------------------------------------------------------------------


def test_valid_payload_passes() -> None:
    assert validate_typography(_extension())["version"] == 1


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda ext: ext.update(version=2), id="version"),
        pytest.param(lambda ext: ext.pop("version"), id="missing-version"),
        pytest.param(lambda ext: ext.update(pages=[{"page_idx": 0, "runs": []}]), id="empty-runs"),
        pytest.param(lambda ext: ext.update(pages={"0": []}), id="pages-not-list"),
    ],
)
def test_envelope_violations_raise(mutate: Callable[[dict], None]) -> None:
    ext = _extension()
    mutate(ext)
    with pytest.raises(ValueError, match=TYPOGRAPHY_EXTENSION):
        validate_typography(ext)


def test_duplicate_page_idx_raises() -> None:
    ext = _extension(pages=[{"page_idx": 3, "runs": [_run()]}, {"page_idx": 3, "runs": [_run()]}])
    with pytest.raises(ValueError, match="重复"):
        validate_typography(ext)


def test_page_idx_must_be_output_page_member() -> None:
    ext = _extension(pages=[{"page_idx": 7, "runs": [_run()]}])
    validate_typography(ext, page_indices=[7, 8])
    with pytest.raises(ValueError, match="输出页索引"):
        validate_typography(ext, page_indices=[0, 1])


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("weight", 455, "weight"),  # 文档级常量不透传
        ("weight", "400", "weight"),  # 类型守卫
        ("weight", None, "weight"),  # 恒存在, 无 null 态
        ("size_pt", 1.0, "1.0"),  # 未归一原始值禁止透传
        ("size_pt", 0.5, "1.0"),
        ("size_pt", 10.55, "0.1pt"),  # 0.1pt 网格守卫
        ("font_family", 42, "字符串"),
        ("font_embedded", "yes", "布尔"),
    ],
)
def test_run_field_domain_guards(field: str, value: Any, match: str) -> None:
    ext = _extension(pages=[{"page_idx": 0, "runs": [_run(**{field: value})]}])
    with pytest.raises(ValueError, match=match):
        validate_typography(ext)


@pytest.mark.parametrize(
    ("source", "match"),
    [
        ({"family": "pdf-native", "size": "pdf-native", "weight": "pdf-native", "familyx": "pdf-native"}, "未知键"),
        ({"family": "guess", "size": "pdf-native", "weight": "pdf-native"}, "枚举越界"),
        ({"family": "droid-cjk-substitute", "size": "pdf-native"}, "缺 'weight'"),  # weight=400 非哨兵必须带键
    ],
)
def test_source_object_guards(source: dict, match: str) -> None:
    ext = _extension(pages=[{"page_idx": 0, "runs": [_run(source=source)]}])
    with pytest.raises(ValueError, match=match):
        validate_typography(ext)


def test_null_field_without_source_key() -> None:
    """栅格视觉代理形态：family 置 null 且 source 不出现 family 键；weight 哨兵 0 同规则。"""
    run = {
        "bbox": [0.1, 0.1, 0.5, 0.12],
        "char_count": 50,
        "font_family_raw": None,
        "font_family": None,
        "size_pt": 9.0,
        "weight": 400,
        "font_embedded": None,
        "source": {"size": "visual-proxy", "weight": "visual-proxy"},
    }
    validate_typography({"version": 1, "pages": [{"page_idx": 0, "runs": [run]}]})


def test_null_family_with_stale_source_key_raises() -> None:
    ext = _extension(pages=[{"page_idx": 0, "runs": [_run(font_family=None)]}])
    with pytest.raises(ValueError, match="为 null"):
        validate_typography(ext)


def test_unknown_weight_sentinel_without_source_key_passes() -> None:
    """weight=0 是 unknown 哨兵：非 null 但按“缺失”对待，source.weight 不得出现。"""
    run = _run(weight=0)
    run["source"] = {"family": "pdf-native", "size": "pdf-native"}
    validate_typography({"version": 1, "pages": [{"page_idx": 0, "runs": [run]}]})


# ---------------------------------------------------------------------------
# extract_typography 与校验门面挂接
# ---------------------------------------------------------------------------


def test_extract_from_dict_and_typed_middle() -> None:
    middle_dict = {
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "metadata": {"file_suffix": "pdf", "producer": {"name": "mineru", "version": "4.4.4+narrative"}},
        "extensions": {TYPOGRAPHY_EXTENSION: _extension()},
        "is_full_document": True,
        "pages": [{"page_idx": 0, "blocks": []}],
    }
    assert extract_typography(middle_dict) == _extension()
    typed = MiddleJson.from_dict(middle_dict)
    assert extract_typography(typed) == _extension()
    assert extract_typography({"extensions": {}}) is None
    assert extract_typography(MiddleJson.from_dict({**middle_dict, "extensions": {}})) is None


def test_validate_mineru_metadata_accepts_and_rejects_typography() -> None:
    middle_dict = {
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "metadata": {"file_suffix": "pdf", "producer": {"name": "mineru", "version": "4.4.4+narrative"}},
        "extensions": {TYPOGRAPHY_EXTENSION: _extension()},
        "is_full_document": True,
        "pages": [{"page_idx": 0, "blocks": []}],
    }
    validate_mineru_metadata(MiddleJson.from_dict(middle_dict))
    broken = copy.deepcopy(middle_dict)
    broken["extensions"][TYPOGRAPHY_EXTENSION]["pages"][0]["runs"][0]["weight"] = 480
    with pytest.raises(ValueError, match="weight"):
        validate_mineru_metadata(MiddleJson.from_dict(broken))
    # page_idx 越出输出页集合：校验门面的成员关系检查
    outside = copy.deepcopy(middle_dict)
    outside["extensions"][TYPOGRAPHY_EXTENSION]["pages"][0]["page_idx"] = 9
    with pytest.raises(ValueError, match="输出页索引"):
        validate_mineru_metadata(MiddleJson.from_dict(outside))


# ---------------------------------------------------------------------------
# 书级排版风格档案聚合
# ---------------------------------------------------------------------------


def test_extract_typography_pages_maps_runs_by_page() -> None:
    middle = {
        "extensions": {
            TYPOGRAPHY_EXTENSION: {
                "version": 1,
                "pages": [
                    {"page_idx": 2, "runs": [_run()]},
                    {"page_idx": 0, "runs": [_run(font_family="Arial")]},
                ],
            }
        }
    }
    pages = extract_typography_pages(middle)
    assert sorted(pages) == [0, 2]
    assert extract_typography_pages({"extensions": {}}) == {}
    assert extract_typography_pages(None) == {}


def test_per_page_profile_buckets_sources_and_rates() -> None:
    substitute = _run(
        char_count=25,
        font_family_raw="\ufffd\xfe SimSun",
        font_family="Droid Sans Fallback",
        weight=0,
        font_embedded=False,
        source={"family": "droid-cjk-substitute", "size": "pdf-native"},
    )
    proxy = _run(char_count=25, source={"family": "pdf-native", "size": "bbox-proxy", "weight": "pdf-native"})
    profile = per_page_style_profile(0, [_run(), substitute, proxy])
    assert profile["substitute_share"] == pytest.approx(25.0 / 150.0, abs=1e-3)
    assert profile["size_proxy_share"] == pytest.approx(25.0 / 150.0, abs=1e-3)
    assert profile["embedded_rate"] == pytest.approx(125.0 / 150.0, abs=1e-3)
    assert profile["visual_proxy"] is False


def test_visual_proxy_page_only_contributes_size_and_weight_with_discount() -> None:
    raster_run = {
        "bbox": [0.1, 0.1, 0.5, 0.12],
        "char_count": 400,
        "font_family_raw": None,
        "font_family": None,
        "size_pt": 12.0,
        "weight": 700,
        "font_embedded": None,
        "source": {"size": "visual-proxy", "weight": "visual-proxy"},
    }
    raster = per_page_style_profile(0, [raster_run])
    assert raster["visual_proxy"] is True
    assert raster["families"] == {}
    assert raster["embedded_rate"] is None
    assert raster["char_count"] == pytest.approx(400 * VISUAL_PROXY_DISCOUNT)

    text = per_page_style_profile(1, [_run()])
    profile = book_style_profile([raster, text])
    assert profile["raster_pages"] == 1
    assert profile["text_pages"] == 1
    # 栅格页只进 size/weight 分布（降权 0.5），不进家族统计
    assert profile["dominant_family"] == "KaiTi"
    # 栅格页按 D4 只入 size/weight 分布：全书 size 主峰因此是代理字号 12.0
    assert profile["body_size_pt"] == 12.0
    assert "12.0" in profile["sizes"]
    assert profile["sizes"]["12.0"]["weight"] == pytest.approx(200.0)  # 400 * 0.5
    assert profile["weights"]["700"]["weight"] == pytest.approx(200.0)
    assert profile["dominant_weight"] == 700


def test_book_style_profile_fingerprint_fields() -> None:
    profiles = [
        per_page_style_profile(0, [_run()]),
        per_page_style_profile(1, [_run(font_family="SimSun")]),
    ]
    profile = book_style_profile(profiles)
    assert profile["available"] is True
    assert profile["family_diversity"] == pytest.approx(1.0)  # 两家族等权 → 归一化熵 1
    assert profile["dominant_family"] in {"KaiTi", "SimSun"}
    assert profile["substitute_rate"] == 0.0
    assert profile["body_size_pt"] == 10.5
    assert profile["embedded_rate"] == 1.0

    empty = book_style_profile([])
    assert empty["available"] is False


# ---------------------------------------------------------------------------
# Doclib 压缩合并：同源批次的 typography 并集
# ---------------------------------------------------------------------------


def test_compaction_merges_typography_by_source_page() -> None:
    from mineru.doclib.background.compaction import merge_fork_extensions

    def batch(page_idx: int, family: str, chars: int) -> dict:
        return {
            "extensions": {
                TYPOGRAPHY_EXTENSION: {
                    "version": 1,
                    "pages": [{"page_idx": page_idx, "runs": [_run(char_count=chars, font_family=family)]}],
                }
            }
        }

    # 逐批缓存已按源页号存储；合并按源页号并集，同页后批为准。
    merged = merge_fork_extensions(batch(0, "KaiTi", 50)["extensions"], batch(2, "SimSun", 30)["extensions"], [2])
    typography = merged[TYPOGRAPHY_EXTENSION]
    assert [page["page_idx"] for page in typography["pages"]] == [0, 2]
    families = [run["font_family"] for page in typography["pages"] for run in page["runs"]]
    assert families == ["KaiTi", "SimSun"]

    # 同页重叠：后批为准
    overlap = merge_fork_extensions(batch(0, "KaiTi", 50)["extensions"], batch(0, "SimSun", 30)["extensions"], [0])
    assert [run["font_family"] for page in overlap[TYPOGRAPHY_EXTENSION]["pages"] for run in page["runs"]] == ["SimSun"]


# ---------------------------------------------------------------------------
# 聚合管线端到端：向后兼容 + 书级风格档案产出
# ---------------------------------------------------------------------------


def _parse_result_stub(*, typography: dict | None = None) -> SimpleNamespace:
    """复用 test_layout_quality 的内存 ParseResult 形态（mock，不加载模型）。"""
    w, h = 595.0, 842.0
    middle: dict = {
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "metadata": {"file_suffix": "pdf", "producer": {"name": "mineru", "version": "4.4.4+narrative"}},
        "extensions": {},
        "is_full_document": True,
        "pages": [
            {
                "page_idx": 0,
                "blocks": [
                    {
                        "type": "text",
                        "index": i + 1,
                        "bbox": [80 / w, (100 + 100 * i) / h, 515 / w, (160 + 100 * i) / h],
                        "content": [{"type": "text", "content": f"para {i}"}],
                    }
                    for i in range(3)
                ],
            }
        ],
    }
    if typography is not None:
        middle["extensions"][TYPOGRAPHY_EXTENSION] = typography
    model = {
        "schema": "docvortex.model",
        "schema_version": "2.0",
        "metadata": {"file_suffix": "pdf", "producer": {"name": "mineru", "version": "4.4.4+narrative"}},
        "extensions": {"docvortex_layout": {"version": 1, "pages": [{"page_idx": 0, "width_pt": w, "height_pt": h}]}},
        "pages": [[{"type": "text", "bbox": [80 / w, (100 + 100 * i) / h, 515 / w, (160 + 100 * i) / h]} for i in range(3)]],
        "page_index_map": [],
    }
    return SimpleNamespace(
        to_dict=lambda **kw: middle,
        _model_output=SimpleNamespace(to_dict=lambda **kw: model),
    )


def test_analyze_parse_result_without_typography_stays_compatible() -> None:
    """存量 2.0 结果（无 docvortex_typography）照常评分，风格档案降级。"""
    out = service.analyze_parse_result(_parse_result_stub(), book_name="legacy")
    assert 0.0 <= out["score"]["value"] <= 1.0
    assert out["style_profile"] == {"available": False, "pages": []}


def test_analyze_parse_result_with_typography_emits_style_profile() -> None:
    substitute = _run(
        char_count=20,
        font_family="Droid Sans Fallback",
        weight=0,
        font_embedded=False,
        source={"family": "droid-cjk-substitute", "size": "bbox-proxy"},
    )
    out = service.analyze_parse_result(
        _parse_result_stub(typography=_extension(pages=[{"page_idx": 0, "runs": [_run(), substitute]}])),
        book_name="modern",
    )
    assert 0.0 <= out["score"]["value"] <= 1.0  # 12 指标评分面不受影响
    profile = out["style_profile"]
    assert profile["available"] is True
    assert profile["pages"][0]["substitute_share"] == pytest.approx(20.0 / 120.0, abs=1e-3)
    assert profile["substitute_rate"] == pytest.approx(20.0 / 120.0, abs=1e-3)
    assert profile["body_size_pt"] == 10.5
    assert profile["dominant_family"] == "KaiTi"  # 100 字符 pdf-native 主导 20 字符替代
