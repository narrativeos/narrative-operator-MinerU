# Copyright (c) Opendatalab. All rights reserved.
"""ChineseCharacters 双轴识别（书体 × 字体）的 MinerU 侧扩展契约。

ChineseCharacters 包（gitea release 附件权重，taxonomy semver 1.0.0）把解析期
的字体/书体识别结果物化为 ``extensions["chinesechars_font"]`` 命名空间：
``crops``（识别落账）与 ``pending`` / ``resolved`` / ``parked`` 三段留形待认
队列（数据标准 v1，CC 仓 commit a1cedb8 定稿）。协议身份仍是 2.0，不加新顶层
字段。本模块只读不写：从 middle.json 读出扩展并严格校验字段与取值域。与
``integrations/typography.py`` 同先例——扩展是 JsonValue 字典 + 校验函数，
不做 Pydantic 重导出，不触碰 Block/Span 语义树。

三段队列的 schema 依据（ChineseCharacters 仓 ``docs/留形待认-数据标准.md``）：

- 触发四类 reason（四行五值：第四行按机制分 ``illegible`` / ``style-ambiguous``）；
- 阈值常量从包 manifest 的 ``pending_policy`` 段读，解析时快照进扩展；
- 销账键 = crop 路径 + taxonomy_semver，``resolved`` 留痕不抹 ``crops``。
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import JsonValue

CHINESECHARS_FONT_EXTENSION = "chinesechars_font"
# 谱系版本钉死口径：包 manifest 的 taxonomy_semver（1.0.1 包扩批字族但谱系不动）。
TAXONOMY_SEMVER = "1.0.0"

# 触发 reason 全集（数据标准 §1 四行；第四行「模型出辅助标 / 书体多类并列」
# 按机制拆为两个取值）。
PENDING_REASONS = frozenset({"family-uncatalogued", "family-unresolved", "low-confidence", "illegible", "style-ambiguous"})
# 只随 illegible 触发的销账豁免：重跑字族轴无益，直接进 parked。
PARKED_IMMEDIATE_REASONS = frozenset({"illegible"})
# 标签来源枚举：font-metadata（文本层映射）> model 回退；pending-resolved 是销账落账。
FONT_SOURCES = frozenset({"model", "font-metadata", "pending-resolved"})
# pending_policy 快照键：四个阈值 + 重试上限（默认值出处=数据标准 §1/§4，
# 正式出处=包 manifest pending_policy 段，解析时快照并记 policy_source）。
PENDING_POLICY_FLOAT_FIELDS = ("family_threshold", "category_threshold", "low_threshold")
PENDING_POLICY_INT_FIELDS = ("max_pending_per_block", "max_attempt")
POLICY_SOURCES = frozenset({"manifest", "documented-defaults"})

# 队列键式：<page_idx>:<block_id>:U+<hex>（与 crops 同键，块间对账）。
# MinerU 的 block_id 是确定性 UUIDv5 字符串，不假定整数序号。
_CROP_KEY_PATTERN = re.compile(r"^(\d+):([^:\s]+):U\+([0-9A-F]{4,6})$")
_HAN_PATTERN = re.compile(r"^U\+([0-9A-F]{4,6})$")
_ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SEMVER_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
# 书体轴细型走 <coarse>/<fine> 路径（taxonomy.yaml script_styles 约定）。
_SCRIPT_FINE_PATTERN = re.compile(r"^[a-z_]+(/[a-z_]+)?$")


def extract_chinesechars_font(middle: Any) -> dict[str, Any] | None:
    """从 middle.json 读 ``chinesechars_font`` 扩展；无键返回 None。

    入参容忍 DocVortex 的 ``MiddleJson`` 与其 ``to_dict()`` 产物（两者都携带
    ``extensions`` 字典）。只读取，不校验——校验走 :func:`validate_chinesechars_font`。
    """
    extensions = middle.extensions if hasattr(middle, "extensions") else middle.get("extensions")
    if not isinstance(extensions, dict):
        return None
    raw = extensions.get(CHINESECHARS_FONT_EXTENSION)
    return raw if isinstance(raw, dict) else None


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"{CHINESECHARS_FONT_EXTENSION}: {message}")


def _parse_crop_key(key: object, where: str) -> tuple[int, str, str]:
    """校验队列/切形键式并返回 (page_idx, block_id, 4-6 位大写 hex)。"""
    _require(isinstance(key, str), f"{where} 键必须是字符串，实际是 {type(key).__name__}")
    match = _CROP_KEY_PATTERN.match(key)
    _require(match is not None, f"{where} 键不符合 <page_idx>:<block_id>:U+<hex> 式: {key!r}")
    assert match is not None  # narrowing for type checkers
    return int(match.group(1)), match.group(2), match.group(3)


def _validate_confidence(value: object, where: str) -> None:
    _require(
        isinstance(value, (int, float)) and not isinstance(value, bool) and 0.0 <= float(value) <= 1.0,
        f"{where} 置信度越界: {value!r}",
    )


def _validate_script(script: object, where: str) -> None:
    _require(isinstance(script, dict), f"{where} script 必须是对象")
    coarse = script.get("coarse")
    _require(isinstance(coarse, str) and coarse, f"{where} script.coarse 必须是非空字符串: {coarse!r}")
    fine = script.get("fine")
    if fine is not None:
        _require(
            isinstance(fine, str) and _SCRIPT_FINE_PATTERN.match(fine) is not None,
            f"{where} script.fine 不符合 <coarse>[/<fine>] 式: {fine!r}",
        )
    if "confidence" in script:
        _validate_confidence(script["confidence"], f"{where} script")


def _validate_typeface(typeface: object, where: str) -> None:
    _require(isinstance(typeface, dict), f"{where} typeface 必须是对象")
    for field in ("category", "family"):
        value = typeface.get(field)
        _require(isinstance(value, str) and value, f"{where} typeface.{field} 必须是非空字符串: {value!r}")
    if "confidence" in typeface:
        _validate_confidence(typeface["confidence"], f"{where} typeface")
    # 元数据直映（source=font-metadata）时字族名来自文本层，允许未经模型——
    # 只要求 category/family 非空，不要求 confidence。


def _validate_bbox(bbox: object, where: str) -> None:
    _require(isinstance(bbox, (list, tuple)) and len(bbox) == 4, f"{where} bbox 必须是四元数组")
    assert isinstance(bbox, (list, tuple))
    for value in bbox:
        _require(
            isinstance(value, (int, float)) and not isinstance(value, bool) and 0.0 <= float(value) <= 1.0,
            f"{where} bbox 非归一化坐标: {value!r}",
        )


def _validate_han(han: object, hex_digits: str, where: str) -> None:
    _require(isinstance(han, str), f"{where} han 必须是字符串")
    assert isinstance(han, str)
    match = _HAN_PATTERN.match(han)
    _require(match is not None, f"{where} han 不符合 U+<hex> 式: {han!r}")
    assert match is not None
    _require(match.group(1) == hex_digits, f"{where} han 与键内码位不一致: {han!r} vs {hex_digits}")


def _validate_model(models: object, where: str) -> None:
    _require(isinstance(models, dict), f"{where} model 必须是对象")
    assert isinstance(models, dict)
    _require(models, f"{where} model 不允许空对象")
    for name, value in models.items():
        _require(isinstance(name, str) and isinstance(value, str) and value, f"{where} model[{name!r}] 必须是非空字符串")


def _validate_cache(cache: object, where: str) -> None:
    _require(isinstance(cache, str) and cache.endswith(".png"), f"{where} cache 必须是 .png 路径: {cache!r}")


def _validate_pending_policy(policy: object, where: str = "pending_policy") -> None:
    _require(isinstance(policy, dict), f"{where} 必须是对象")
    assert isinstance(policy, dict)
    for field in PENDING_POLICY_FLOAT_FIELDS:
        value = policy.get(field)
        _require(
            isinstance(value, (int, float)) and not isinstance(value, bool) and 0.0 < float(value) <= 1.0,
            f"{where}.{field} 必须是 (0,1] 数值: {value!r}",
        )
    for field in PENDING_POLICY_INT_FIELDS:
        value = policy.get(field)
        _require(
            type(value) is int and value >= 1,
            f"{where}.{field} 必须是正整数: {value!r}",
        )
    policy_source = policy.get("policy_source")
    if policy_source is not None:
        _require(policy_source in POLICY_SOURCES, f"{where}.policy_source 枚举越界: {policy_source!r}")


def _validate_queue_entry(entry: object, key: str, where: str, *, section: str, require_bbox: bool) -> None:
    """pending / parked 段共用的留形件结构校验（两段同构，§8 对齐结论 3）。"""
    page_idx, block_id, hex_digits = _parse_crop_key(key, where)
    _require(isinstance(entry, dict), f"{where} 条目必须是对象")
    assert isinstance(entry, dict)
    _validate_han(entry.get("han"), hex_digits, where)
    if section == "pending":
        _require(type(entry.get("page_idx")) is int and entry["page_idx"] == page_idx, f"{where} page_idx 与键不一致")
        _require(entry.get("block_id") == block_id, f"{where} block_id 与键不一致")
    if require_bbox:
        _validate_bbox(entry.get("bbox"), where)
    _validate_cache(entry.get("cache"), where)
    reason = entry.get("reason")
    _require(reason in PENDING_REASONS, f"{where} reason 枚举越界: {reason!r}")
    observed = entry.get("observed_family")
    _require(
        reason != "family-uncatalogued" or (isinstance(observed, str) and observed),
        f"{where} family-uncatalogued 必须携带非空 observed_family",
    )
    _require(observed is None or isinstance(observed, str), f"{where} observed_family 必须是字符串或不存在")
    candidates = entry.get("candidates")
    _require(isinstance(candidates, list) and 0 < len(candidates) <= 2, f"{where} candidates 必须是 1-2 项数组")
    assert isinstance(candidates, list)
    for position, candidate in enumerate(candidates):
        _require(isinstance(candidate, dict), f"{where} candidates[{position}] 必须是对象")
        assert isinstance(candidate, dict)
        axes = [k for k in ("script", "typeface_category") if k in candidate]
        _require(len(axes) == 1, f"{where} candidates[{position}] 书体轴/字体轴恰好一轴")
        _validate_confidence(
        candidate.get("score"), f"{where} candidates[{position}]"
    )
    _validate_model(entry.get("model"), where)
    entry_semver = entry.get("taxonomy_semver")
    _require(
        isinstance(entry_semver, str) and _SEMVER_PATTERN.match(entry_semver) is not None,
        f"{where} taxonomy_semver 非法: {entry_semver!r}（销账重跑允许留捕获时旧版）",
    )
    _require(type(entry.get("attempt")) is int and entry["attempt"] >= 1, f"{where} attempt 非法: {entry.get('attempt')!r}")
    first_seen = entry.get("first_seen")
    _require(
        isinstance(first_seen, str) and _ISO_DATE_PATTERN.match(first_seen) is not None,
        f"{where} first_seen 必须是 ISO 日期: {first_seen!r}",
    )


def _validate_crop_record(entry: object, key: str, where: str) -> None:
    """crops 段落账记录校验（mineru-hook.md §2 schema）。"""
    _parse_crop_key(key, where)
    _require(isinstance(entry, dict), f"{where} 条目必须是对象")
    assert isinstance(entry, dict)
    page_idx, _block_id, hex_digits = _parse_crop_key(key, where)
    han = entry.get("han")
    _validate_han(han, hex_digits, where)
    source = entry.get("source")
    _require(source in FONT_SOURCES, f"{where} source 枚举越界: {source!r}")
    script = entry.get("script")
    typeface = entry.get("typeface")
    _require(script is not None or typeface is not None, f"{where} 至少一轴必须有结论")
    if script is not None:
        _validate_script(script, where)
    if typeface is not None:
        _validate_typeface(typeface, where)
    _validate_cache(entry.get("cache"), where)
    if "page_idx" in entry:
        _require(type(entry["page_idx"]) is int and entry["page_idx"] == page_idx, f"{where} page_idx 与键不一致")


def _validate_resolved_entry(entry: object, key: str, where: str) -> None:
    """resolved 段销账留痕校验（数据标准 §5：销账不抹痕迹）。"""
    _parse_crop_key(key, where)
    _require(isinstance(entry, dict), f"{where} 条目必须是对象")
    assert isinstance(entry, dict)
    _require(isinstance(entry.get("han"), str), f"{where} han 必须是字符串")
    _validate_typeface(entry.get("typeface"), where)
    _require(entry.get("source") == "pending-resolved", f"{where} source 必须是 pending-resolved")
    resolved_by = entry.get("resolved_by")
    _require(isinstance(resolved_by, dict), f"{where} resolved_by 必须是对象")
    assert isinstance(resolved_by, dict)
    for field in ("taxonomy_semver_before", "after"):
        _require(isinstance(resolved_by.get(field), str), f"{where} resolved_by.{field} 必须是字符串")
    _require(isinstance(resolved_by.get("family_added"), str), f"{where} resolved_by.family_added 必须是字符串")
    _require(type(resolved_by.get("attempt")) is int and resolved_by["attempt"] >= 1, f"{where} resolved_by.attempt 非法")
    if "resolved_at" in entry:
        resolved_at = entry["resolved_at"]
        _require(isinstance(resolved_at, str) and _ISO_DATE_PATTERN.match(resolved_at), f"{where} resolved_at 必须是 ISO 日期")


def validate_chinesechars_font(
    extension: JsonValue,
    *,
    page_indices: list[int] | None = None,
) -> dict[str, Any]:
    """严格校验 ``extensions[CHINESECHARS_FONT_EXTENSION]``，非法结构直接报错。

    只在键存在时调用（无键 = 无数据，不是错误）。校验 taxonomy_semver 钉死
    1.0.0、pending_policy 快照、四段（crops/pending/resolved/parked）键式与
    条目结构；``page_indices`` 给定时校验队列件与切形件的 page_idx 成员关系。
    返回扩展原字典供消费方复用。
    """
    _require(isinstance(extension, dict), f"扩展必须是对象，实际是 {type(extension).__name__}")
    assert isinstance(extension, dict)
    semver = extension.get("taxonomy_semver")
    _require(semver == TAXONOMY_SEMVER, f"taxonomy_semver 不匹配: {semver!r} != {TAXONOMY_SEMVER!r}")
    if "pending_policy" in extension:
        _validate_pending_policy(extension["pending_policy"])
    if "model" in extension:
        _validate_model(extension["model"], "model")
    allowed = {
        "taxonomy_semver",
        "pending_policy",
        "model",
        "crops",
        "pending",
        "resolved",
        "parked",
    }
    for key in extension:
        _require(key in allowed, f"扩展出现未知键: {key!r}")

    def _check_section(section: str) -> None:
        raw = extension.get(section)
        if raw is None:
            return
        _require(isinstance(raw, dict), f"{section} 必须是对象")
        assert isinstance(raw, dict)
        allowed_members = set(page_indices) if page_indices is not None else None
        for key, entry in raw.items():
            where = f"{section}[{key!r}]"
            page_idx = _parse_crop_key(key, where)[0]
            if allowed_members is not None:
                _require(page_idx in allowed_members, f"{where} page_idx 不是输出页索引成员: {page_idx}")
            if section == "crops":
                _validate_crop_record(entry, key, where)
            elif section == "resolved":
                _validate_resolved_entry(entry, key, where)
            else:  # pending 带定位三元组，parked 与 pending 同构（§8 结论 3）
                _validate_queue_entry(entry, key, where, section=section, require_bbox=True)

    for section in ("crops", "pending", "resolved", "parked"):
        _check_section(section)
    # 销账不抹痕迹：resolved 键必须在 crops 有对应落账（并存是契约，不是巧合）。
    crops = extension.get("crops")
    resolved = extension.get("resolved")
    if isinstance(resolved, dict) and isinstance(crops, dict):
        for key in resolved:
            _require(key in crops, f"resolved[{key!r}] 在 crops 中缺对应落账（销账不抹痕迹）")
    return extension


__all__ = [
    "CHINESECHARS_FONT_EXTENSION",
    "TAXONOMY_SEMVER",
    "PENDING_REASONS",
    "PARKED_IMMEDIATE_REASONS",
    "FONT_SOURCES",
    "PENDING_POLICY_FLOAT_FIELDS",
    "PENDING_POLICY_INT_FIELDS",
    "POLICY_SOURCES",
    "extract_chinesechars_font",
    "validate_chinesechars_font",
]
