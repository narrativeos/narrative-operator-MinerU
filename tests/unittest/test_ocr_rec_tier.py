# Copyright (c) Opendatalab. All rights reserved.
"""PP-OCR 识别档位选择：CUDA/离散 GPU 用 medium，其余保持 small。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pytest import MonkeyPatch

from mineru.model.registry import (
    MINERU_4_MODELS_ONNX,
    MINERU_4_MODELS_TORCH,
    MODEL_REPOS_BY_NAME,
    PP_FORMULA_NET_PLUS_L_TORCH,
    PP_OCR_V6_MEDIUM_DET_ONNX,
    PP_OCR_V6_MEDIUM_DET_TORCH,
    PP_OCR_V6_MEDIUM_REC_ONNX,
    PP_OCR_V6_MEDIUM_REC_TORCH,
)
from mineru.model.runtime.device_types import OnnxSelection, RuntimeDevice, TorchDeviceSelection

ARCH_CONFIG_PATH = (
    Path(__file__).resolve().parents[2]
    / "mineru"
    / "model"
    / "_internal"
    / "pytorchocr"
    / "utils"
    / "resources"
    / "arch_config.yaml"
)


@pytest.mark.parametrize(
    ("device", "medium"),
    [
        (TorchDeviceSelection("cuda"), True),
        (TorchDeviceSelection("cuda:0"), True),
        (TorchDeviceSelection("mps"), False),  # Apple Silicon 上 medium 明显慢，维持 small
        (TorchDeviceSelection("cpu"), False),
        (OnnxSelection(device="gpu", reason="discrete_gpu"), True),
        (OnnxSelection(device="cpu", reason="selection_failed"), False),
    ],
)
def test_uses_medium_ocr_rec_maps_device_families(device: Any, medium: bool) -> None:
    from mineru.model.ocr.tier import uses_medium_ocr_rec

    assert uses_medium_ocr_rec(RuntimeDevice(device)) is medium


def test_medium_rec_repos_declared_for_both_sources() -> None:
    for repo in (
        PP_OCR_V6_MEDIUM_REC_TORCH,
        PP_OCR_V6_MEDIUM_REC_ONNX,
        PP_OCR_V6_MEDIUM_DET_TORCH,
        PP_OCR_V6_MEDIUM_DET_ONNX,
    ):
        assert set(repo.repos) == {"huggingface", "modelscope"}
        assert repo.repos["huggingface"] == repo.repos["modelscope"]
        assert repo.download_mode == "required_paths"
        assert repo.name in MODEL_REPOS_BY_NAME


def test_medium_rec_paths_point_at_official_exports() -> None:
    # 官方导出文件名固定，MinerU 不改名；torch 用 safetensors，onnx 用 onnx。
    assert PP_OCR_V6_MEDIUM_REC_TORCH.paths["rec"] == "model.safetensors"
    assert PP_OCR_V6_MEDIUM_REC_ONNX.paths["rec"] == "inference.onnx"
    # 4.5 主仓仍声明 Small 基线（ocr_rec 键），medium 在独立仓里是增量而非替换。
    assert MINERU_4_MODELS_TORCH.paths["ocr_rec"] == "OCR/paddleocr/ch_PP-OCRv6_small_rec_infer.safetensors"
    assert MINERU_4_MODELS_ONNX.paths["ocr_rec"] == "OCR/paddleocr/ch_PP-OCRv6_small_rec_infer.onnx"


def test_medium_arch_config_matches_official_export() -> None:
    config = yaml.safe_load(ARCH_CONFIG_PATH.read_text(encoding="utf-8"))
    # 官方导出的 stem 固定叫 model.safetensors；通用 stem 用本地目录名限定。
    medium = config["PP-OCRv6_medium_rec_safetensors/model"]
    assert medium["model_type"] == "rec"
    assert medium["Backbone"]["model_size"] == "medium"
    neck = medium["Head"]["head_list"][0]["CTCHead"]["Neck"]
    # 官方 config.json：hidden 192、mlp_ratio 4.0（与 small 的 120/2.0 不同）。
    assert neck["dims"] == 192
    assert neck["mlp_ratio"] == 4.0
    # MultiHead 构造要求 head_list 至少两项，与 small 的占位约定一致。
    assert len(medium["Head"]["head_list"]) >= 2


def test_medium_det_arch_config_matches_official_export() -> None:
    config = yaml.safe_load(ARCH_CONFIG_PATH.read_text(encoding="utf-8"))
    medium = config["PP-OCRv6_medium_det_safetensors/model"]
    assert medium["model_type"] == "det"
    assert medium["Backbone"]["model_size"] == "medium"
    # 官方 config.json：neck_out_channels 256、LKPAN large 模式 + intracl。
    assert medium["Neck"]["name"] == "LKPAN"
    assert medium["Neck"]["out_channels"] == 256
    assert medium["Neck"]["mode"] == "large"
    assert medium["Neck"]["intracl"] is True


def test_resolve_ocr_tier_explicit_beats_device() -> None:
    from mineru.model.ocr.tier import resolve_ocr_tier

    cuda = RuntimeDevice(TorchDeviceSelection("cuda"))
    cpu = RuntimeDevice(TorchDeviceSelection("cpu"))

    assert resolve_ocr_tier("auto", cuda) == ("medium", "auto:cuda")
    assert resolve_ocr_tier("auto", cpu) == ("small", "auto:cpu")
    # 显式配置在 CPU 上也能拉到 medium。
    assert resolve_ocr_tier("medium", cpu) == ("medium", "explicit:medium")
    # 显式 small 在 CUDA 上不拉 medium。
    assert resolve_ocr_tier("small", cuda) == ("small", "explicit:small")


def test_describe_formula_variant_follows_45_chain_rule() -> None:
    """4.5.x 起 monitor 标签与 hybrid._resolved_formula_variant 同源。"""
    from mineru.model.ocr.tier import describe_formula_variant

    cuda = RuntimeDevice(TorchDeviceSelection("cuda"))
    # 设备家族推断退役：auto 不再在 CUDA 上拉 plus-L，默认链是 Plus-M Lite。
    assert describe_formula_variant("auto", cuda) == "auto→plus-M-Lite"
    assert describe_formula_variant("auto", None) == "auto→plus-M-Lite"
    # L 是 fork 增量：显式切换 plus-L 精度链；M 仍指 Lite 链。
    assert describe_formula_variant("L", cuda) == "explicit:L→plus-L"
    assert describe_formula_variant("M", cuda) == "explicit:M→plus-M-Lite"


def test_small_arch_config_untouched() -> None:
    config = yaml.safe_load(ARCH_CONFIG_PATH.read_text(encoding="utf-8"))
    small = config["ch_PP-OCRv6_small_rec_infer"]
    neck = small["Head"]["head_list"][0]["CTCHead"]["Neck"]
    assert neck["dims"] == 120
    assert neck["mlp_ratio"] == 2.0


def test_pytorch_paddle_defaults_to_small_tier(monkeypatch: MonkeyPatch) -> None:
    """mac 默认设备决策下，构造路径选择 small 识别，不碰 medium 仓库。"""
    from mineru.model.ocr import pytorch_paddle

    seen: dict[str, str] = {}

    original_init = pytorch_paddle.TextSystem.__init__

    def _fake_init(self: Any, args: Any, **kwargs: Any) -> None:
        seen["rec"] = str(getattr(args, "rec_model_path", ""))
        seen["tier"] = self.ocr_rec_tier

    monkeypatch.setattr(pytorch_paddle.TextSystem, "__init__", _fake_init)
    try:
        engine = pytorch_paddle.PytorchPaddleOCR(lang="ch")
    finally:
        monkeypatch.setattr(pytorch_paddle.TextSystem, "__init__", original_init)
    assert engine is not None
    assert seen["tier"] == "small"
    assert seen["rec"].endswith("ch_PP-OCRv6_small_rec_infer.safetensors")


def test_formula_plus_l_repo_and_arch() -> None:
    # 官方 safetensors 导出：目录内固定命名 model.safetensors / inference.yml。
    assert PP_FORMULA_NET_PLUS_L_TORCH.paths["mfr_weights"] == "model.safetensors"
    assert PP_FORMULA_NET_PLUS_L_TORCH.paths["mfr_config"] == "inference.yml"
    assert PP_FORMULA_NET_PLUS_L_TORCH.name in MODEL_REPOS_BY_NAME

    arch_path = (
        Path(__file__).resolve().parents[2]
        / "mineru"
        / "model"
        / "_internal"
        / "pytorchocr"
        / "utils"
        / "resources"
        / "pp_formulanet_arch_config.yaml"
    )
    arch = yaml.safe_load(arch_path.read_text(encoding="utf-8"))["PP-FormulaNet_plus-L"]["Architecture"]
    # 官方 PaddleOCR 配置：Vary ViT 骨干 + 8 层解码器；导出把 1024→512 投影折进权重，
    # head 以 encoder_hidden_size=512 消费骨干输出，不再建 enc_to_dec_proj。
    assert arch["Backbone"]["name"] == "Vary_VIT_B_Formula"
    assert arch["Backbone"]["image_size"] == 768
    assert arch["Head"]["decoder_layers"] == 8
    assert arch["Head"]["encoder_hidden_size"] == 512
    assert arch["Head"]["decoder_hidden_size"] == 512


def test_formula_plus_l_key_mapping() -> None:
    from mineru.model.mfr.pp_formulanet.predict_formula import FormulaRecognizer

    rename = FormulaRecognizer._rename_formulanet_l_key
    # ViT 骨干与 head 命名空间已逐键比对为 1:1，只有命名前缀差异。
    assert rename("model.encoder.layers.0.attn.qkv.weight") == "backbone.layers.0.attn.qkv.weight"
    assert rename("model.decoder.layers.0.self_attn.q_proj.weight") == (
        "head.decoder.model.decoder.layers.0.self_attn.q_proj.weight"
    )
    assert rename("lm_head.weight") == "head.decoder.lm_head.weight"
    # 不在映射域的键原样透传。
    assert rename("whatever") == "whatever"


def test_config_declares_explicit_tier_fields() -> None:
    from mineru.config import ModelConfig

    fields = ModelConfig.model_fields
    assert fields["ocr_tier"].default == "auto"
    assert fields["formula_variant"].default == "auto"
