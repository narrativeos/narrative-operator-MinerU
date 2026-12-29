# Copyright (c) Opendatalab. All rights reserved.
"""chinesechars_font 扩展的 MinerU 消费面用例（ChineseCharacters 件 198 接入）。

覆盖：四段（crops/pending/resolved/parked）结构校验、键式与枚举守卫、
销账不抹痕迹契约、校验门面挂接、postprocess 挂点的配置回退语义、
PendingPolicy 的 manifest 读取回退、以及单字切分与特征字选择（不依赖权重）。
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from mineru.backend.postprocess.chinesechars_font import (  # noqa: E402
    PendingPolicy,
    feature_char_metrics,
    select_feature_chars,
    segment_block_crop,
)
from mineru.backend.postprocess.document import _maybe_apply_chinesechars_font  # noqa: E402
from mineru.integrations.chinesechars_font import (  # noqa: E402
    CHINESECHARS_FONT_EXTENSION,
    TAXONOMY_SEMVER,
    extract_chinesechars_font,
    validate_chinesechars_font,
)
from mineru.integrations.docvortex import validate_mineru_metadata  # noqa: E402
from mineru.types import MiddleJson  # noqa: E402

_MODEL = {"script_style": "mkpoli/glyph-style v0.6.0", "typeface": "chinese-characters P2 基线"}


def _crop(key: str, *, page_idx: int | None = None) -> dict:
    return {
        "han": key.split(":")[2],
        "script": {"coarse": "ming", "confidence": 0.93},
        "typeface": {"category": "song/modern", "family": "source-han-serif", "confidence": 0.97},
        "source": "model",
        "cache": "crops/0.png",
        **({"page_idx": page_idx} if page_idx is not None else {}),
    }


def _pending(key: str, **overrides: Any) -> dict:
    page_idx, block_id, han = key.split(":")
    entry: dict[str, Any] = {
        "han": han,
        "page_idx": int(page_idx),
        "block_id": block_id,
        "bbox": [0.1, 0.1, 0.5, 0.2],
        "cache": "crops/0.png",
        "reason": "low-confidence",
        "candidates": [{"script": "ming", "score": 0.4}],
        "model": dict(_MODEL),
        "taxonomy_semver": TAXONOMY_SEMVER,
        "attempt": 1,
        "first_seen": "2026-12-30",
    }
    entry.update(overrides)
    return entry


def _extension(**sections: Any) -> dict:
    ext: dict[str, Any] = {
        "taxonomy_semver": TAXONOMY_SEMVER,
        "pending_policy": PendingPolicy().snapshot(),
        "model": dict(_MODEL),
    }
    ext.update(sections)
    return ext


# ---------------------------------------------------------------------------
# validate_chinesechars_font：结构 / 枚举 / 键式守卫
# ---------------------------------------------------------------------------


def test_valid_payload_passes() -> None:
    ext = _extension(
        crops={"0:b1:U+8B6C": _crop("0:b1:U+8B6C")},
        pending={"1:b2:U+56E2": _pending("1:b2:U+56E2")},
    )
    assert validate_chinesechars_font(ext) is ext


def test_missing_key_without_data_is_not_an_error() -> None:
    # 无键 = 无数据：校验只在键存在时调用；extract 返回 None。
    assert extract_chinesechars_font({"extensions": {}}) is None
    assert extract_chinesechars_font({"extensions": {CHINESECHARS_FONT_EXTENSION: _extension()}}) is not None


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda ext: ext.update(taxonomy_semver="1.0.1"), "taxonomy_semver"),
        (lambda ext: ext.update(unknown_section={}), "未知键"),
        (lambda ext: ext.update(crops={"bad-key": _crop("0:b1:U+8B6C")}), "键不符合"),
        (lambda ext: ext.update(model={}), "空对象"),
        (lambda ext: ext.update(pending_policy={"family_threshold": 0.0}), "pending_policy"),
    ],
)
def test_envelope_violations_raise(mutate: Any, match: str) -> None:
    ext = _extension()
    mutate(ext)
    with pytest.raises(ValueError, match=CHINESECHARS_FONT_EXTENSION):
        validate_chinesechars_font(ext)


def test_crop_han_must_match_key() -> None:
    ext = _extension(crops={"0:b1:U+8B6C": _crop("0:b1:U+8B6C", page_idx=0)})
    validate_chinesechars_font(ext)
    broken = copy.deepcopy(ext)
    broken["crops"]["0:b1:U+8B6C"]["han"] = "U+56E2"
    with pytest.raises(ValueError, match="码位不一致"):
        validate_chinesechars_font(broken)


def test_confidence_domain_guard() -> None:
    ext = _extension(crops={"0:b1:U+8B6C": _crop("0:b1:U+8B6C")})
    broken = copy.deepcopy(ext)
    broken["crops"]["0:b1:U+8B6C"]["script"]["confidence"] = 1.5
    with pytest.raises(ValueError, match="越界"):
        validate_chinesechars_font(broken)


def test_family_uncatalogued_requires_observed_family() -> None:
    ext = _extension(pending={"0:b1:U+56E2": _pending("0:b1:U+56E2", reason="family-uncatalogued")})
    with pytest.raises(ValueError, match="observed_family"):
        validate_chinesechars_font(ext)
    ext2 = _extension(
        pending={"0:b1:U+56E2": _pending("0:b1:U+56E2", reason="family-uncatalogued", observed_family="SimSun")}
    )
    validate_chinesechars_font(ext2)


def test_candidates_exactly_one_axis_per_entry() -> None:
    ext = _extension(
        pending={
            "0:b1:U+56E2": _pending(
                "0:b1:U+56E2",
                candidates=[{"script": "ming", "score": 0.4}, {"typeface_category": "gothic", "score": 0.9}],
            )
        }
    )
    validate_chinesechars_font(ext)
    broken = _extension(
        pending={
            "0:b1:U+56E2": _pending(
                "0:b1:U+56E2",
                candidates=[{"script": "ming", "score": 0.4, "typeface_category": "gothic"}],
            )
        }
    )
    with pytest.raises(ValueError, match="恰好一轴"):
        validate_chinesechars_font(broken)


def test_page_idx_membership() -> None:
    ext = _extension(pending={"7:b1:U+56E2": _pending("7:b1:U+56E2")})
    validate_chinesechars_font(ext, page_indices=[7, 8])
    with pytest.raises(ValueError, match="输出页索引"):
        validate_chinesechars_font(ext, page_indices=[0, 1])


def test_resolved_requires_crop_counterpart() -> None:
    """销账不抹痕迹：resolved 键必须在 crops 有对应落账。"""
    resolved_entry = {
        "han": "U+56E2",
        "typeface": {"category": "gothic", "family": "smiley-sans", "confidence": 0.9},
        "source": "pending-resolved",
        "resolved_by": {
            "taxonomy_semver_before": "1.0.0",
            "after": "1.0.0",
            "family_added": "smiley-sans",
            "attempt": 1,
        },
    }
    ext = _extension(
        crops={"0:b1:U+56E2": _crop("0:b1:U+56E2")},
        resolved={"0:b1:U+56E2": resolved_entry},
    )
    validate_chinesechars_font(ext)
    orphan = copy.deepcopy(ext)
    orphan["resolved"] = {"9:b2:U+56E2": resolved_entry}
    with pytest.raises(ValueError, match="销账不抹痕迹"):
        validate_chinesechars_font(orphan)


# ---------------------------------------------------------------------------
# 校验门面挂接（与 typography 同一入口）
# ---------------------------------------------------------------------------


def _middle_dict(**sections: Any) -> dict:
    return {
        "schema": "docvortex.middle",
        "schema_version": "2.1",
        "metadata": {"file_suffix": "pdf", "producer": {"name": "mineru", "version": "4.5.6+narrative"}},
        "extensions": {CHINESECHARS_FONT_EXTENSION: _extension(**sections)},
        "is_full_document": True,
        "pages": [{"page_idx": 0, "blocks": []}],
    }


def test_validate_mineru_metadata_accepts_and_rejects_extension() -> None:
    middle = MiddleJson.from_dict(_middle_dict(crops={"0:b1:U+8B6C": _crop("0:b1:U+8B6C")}))
    validate_mineru_metadata(middle)
    broken_dict = _middle_dict(crops={"0:b1:U+8B6C": _crop("0:b1:U+8B6C")})
    broken_dict["extensions"][CHINESECHARS_FONT_EXTENSION]["crops"]["0:b1:U+8B6C"]["source"] = "guess"
    with pytest.raises(ValueError, match="source"):
        validate_mineru_metadata(MiddleJson.from_dict(broken_dict))


# ---------------------------------------------------------------------------
# postprocess 挂点：配置回退与静默跳过语义
# ---------------------------------------------------------------------------


def _stub_apply(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []
    monkeypatch.setattr(
        "mineru.backend.postprocess.document.apply_chinesechars_font",
        lambda middle, *, source_bytes, config, **kw: calls.append(config),
    )
    return calls


def _global_config(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> Any:
    from mineru import config as config_module

    cfg = config_module.ChinesecharsFontConfig(**overrides)
    monkeypatch.setattr(config_module, "get_config", lambda: SimpleNamespace(chinesechars_font=cfg))
    return cfg


def test_hook_skips_without_source_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _stub_apply(monkeypatch)
    _global_config(monkeypatch, package_dir="/tmp/pkg")
    _maybe_apply_chinesechars_font(None, source_bytes=None, file_suffix="pdf", chinesechars_config=None)
    assert calls == []


def test_hook_skips_for_non_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _stub_apply(monkeypatch)
    _global_config(monkeypatch, package_dir="/tmp/pkg")
    _maybe_apply_chinesechars_font(None, source_bytes=b"x", file_suffix="docx", chinesechars_config=None)
    assert calls == []


def test_hook_falls_back_to_global_config_when_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """analyze 默认路径不传 config：回退全局配置（件 198 演示前踩过的洞）。"""
    calls = _stub_apply(monkeypatch)
    cfg = _global_config(monkeypatch, package_dir=str(tmp_path))
    _maybe_apply_chinesechars_font(None, source_bytes=b"x", file_suffix="pdf", chinesechars_config=None)
    assert calls == [cfg]


def test_hook_skips_when_global_disabled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = _stub_apply(monkeypatch)
    _global_config(monkeypatch, enabled=False, package_dir=str(tmp_path))
    _maybe_apply_chinesechars_font(None, source_bytes=b"x", file_suffix="pdf", chinesechars_config=None)
    assert calls == []


def test_hook_honours_explicit_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from mineru.config import ChinesecharsFontConfig

    calls = _stub_apply(monkeypatch)
    explicit = ChinesecharsFontConfig(package_dir=str(tmp_path))
    _maybe_apply_chinesechars_font(None, source_bytes=b"x", file_suffix="pdf", chinesechars_config=explicit)
    assert calls == [explicit]


# ---------------------------------------------------------------------------
# PendingPolicy：manifest 读取回退
# ---------------------------------------------------------------------------


def test_policy_from_manifest_absent_section() -> None:
    policy = PendingPolicy.from_manifest({})
    assert policy.source == "documented-defaults"
    assert policy.family_threshold == 0.60


def test_policy_from_manifest_present_and_incomplete() -> None:
    policy = PendingPolicy.from_manifest(
        {
            "pending_policy": {
                "family_threshold": 0.7,
                "category_threshold": 0.8,
                "low_threshold": 0.6,
                "max_pending_per_block": 4,
                "max_attempt": 5,
            }
        }
    )
    assert policy.source == "manifest"
    assert policy.family_threshold == 0.7
    # 缺项段同样退回默认值（warning 不抛）。
    partial = PendingPolicy.from_manifest({"pending_policy": {"family_threshold": 0.7}})
    assert partial.source == "documented-defaults"


# ---------------------------------------------------------------------------
# 切形与特征字选择（不依赖权重）
# ---------------------------------------------------------------------------


def _char_cells_image(char_boxes: list[tuple[int, int]]) -> Any:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (240, 80), "white")
    draw = ImageDraw.Draw(image)
    for left, top in char_boxes:
        draw.rectangle((left, top, left + 40, top + 40), fill="black")
    return image


def test_segment_block_crop_aligns_disjoint_boxes() -> None:
    image = _char_cells_image([(10, 20), (70, 20), (130, 20)])
    results = segment_block_crop(image, ["字", "形", "件"])
    assert all(item is not None for item in results)
    assert [item[1] for item in results if item] == ["字", "形", "件"]  # type: ignore[index]


def test_segment_block_crop_gives_up_conservatively() -> None:
    """墨段数与字数不齐且含非 CJK：整体放弃，不硬切。"""
    image = _char_cells_image([(10, 20), (70, 20)])
    results = segment_block_crop(image, ["A", "B", "C"])
    assert all(item is None for item in results)


def test_select_feature_chars_orders_and_dedups() -> None:
    from PIL import Image

    dense = _char_cells_image([(10, 20), (12, 22), (20, 28), (30, 34)])
    sparse = Image.new("RGB", (80, 80), "white")
    pairs = [("密", dense), ("密", dense), ("疏", sparse)]
    chosen = select_feature_chars(pairs)
    # 去重后密在前（墨量高者优先）；截断归调用方（[:max_pending_per_block]）。
    assert [char for char, _ in chosen] == ["密", "疏"]
    metrics_dense = feature_char_metrics(dense)
    metrics_sparse = feature_char_metrics(sparse)
    assert metrics_dense[0] > metrics_sparse[0]
