# Copyright (c) Opendatalab. All rights reserved.
"""ChineseCharacters 书体/字体双轴识别 postprocess（MinerU 件 198 接入）。

挂点与口径来源（ChineseCharacters 仓，接口约定照包 manifest 别自改）：

- ``docs/mineru-hook.md``：块级 bbox crop、长边 1024 白底 PNG 缓存、模型输入
  224 等比 padding 在 ``cc.infer`` 推理侧完成；输出挂
  ``extensions["chinesechars_font"]``，不加新顶层字段；
- ``docs/留形待认-数据标准.md``（commit a1cedb8，d5b37bf 定稿）：认不出的字
  不猜不丢，特征字（每块 ≤3）留形入 ``pending``，销账重跑只走字族轴，
  ``resolved`` 留痕不抹 ``crops``，attempt 上限进 ``parked``。

本模块做四件事：

1. :func:`resolve_chinesechars_assets`——定位包（manifest.json / taxonomy.yaml）
   与 release 附件权重目录，产出资产句柄；阈值常量从包 manifest 的
   ``pending_policy`` 段读，缺段退回数据标准记载的默认值并记 policy_source。
2. :func:`apply_chinesechars_font`——解析期写入：页渲染 → 块级 bbox 切形 →
   单字切分（投影切分，保守退化）→ 双轴分类 → crops/pending 落账。
3. :func:`reconcile_pending_fonts`——销账：字族入谱系或用户加载后只重跑字族
   轴，幂等键 = crop 路径 + taxonomy_semver。
4. 特征字选择（数据标准 §2）：结构区分度（墨量为主、连通域数为辅的代理）
   优先、同分取块内高频、去重、每块 ≤ max_pending_per_block 件。
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import re
from datetime import date
from typing import TYPE_CHECKING, Any, Iterator

from loguru import logger

# PIL 属渲染侧重依赖，门面导入链不得拉入（test_backend_architecture 门面惰性
# 门禁）：注解已因 `from __future__ import annotations` 字符串化，仅运行期函数
# 内部按需 `from PIL import Image`。

from ...integrations.chinesechars_font import (
    CHINESECHARS_FONT_EXTENSION,
    PARKED_IMMEDIATE_REASONS,
    PENDING_POLICY_FLOAT_FIELDS,
    PENDING_POLICY_INT_FIELDS,
    TAXONOMY_SEMVER,
)

# 书体轴模型 top-2 并列判定：差值小于该阈值记 style-ambiguous（数据标准 §1
# 第四行「书体轴多类并列难分」的确定性阈值化）。
_STYLE_AMBIGUOUS_MARGIN = 0.05
# 留形切分件的缓存文件名用键的小写 hex（mineru-hook.md §2 例：crops/0:3:8b6c.png）。
_CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
# 列投影空列宽达到行宽该比例才认定为字距分隔（抗噪点粘连）。
_MIN_BLANK_GAP_RATIO = 0.008
# 首基线 7 字族模型卡重建用类集合（p2 配方首批准底批，CHANGELOG 2026-12-16；
# 与 release 附件 typeface-family-best.onnx 的 7 类头逐一对应，加载时按输出
# 维度核对）。扩批 15 字族权重随 v1.1 替换后此表随包 manifest 走。
_FAMILY_MODEL_CLASSES_V1 = (
    "ipa-mincho",
    "lxgw-wenkai",
    "smiley-sans",
    "source-han-sans",
    "source-han-serif",
    "wenquanyi-micro-hei",
    "yshi-mincho",
)

if TYPE_CHECKING:  # pragma: no cover
    from PIL import Image

    from ...types import MiddleJson
    from ...config import ChinesecharsFontConfig


@dataclasses.dataclass(frozen=True, slots=True)
class PendingPolicy:
    """留形待认阈值集：正式出处是包 manifest 的 pending_policy 段。

    ``source == "documented-defaults"`` 表示包 manifest 尚无该段（1.0.0 包早于
    数据标准），退回数据标准 §1/§4 记载的默认值；快照进 middle.json 时随
    ``policy_source`` 一起记录，保证「这一页用的是哪版阈值」可追。
    """

    family_threshold: float = 0.60
    category_threshold: float = 0.70
    low_threshold: float = 0.50
    max_pending_per_block: int = 3
    max_attempt: int = 3
    source: str = "documented-defaults"

    def snapshot(self) -> dict[str, Any]:
        """解析时快照进 extensions 的形状（校验面见 integrations 契约）。"""
        snapshot: dict[str, Any] = {
        field: getattr(self, field) for field in (*PENDING_POLICY_FLOAT_FIELDS, *PENDING_POLICY_INT_FIELDS)
    }
        snapshot["policy_source"] = self.source
        return snapshot

    @staticmethod
    def from_manifest(manifest: dict[str, Any]) -> "PendingPolicy":
        """从包 manifest 读 pending_policy；缺段退回默认值并记 source。"""
        section = manifest.get("pending_policy")
        if not isinstance(section, dict):
            return PendingPolicy()
        try:
            return PendingPolicy(
                family_threshold=float(section["family_threshold"]),
                category_threshold=float(section["category_threshold"]),
                low_threshold=float(section["low_threshold"]),
                max_pending_per_block=int(section["max_pending_per_block"]),
                max_attempt=int(section["max_attempt"]),
                source="manifest",
            )
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("chinesechars_font: manifest.pending_policy 缺项（{exc}），退回数据标准默认值", exc=exc)
            return PendingPolicy()


@dataclasses.dataclass(frozen=True, slots=True)
class ChineseCharsAssets:
    """ChineseCharacters 包 + release 附件权重的解析期句柄。"""

    package_dir: pathlib.Path
    models_dir: pathlib.Path
    manifest: dict[str, Any]
    taxonomy_path: pathlib.Path
    taxonomy: dict[str, Any]
    policy: PendingPolicy
    script_model: pathlib.Path
    category_model: pathlib.Path
    family_model: pathlib.Path | None
    model_names: dict[str, str]


class AssetsError(RuntimeError):
    """资产定位失败：包或权重缺件，消息带具体缺项。"""


def _load_manifest(package_dir: pathlib.Path) -> dict[str, Any]:
    """读取并解析包目录的 manifest.json。"""
    manifest_path = package_dir / "manifest.json"
    if not manifest_path.is_file():
        raise AssetsError(f"包缺 manifest.json：{package_dir}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def _ensure_external_data_alias(model_path: pathlib.Path) -> None:
    """书体轴 release 附件的内部数据件名错位兜底。

    ``script-style-best.onnx`` 由上游 ``best.onnx`` 复存，ONNX 图内外部数据
    引用写死 ``best.onnx.data``，而附件命名是 ``script-style-best.onnx.data``。
    模型卡同名旁挂件按附件命名，这里为 onnxruntime 补一个同名符号链接（或
    拷贝，跨文件系统时），已存在则幂等跳过。
    """
    data_file = model_path.with_suffix(".onnx.data")
    if not data_file.is_file():
        return
    alias_dir = model_path.parent
    alias = alias_dir / data_file.name.replace(model_path.stem, "best", 1)
    if not alias.exists():
        try:
            alias.symlink_to(data_file.name)
        except OSError:
            import shutil

            shutil.copy2(data_file, alias)


def _reconstruct_family_card(family_model: pathlib.Path, cache_dir: pathlib.Path) -> pathlib.Path:
    """字族模型卡旁挂件缺项时按既定配方重建（release 附件未含该 json 的记差）。

    类集合 = 首基线 7 字族（排序与训练侧 ``sorted`` 口径一致），推理参数与
    大类模型卡同款（224 / binarise / 0.485 / 0.229 / 温度 1.0）。重建件与
    模型放同一目录（``cc.infer`` 要求同名旁挂），放缓存目录不动资产目录。
    """
    card = {
        "classes": list(_FAMILY_MODEL_CLASSES_V1),
        "size": 224,
        "prepare_mode": "binarise",
        "mean": 0.485,
        "std": 0.229,
        "temperature": 1.0,
        "level": "family",
        "backbone": "convnext_tiny",
        "licence": "CC BY-SA 4.0",
        "reconstructed_from": "docs/release-v1.0.0.md + docs/p2-配方.md 首基线批",
    }
    link_dir = cache_dir / "chinesechars-models"
    link_dir.mkdir(parents=True, exist_ok=True)
    card_path = link_dir / "typeface-family-best.json"
    card_path.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    model_link = link_dir / family_model.name
    if not model_link.exists():
        try:
            model_link.symlink_to(family_model)
        except OSError:
            model_link = link_dir / family_model.name
            model_link.write_bytes(family_model.read_bytes())
    return model_link


def resolve_chinesechars_assets(config: "ChinesecharsFontConfig") -> ChineseCharsAssets | None:
    """按配置定位包与权重；未启用或不可解析时返回 None（静默跳过）。

    目录解析序：配置字段 > 同名环境变量（``MINERU_CHINESECHARS_PACKAGE_DIR`` /
    ``MINERU_CHINESECHARS_MODELS_DIR``）> 两者互为默认。缺件抛 :class:`AssetsError`
    仅当显式配置了目录却缺件；纯环境探测缺件按未配置处理。
    """
    if not config.enabled:
        return None
    # 注意：pathlib.Path("") 会规范化为 "."（str 后非空），必须先用原始字符串
    # 判定“未配置”，否则 cwd 会被当成资产包目录，静默跳过失效并抛 AssetsError。
    package_raw = (config.package_dir or os.environ.get("MINERU_CHINESECHARS_PACKAGE_DIR", "")).strip()
    models_raw = (config.models_dir or os.environ.get("MINERU_CHINESECHARS_MODELS_DIR", "")).strip()
    if not package_raw and not models_raw:
        return None
    package_dir = pathlib.Path(package_raw).expanduser() if package_raw else None
    models_dir = pathlib.Path(models_raw).expanduser() if models_raw else None
    if package_dir is None:
        package_dir = models_dir
    if models_dir is None:
        models_dir = package_dir
    if not package_dir.is_dir():
        if config.package_dir or os.environ.get("MINERU_CHINESECHARS_PACKAGE_DIR"):
            raise AssetsError(f"包目录不存在：{package_dir}")
        return None

    manifest = _load_manifest(package_dir)
    semver = manifest.get("taxonomy_semver")
    if semver != TAXONOMY_SEMVER:
        raise AssetsError(f"包 taxonomy_semver 不匹配：{semver!r} != {TAXONOMY_SEMVER!r}（钉死口径见 integrations 契约）")
    taxonomy_path = package_dir / "taxonomy.yaml"
    if not taxonomy_path.is_file():
        raise AssetsError(f"包缺 taxonomy.yaml：{package_dir}")
    from cc.taxonomy import load as load_taxonomy

    taxonomy = load_taxonomy(taxonomy_path)

    script_model = models_dir / "script-style-best.onnx"
    category_model = models_dir / "typeface-category-best.onnx"
    family_model = models_dir / "typeface-family-best.onnx"
    for model in (script_model, category_model):
        if not model.is_file():
            raise AssetsError(f"模型目录缺权重附件：{model}")
    for model in (script_model, category_model, family_model):
        card = model.with_suffix(".json")
        if model.is_file() and not card.is_file() and model != family_model:
            raise AssetsError(f"模型缺同名旁挂模型卡：{card}")
    if not family_model.is_file():
        family_model = None
    _ensure_external_data_alias(script_model)
    return ChineseCharsAssets(
        package_dir=package_dir,
        models_dir=models_dir,
        manifest=manifest,
        taxonomy_path=taxonomy_path,
        taxonomy=taxonomy,
        policy=PendingPolicy.from_manifest(manifest),
        script_model=script_model,
        category_model=category_model,
        family_model=family_model,
        model_names={
            # 书体轴名取自包 manifest 的上游描述（如 mkpoli/glyph-style v0.6.0），
            # 缺段退回描述文案；hook 文档 §2 例即此形态。
            "script_style": str(
                ((manifest.get("weights") or {}).get("script_style_baseline") or {}).get(
                    "upstream", manifest.get("description", "chinese-characters 书体轴基线")
                )
            ),
            "typeface": "chinese-characters P2 基线",
        },
    )


# ── 文本与块遍历 ────────────────────────────────────────────────────────────


def iter_block_texts(block: Any) -> Iterator[str]:
    """从 MiddleJson block 依序取行内文字片段（只走 TextSpan/代码 span 的 content）。"""
    content = getattr(block, "content", None)
    if isinstance(content, str):
        yield content
        return
    if not isinstance(content, list):
        return
    for span in content:
        span_content = getattr(span, "content", None)
        if isinstance(span_content, str):
            yield span_content


_CANDIDATE_BLOCK_TYPES = frozenset({"text", "doc_title", "paragraph_title", "list", "ref_text", "table"})


def candidate_blocks(middle: "MiddleJson") -> list[tuple[int, Any]]:
    """收集参与字体识别的 (page_idx, block)：有 bbox、有 block_id、类型在白名单。"""
    found: list[tuple[int, Any]] = []
    for page in middle.pages:
        for block in page.blocks:
            block_type = str(getattr(block, "type", ""))
            if block_type not in _CANDIDATE_BLOCK_TYPES:
                continue
            if getattr(block, "bbox", None) is None or not getattr(block, "block_id", None):
                continue
            found.append((page.page_idx, block))
    return found


# ── 单字切形（块级 bbox crop → 投影切分 → 长边 1024 缓存）──────────────────


def _normalize_long_edge(image: Image.Image, long_edge: int = 1024) -> Image.Image:
    """白底 tight crop 后长边归一 1024（PACKAGE.md §2 存储口径）。"""
    from PIL import Image

    grey = image.convert("L")
    mask = grey.point(lambda value: 255 if value < 250 else 0)
    bbox = mask.getbbox()
    if bbox is None:
        bbox = (0, 0, grey.width, grey.height)
    cropped = image.crop(bbox)
    scale = long_edge / max(cropped.size)
    resized = cropped.resize(
        (max(1, round(cropped.width * scale)), max(1, round(cropped.height * scale))),
        Image.Resampling.BILINEAR,
    )
    paper = Image.new("RGB", resized.size, "white")
    paper.paste(resized, (0, 0))
    return paper


def _row_bands(ink: Any) -> list[tuple[int, int]]:
    """水平投影找行带：全空行分带（numpy bool 数组）。"""

    row_ink = ink.any(axis=1)
    bands: list[tuple[int, int]] = []
    start: int | None = None
    for index, active in enumerate(row_ink):
        if active and start is None:
            start = index
        elif not active and start is not None:
            bands.append((start, index))
            start = None
    if start is not None:
        bands.append((start, len(row_ink)))
    return bands


def _column_segments(ink: Any, min_gap: int) -> list[tuple[int, int]]:
    """列投影找连通墨段：空列宽 ≥ min_gap 才断段。"""

    col_ink = ink.any(axis=0)
    segments: list[tuple[int, int]] = []
    start: int | None = None
    gap = 0
    for index, active in enumerate(col_ink):
        if active:
            if start is None:
                start = index
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= min_gap:
                segments.append((start, index - gap + 1))
                start = None
    if start is not None:
        segments.append((start, len(col_ink)))
    return segments


def segment_block_crop(crop: Image.Image, chars: list[str]) -> list[tuple[int, str, Image.Image] | None]:
    """把块切形与字符序列对齐：返回 (行带序号, 字符, 单字切形) 序列，None 位=放弃。

    保守退化（AGENTS.md 启发式边界）：行带内墨段数 == 剩余字数 → 一一对应；
    墨段数不足且剩余字全为 CJK → 等宽切分兜底；判不准的行带整体跳过，
    不手写半吊子词法。返回值与 ``chars`` 等长对齐（跳过位为 None）。
    """
    import numpy as np

    from cc.infer import flatten, otsu

    grey = np.asarray(flatten(crop), dtype=np.uint8)
    raw_dark = grey <= otsu(grey) if grey.max() != grey.min() else np.zeros_like(grey, bool)
    border = np.concatenate([raw_dark[0], raw_dark[-1], raw_dark[1:-1, 0], raw_dark[1:-1, -1]])
    ink = ~raw_dark if border.mean() > 0.5 else raw_dark  # 反白拓片归一

    results: list[tuple[int, str, Image.Image] | None] = [None] * len(chars)
    consumed = 0  # 段/槽位一律按剩余顺序对齐，不反查原文索引（同字多件不串位）
    min_gap = max(2, int(crop.width * _MIN_BLANK_GAP_RATIO))
    for band_index, (top, bottom) in enumerate(_row_bands(ink)):
        remaining = chars[consumed:]
        if not remaining:
            break
        band = ink[top:bottom]
        segments = _column_segments(band, min_gap)
        if not segments:
            continue
        if len(segments) == len(remaining):
            for (left, right), char in zip(segments, remaining):
                cell = crop.crop((left, top, right, bottom))
                results[consumed] = (band_index, char, cell)
                consumed += 1
            continue
        if len(segments) < len(remaining) and all(_CJK_PATTERN.match(char) for char in remaining):
            # 粘连兜底：墨段少于字数但全 CJK → 按字数等宽切分（墨框内）。
            left0, _ = segments[0]
            right0 = segments[-1][1]
            count = len(remaining)
            width = (right0 - left0) / count
            for offset, char in enumerate(remaining):
                cell = crop.crop((int(left0 + offset * width), top, int(left0 + (offset + 1) * width), bottom))
                results[consumed] = (band_index, char, cell)
                consumed += 1
            continue
        # 判不准（墨段多于字数、或含非 CJK 且段数不齐）：跳过剩余，保守退化。
        logger.debug("chinesechars_font: 行带切分判不准（段 {} 字 {}），跳过", len(segments), len(remaining))
        break
    return results


def feature_char_metrics(image: Image.Image) -> tuple[float, int]:
    """结构区分度代理：(墨量占比, 连通域数)。笔画多/部件复杂 → 墨量高者优先。"""
    import numpy as np

    from cc.infer import flatten, otsu

    grey = np.asarray(flatten(image), dtype=np.uint8)
    ink = grey <= otsu(grey) if grey.max() != grey.min() else np.zeros_like(grey, bool)
    coverage = float(ink.mean())
    if coverage == 0.0:
        return (0.0, 0)
    from scipy import ndimage

    labels, count = ndimage.label(ink, structure=np.ones((3, 3), dtype=bool))
    return (coverage, int(count))


def select_feature_chars(pairs: list[tuple[str, Image.Image]]) -> list[tuple[str, Image.Image]]:
    """数据标准 §2 特征字选择：去重 → 区分度降序 → 同分取块内高频 → 截断。

    ``pairs`` 是 (字符, 切形) 序列（同字多件时取首件）。返回 ≤
    ``max_pending_per_block`` 的候选（调用方截断），选择序：
    结构区分度（墨量、连通域数代理）高者优先；同分取出现频次高者。
    """
    by_char: dict[str, list[Image.Image]] = {}
    for char, image in pairs:
        by_char.setdefault(char, []).append(image)
    frequency = {char: len(images) for char, images in by_char.items()}
    scored: list[tuple[tuple[float, int], int, str]] = []
    for char, images in by_char.items():
        metrics = feature_char_metrics(images[0])
        scored.append((metrics, frequency[char], char))
    # 区分度高者优先；同分频次高者；再同分按码位定序（确定性）。
    scored.sort(key=lambda item: (-item[0][0], -item[0][1], -item[1], item[2]))
    return [(char, by_char[char][0]) for _metrics, _freq, char in scored]


# ── 页面渲染与块切形 ────────────────────────────────────────────────────────



def _block_observed_family(middle: "MiddleJson", page_idx: int, block: Any) -> str | None:
    """文本层字族元数据映射：取覆盖块 bbox 的排版 run 的众数字族名。

    typography 扩展（docvortex_typography v1）的 run 携带归一 bbox 与
    ``font_family``；块内 run 家族按出现 run 数取众数，平票按字母序定
    （确定性）。无扩展或无覆盖 run 时返回 None（模型路径回退）。
    """
    from ...integrations.typography import extract_typography

    typography = extract_typography(middle)
    if not isinstance(typography, dict):
        return None
    bbox = tuple(getattr(block, "bbox"))
    assert bbox is not None
    x0, y0, x1, y1 = bbox
    counts: dict[str, int] = {}
    for page in typography.get("pages") or []:
        if not isinstance(page, dict) or page.get("page_idx") != page_idx:
            continue
        for run in page.get("runs") or []:
            if not isinstance(run, dict):
                continue
            family = run.get("font_family")
            run_bbox = run.get("bbox")
            if not isinstance(family, str) or not isinstance(run_bbox, (list, tuple)) or len(run_bbox) != 4:
                continue
            rx0, ry0, rx1, ry1 = (float(value) for value in run_bbox)
            # run 中心落在块内即计为覆盖（块行内混排不苛求完全包含）。
            cx, cy = (rx0 + rx1) / 2, (ry0 + ry1) / 2
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                counts[family] = counts.get(family, 0) + 1
    if not counts:
        return None
    return min(counts, key=lambda family: (-counts[family], family))


def _crop_cache_key(page_idx: int, block_id: str, char: str) -> str:
    """页码 + 块号 + 码点的切形缓存键。"""
    return f"{page_idx}:{block_id}:U+{ord(char):04X}"


def _crop_cache_name(key: str) -> str:
    """缓存文件名 = 键小写化（mineru-hook.md 例：crops/0:3:8b6c.png）。"""
    return key.replace("U+", "u").lower() + ".png"


# ── 解析期写入 ──────────────────────────────────────────────────────────────


def apply_chinesechars_font(
    middle: "MiddleJson",
    *,
    source_bytes: bytes,
    config: "ChinesecharsFontConfig",
    assets: ChineseCharsAssets | None = None,
) -> dict[str, Any] | None:
    """解析期字体/书体识别：写 ``extensions["chinesechars_font"]``。

    无候选块或资产不可解析时不落键（无数据不是错误）。识别范围 = 特征字
    （每块 ≤ ``max_pending_per_block`` 件，数据标准 §2）；认不出不猜不丢，
    留形入 pending。缓存切形件长边 1024 白底 PNG，目录随解析产物走。
    """
    resolved = assets if assets is not None else resolve_chinesechars_assets(config)
    if resolved is None:
        return None
    candidates = candidate_blocks(middle)
    if not candidates:
        return None

    from cc.infer import StyleClassifier

    cache_dir = pathlib.Path(config.cache_dir or os.environ.get("MINERU_CHINESECHARS_CACHE_DIR", "") or _default_cache_dir())
    crops_dir = cache_dir / "crops"
    crops_dir.mkdir(parents=True, exist_ok=True)

    script_classifier = StyleClassifier(resolved.script_model, device=config.device)
    category_classifier = StyleClassifier(resolved.category_model, device=config.device)
    family_classifier = None
    family_model_path = resolved.family_model
    if family_model_path is not None and not family_model_path.with_suffix(".json").is_file():
        family_model_path = _reconstruct_family_card(family_model_path, cache_dir)
    if family_model_path is not None:
        family_classifier = StyleClassifier(family_model_path, device=config.device)

    families = _taxonomy_families(resolved.taxonomy)
    per_page_blocks: dict[int, list[Any]] = {}
    for page_idx, block in candidates:
        per_page_blocks.setdefault(page_idx, []).append(block)

    crops: dict[str, dict[str, Any]] = {}
    pending: dict[str, dict[str, Any]] = {}
    today = date.today().isoformat()
    policy = resolved.policy

    for page_idx, blocks in sorted(per_page_blocks.items()):
        for image in _page_renders(source_bytes, [page_idx]):
            pixel_w, pixel_h = image.size
            block_crops: dict[str, list[tuple[str, Image.Image]]] = {}
            block_meta: dict[str, str | None] = {}
            for block in blocks:
                chars, paired = _block_char_pairs(block, image)
                if not chars:
                    continue
                block_id = str(block.block_id)
                observed = _block_observed_family(middle, page_idx, block)
                block_meta[block_id] = observed
                features = select_feature_chars(paired)[: policy.max_pending_per_block]
                for char, cell in features:
                    key = _crop_cache_key(page_idx, block_id, char)
                    cache_path = crops_dir / _crop_cache_name(key)
                    _normalize_long_edge(cell).save(cache_path)
                    block_crops.setdefault(block_id, []).append((char, cell))
            if not block_crops:
                continue
            _record_page_results(
                middle, page_idx, blocks, block_meta, block_crops, crops_dir,
                script_classifier, category_classifier, family_classifier,
                families, policy, resolved, crops, pending, today,
            )
    if not crops and not pending:
        return None
    extension: dict[str, Any] = {
        "taxonomy_semver": TAXONOMY_SEMVER,
        "pending_policy": policy.snapshot(),
        "model": dict(resolved.model_names),
    }
    if crops:
        extension["crops"] = crops
    if pending:
        extension["pending"] = pending
    middle.extensions = {**(middle.extensions or {}), CHINESECHARS_FONT_EXTENSION: extension}
    logger.info(
        "chinesechars_font: 识别落账 crops={} pending={} pages={}", len(crops), len(pending), len(per_page_blocks)
    )
    return extension


def _default_cache_dir() -> pathlib.Path:
    """未配置缓存目录时的系统临时目录默认位置。"""
    import tempfile

    return pathlib.Path(tempfile.gettempdir()) / "mineru-chinesechars-crops"


def _page_renders(pdf_bytes: bytes, page_indices: list[int]) -> Iterator[Image.Image]:
    """单页渲染：走共享渲染会话口径，只产出一页后释放。"""
    from ..analysis.pdf.images import load_images_from_pdf_bytes_range

    for page_idx in page_indices:
        images = load_images_from_pdf_bytes_range(pdf_bytes, start_page_id=page_idx, end_page_id=page_idx + 1)
        if not images:
            continue
        pil = images[0].get("img_pil")
        if pil is None:
            continue
        yield pil


def _block_char_pairs(block: Any, image: Image.Image) -> tuple[list[str], list[tuple[str, Image.Image]]]:
    """块 bbox 切形 + 单字切分 → (全部字符顺序, (字符, 切形) 对齐件)。

    bbox 是归一化坐标；等比 padding 在推理侧做，这里只出 tight crop 原料。
    """
    bbox = getattr(block, "bbox", None)
    if bbox is None:
        return ([], [])
    x0, y0, x1, y1 = (float(value) for value in bbox)
    pixel_w, pixel_h = image.size
    left, top = int(x0 * pixel_w), int(y0 * pixel_h)
    right, bottom = int(min(x1 * pixel_w, pixel_w - 1)) + 1, int(min(y1 * pixel_h, pixel_h - 1)) + 1
    if right <= left or bottom <= top:
        return ([], [])
    crop = image.crop((left, top, right, bottom))
    chars = [char for text in iter_block_texts(block) for char in text if _CJK_PATTERN.match(char)]
    if not chars:
        return ([], [])
    segmented = segment_block_crop(crop, chars)
    pairs: list[tuple[str, Image.Image]] = []
    seen: set[str] = set()
    for item in segmented:
        if item is None:
            continue
        _band, char, cell = item
        if char in seen:
            continue  # 同字同块只留一次（数据标准 §2 去重）
        seen.add(char)
        pairs.append((char, cell))
    return (chars, pairs)


def _taxonomy_families(taxonomy: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """taxonomy 字族 id → 条目（销账判定「已入谱系」的成员集合与大类归属）。"""
    families: dict[str, dict[str, Any]] = {}
    for entry in (taxonomy.get("typeface_axis") or {}).get("families") or []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            families[entry["id"]] = entry
    return families


def _record_page_results(
    middle: "MiddleJson",
    page_idx: int,
    blocks: list[Any],
    block_meta: dict[str, str | None],
    block_crops: dict[str, list[tuple[str, Image.Image]]],
    crops_dir: pathlib.Path,
    script_classifier: Any,
    category_classifier: Any,
    family_classifier: Any,
    families: dict[str, str],
    policy: PendingPolicy,
    resolved: ChineseCharsAssets,
    crops: dict[str, dict[str, Any]],
    pending: dict[str, dict[str, Any]],
    today: str,
) -> None:
    """对一块的特征字切形批量推理并按数据标准 §1 落 crops 或 pending。"""
    from PIL import Image

    items: list[tuple[str, Image.Image]] = []
    key_of: list[tuple[str, str]] = []  # (block_id, crop key)
    for block in blocks:
        block_id = str(block.block_id)
        for char, _cell in block_crops.get(block_id, []):
            key = _crop_cache_key(page_idx, block_id, char)
            path = crops_dir / _crop_cache_name(key)
            items.append((key, Image.open(path)))
            key_of.append((block_id, key))
    if not items:
        return
    script_results = script_classifier.predict_images(items)
    category_results = category_classifier.predict_images(items)
    family_results = family_classifier.predict_images(items) if family_classifier is not None else [None] * len(items)

    block_by_id = {str(block.block_id): block for block in blocks}
    for (block_id, key), script_row, category_row, family_row in zip(key_of, script_results, category_results, family_results):
        block = block_by_id[block_id]
        observed = block_meta.get(block_id)
        bbox = tuple(float(value) for value in block.bbox) if block.bbox is not None else None
        cache_rel = f"crops/{_crop_cache_name(key)}"
        script_probs = script_row.get("probs") or {}
        top2 = sorted(script_probs.values(), reverse=True)[:2]
        margin = (top2[0] - top2[1]) if len(top2) == 2 else 1.0
        category_conf = float(category_row.get("confidence", 0.0))
        family_conf = float(family_row["confidence"]) if isinstance(family_row, dict) else 0.0
        max_conf = max(float(script_row.get("confidence", 0.0)), category_conf, family_conf)

        # 数据标准 §1 四类触发，按判定序；命中即留形（不猜）。
        reason: str | None = None
        if observed is not None and observed not in families:
            reason = "family-uncatalogued"
        elif max_conf < policy.low_threshold:
            reason = "low-confidence"
        elif family_conf < policy.family_threshold and category_conf >= policy.category_threshold:
            reason = "family-unresolved"
        elif margin < _STYLE_AMBIGUOUS_MARGIN:
            reason = "style-ambiguous"
        if reason is not None:
            entry: dict[str, Any] = {
                "han": key.split(":")[2],
                "page_idx": page_idx,
                "block_id": block_id,
                "bbox": list(bbox) if bbox else [0.0, 0.0, 0.0, 0.0],
                "cache": cache_rel,
                "reason": reason,
                "candidates": _pending_candidates(script_row, category_row),
                "model": dict(resolved.model_names),
                "taxonomy_semver": TAXONOMY_SEMVER,
                "attempt": 1,
                "first_seen": today,
            }
            if observed is not None and reason == "family-uncatalogued":
                entry["observed_family"] = observed
            pending[key] = entry
            continue

        # 认出：元数据直映优先（数据标准主战场是缺项回退），否则双轴模型落账。
        record: dict[str, Any] = {
            "han": key.split(":")[2],
            "script": {"coarse": script_row["pred"], "confidence": float(script_row["confidence"])},
            "source": "model",
            "cache": cache_rel,
            "page_idx": page_idx,
        }
        if observed is not None and observed in families:
            record["typeface"] = {"category": category_row["pred"], "family": observed, "confidence": 1.0}
            record["source"] = "font-metadata"
        elif isinstance(family_row, dict):
            record["typeface"] = {"category": category_row["pred"], "family": family_row["pred"], "confidence": family_conf}
        else:
            record["typeface"] = {"category": category_row["pred"]}
        crops[key] = record


def _pending_candidates(script_row: dict[str, Any], category_row: dict[str, Any]) -> list[dict[str, Any]]:
    """top-2 候选（书体轴/字体轴各一）带分数：为事后核模型攒难例（§3）。"""
    candidates: list[dict[str, Any]] = []
    script_probs = script_row.get("probs") or {}
    if script_probs:
        best = max(script_probs, key=lambda name: script_probs[name])
        candidates.append({"script": best, "score": float(script_probs[best])})
    category_probs = category_row.get("probs") or {}
    if category_probs:
        best = max(category_probs, key=lambda name: category_probs[name])
        candidates.append({"typeface_category": best, "score": float(category_probs[best])})
    return candidates or [{"script": script_row.get("pred", "unassessed"), "score": 0.0}]


# ── 销账（数据标准 §4/§5）──────────────────────────────────────────────────


def reconcile_pending_fonts(
    middle: "MiddleJson",
    *,
    config: "ChinesecharsFontConfig",
    assets: ChineseCharsAssets | None = None,
    today: str | None = None,
) -> dict[str, int]:
    """追加识别销账：只重跑字族轴，幂等可重入，销账不抹痕迹。

    触发（任一）：字族入谱系（taxonomy bump）或用户本地加载字族。逐 pending
    条目：``observed_family`` 已入谱系 且 条目 taxonomy_semver 与当前包不同 →
    用缓存切形重跑字族轴；命中（≥ family_threshold）→ 写 crops（source=
    pending-resolved）+ resolved 留痕，移出 pending；未命中 → attempt+1 留在
    pending；attempt 达上限 → parked。``illegible`` 重跑无益直接 parked。
    返回各段落账计数（幂等核对用）。
    """
    from PIL import Image

    extension = middle.extensions.get(CHINESECHARS_FONT_EXTENSION) if isinstance(middle.extensions, dict) else None
    if not isinstance(extension, dict):
        return {"resolved": 0, "parked": 0, "kept": 0}
    pending = dict(extension.get("pending") or {})
    if not pending:
        return {"resolved": 0, "parked": 0, "kept": 0}

    resolved_assets = assets if assets is not None else resolve_chinesechars_assets(config)
    if resolved_assets is None:
        raise AssetsError("销账需要包与权重可解析（配置或环境变量目录）")

    cache_dir = pathlib.Path(config.cache_dir or os.environ.get("MINERU_CHINESECHARS_CACHE_DIR", "") or _default_cache_dir())
    crops_dir = cache_dir / "crops"
    families = _taxonomy_families(resolved_assets.taxonomy)
    current_semver = str(resolved_assets.manifest.get("taxonomy_semver") or TAXONOMY_SEMVER)
    parked = dict(extension.get("parked") or {})
    entry_semver = {key: str(entry.get("taxonomy_semver", "")) for key, entry in pending.items()}
    # 谱系已 bump 的字族集合：条目 semver 与包当前 semver 不同即视为触发。
    rerun_keys: list[str] = []
    for key, entry in pending.items():
        observed = entry.get("observed_family")
        if str(entry.get("reason")) in PARKED_IMMEDIATE_REASONS:
            continue
        if isinstance(observed, str) and observed in families and entry_semver[key] != current_semver:
            rerun_keys.append(key)
    for key in [k for k, e in pending.items() if str(e.get("reason")) in PARKED_IMMEDIATE_REASONS]:
        parked[key] = pending.pop(key)
    if not rerun_keys:
        extension["pending"] = pending
        if parked:
            extension["parked"] = parked
        middle.extensions = {**middle.extensions, CHINESECHARS_FONT_EXTENSION: extension}
        return {"resolved": 0, "parked": len(parked), "kept": len(pending)}

    family_classifier = _family_classifier(resolved_assets, cache_dir, config.device)
    crops = dict(extension.get("crops") or {})
    resolved_section = dict(extension.get("resolved") or {})
    resolved_count = 0
    for key in rerun_keys:
        entry = pending[key]
        attempt = int(entry["attempt"]) + 1
        observed = str(entry["observed_family"])
        cache_path = crops_dir / _crop_cache_name(key)
        if cache_path.is_file() and family_classifier is not None:
            row = family_classifier.predict_images([(key, Image.open(cache_path))])[0]
            family_id = _canonical_family_id(str(row["pred"]), families)
            if family_id is not None and float(row["confidence"]) >= resolved_assets.policy.family_threshold:
                crops[key] = {
                    "han": entry["han"],
                    "typeface": {
                        "category": _category_of_family(families, family_id),
                        "family": family_id,
                        "confidence": float(row["confidence"]),
                    },
                    "source": "pending-resolved",
                    "cache": entry["cache"],
                }
                resolved_section[key] = {
                    "han": entry["han"],
                    "typeface": crops[key]["typeface"],
                    "source": "pending-resolved",
                    "resolved_by": {
                        "taxonomy_semver_before": entry_semver[key],
                        "after": current_semver,
                        "family_added": observed,
                        "attempt": attempt,
                    },
                    "resolved_at": today or date.today().isoformat(),
                }
                del pending[key]
                resolved_count += 1
                continue
        entry["attempt"] = attempt
        if attempt >= resolved_assets.policy.max_attempt or str(entry.get("reason")) in PARKED_IMMEDIATE_REASONS:
            parked[key] = entry
            del pending[key]
        # 未命中且未达上限：attempt+1 留在 pending。

    extension["pending"] = pending
    extension["taxonomy_semver"] = current_semver
    if crops:
        extension["crops"] = crops
    if resolved_section:
        extension["resolved"] = resolved_section
    if parked:
        extension["parked"] = parked
    middle.extensions = {**middle.extensions, CHINESECHARS_FONT_EXTENSION: extension}
    return {"resolved": resolved_count, "parked": len(parked), "kept": len(pending)}


def _canonical_family_id(prediction: str, families: dict[str, str]) -> str | None:
    """模型预测的字族 id 归一到谱系成员（模型类名与谱系 id 同源）。"""
    return prediction if prediction in families else None


def _category_of_family(families: dict[str, dict[str, Any]], family_id: str) -> str:
    """字族 → 大类（taxonomy families 条目 category 字段；缺失时保守留空占位）。"""
    entry = families.get(family_id) or {}
    category = entry.get("category")
    return category if isinstance(category, str) and category else "unspecified"


def _family_classifier(assets: ChineseCharsAssets, cache_dir: pathlib.Path, device: str) -> Any:
    """按可用权重书体轴外的家族轴分类器；附件缺失时返回 None。"""
    from cc.infer import StyleClassifier

    family_model = assets.family_model
    if family_model is None or not family_model.is_file():
        return None
    if not family_model.with_suffix(".json").is_file():
        family_model = _reconstruct_family_card(family_model, cache_dir)
    return StyleClassifier(family_model, device=device)


__all__ = [
    "AssetsError",
    "ChineseCharsAssets",
    "PendingPolicy",
    "apply_chinesechars_font",
    "reconcile_pending_fonts",
    "resolve_chinesechars_assets",
    "candidate_blocks",
    "feature_char_metrics",
    "select_feature_chars",
    "segment_block_crop",
]
