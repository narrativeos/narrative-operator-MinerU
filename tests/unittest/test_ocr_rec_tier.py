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
    for repo in (PP_OCR_V6_MEDIUM_REC_TORCH, PP_OCR_V6_MEDIUM_REC_ONNX):
        assert set(repo.repos) == {"huggingface", "modelscope"}
        assert repo.repos["huggingface"] == repo.repos["modelscope"]
        assert repo.download_mode == "required_paths"
        assert repo.name in MODEL_REPOS_BY_NAME


def test_medium_rec_paths_point_at_official_exports() -> None:
    # 官方导出文件名固定，MinerU 不改名；torch 用 safetensors，onnx 用 onnx。
    assert PP_OCR_V6_MEDIUM_REC_TORCH.paths["rec"] == "model.safetensors"
    assert PP_OCR_V6_MEDIUM_REC_ONNX.paths["rec"] == "inference.onnx"
    # 小模型仓库仍保持既有声明，medium 是增量而非替换。
    assert MINERU_4_MODELS_TORCH.paths["pytorch_paddle"] == "OCR/paddleocr"
    assert MINERU_4_MODELS_ONNX.paths["ocr_rec"] == "OCR/paddleocr/ch_PP-OCRv6_small_rec_infer.onnx"


def test_medium_arch_config_matches_official_export() -> None:
    config = yaml.safe_load(ARCH_CONFIG_PATH.read_text(encoding="utf-8"))
    # 官方导出物化为 model.safetensors；arch 表按权重文件 stem 索引。
    medium = config["model"]
    assert medium["model_type"] == "rec"
    assert medium["Backbone"]["model_size"] == "medium"
    neck = medium["Head"]["head_list"][0]["CTCHead"]["Neck"]
    # 官方 config.json：hidden 192、mlp_ratio 4.0（与 small 的 120/2.0 不同）。
    assert neck["dims"] == 192
    assert neck["mlp_ratio"] == 4.0
    # MultiHead 构造要求 head_list 至少两项，与 small 的占位约定一致。
    assert len(medium["Head"]["head_list"]) >= 2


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
