# Copyright (c) Opendatalab. All rights reserved.
import os
from pathlib import Path
from typing import Any

import torch

from .modeling.architectures.base_model import BaseModel


# OCR rec/cls 推理精度开关：auto 表示 CPU 使用 fp32，非 CPU 自动使用 fp16；det 固定使用 fp32。
OCR_INFERENCE_PRECISION = "auto"

# 官方 PP-OCRv6 medium 检测导出（LKPAN neck）的语义名 → 仓内属性名。
# 嵌套段先按前缀替换，其余逐段替换，不存在子串碰撞；
# LKPAN 只服务 medium 检测，改表不影响 seal 的 RSEFPN。
_LKPAN_OFFICIAL_KEY_PREFIXES: tuple[tuple[str, str], ...] = (
    ("conv_final.convolution.", "conv1x1_return_channel."),
    ("conv_final.norm.", "bn."),
)
_LKPAN_OFFICIAL_KEY_SEGMENTS: dict[str, str] = {
    "conv_reduce_channel": "conv1x1_reduce_channel",
    "vertical_long_to_small_conv_longratio": "v_layer_7x1",
    "vertical_long_to_small_conv_midratio": "v_layer_5x1",
    "vertical_long_to_small_conv_shortratio": "v_layer_3x1",
    "horizontal_small_to_long_conv_longratio": "q_layer_1x7",
    "horizontal_small_to_long_conv_midratio": "q_layer_1x5",
    "horizontal_small_to_long_conv_shortratio": "q_layer_1x3",
    "symmetric_conv_long_longratio": "c_layer_7x7",
    "symmetric_conv_long_midratio": "c_layer_5x5",
    "symmetric_conv_long_shortratio": "c_layer_3x3",
}


def _rename_lkpan_official_key(key: str) -> str:
    """把官方 medium 检测导出的权重键名归一到仓内 LKPAN/IntraCLBlock 属性名。"""
    for official, fork in _LKPAN_OFFICIAL_KEY_PREFIXES:
        key = key.replace(official, fork)
    return ".".join(_LKPAN_OFFICIAL_KEY_SEGMENTS.get(seg, seg) for seg in key.split("."))


class BaseOCRV20:
    def __init__(self, config: dict[str, Any], **kwargs: object) -> None:
        self.config = config
        # build_neck 会从 config 里 pop 掉 "name"；官方导出改名需要这个标记，必须在建网前取。
        self._official_neck = (config.get("Neck") or {}).get("name")
        self.build_net(**kwargs)
        self.ocr_inference_dtype = torch.float32
        self.net.eval()

    def build_net(self, **kwargs: object) -> None:
        self.net = BaseModel(self.config, **kwargs)

    def _resolve_inference_dtype(self, device: str | torch.device, precision_override: str | None = None) -> torch.dtype:
        """根据实例级覆盖、全局常量和设备类型解析 OCR 网络推理精度。"""
        precision = (
            OCR_INFERENCE_PRECISION
            if precision_override is None
            else precision_override
        ).lower()
        device_name = str(device).lower()
        is_cpu = device_name.startswith("cpu")

        if precision not in {"auto", "fp32", "fp16"}:
            raise ValueError(
                "OCR_INFERENCE_PRECISION must be one of: auto, fp32, fp16"
            )
        if precision == "fp32" or is_cpu:
            return torch.float32
        return torch.float16

    def _apply_inference_precision(self, device: str | torch.device, precision_override: str | None = None) -> None:
        """将 OCR 网络移动到目标设备，并按实例级覆盖或默认规则设置精度。"""
        self.net.to(device)
        self.ocr_inference_dtype = self._resolve_inference_dtype(
            device,
            precision_override=precision_override,
        )
        if self.ocr_inference_dtype == torch.float16:
            self.net.to(dtype=torch.float16)

    def _to_inference_dtype(self, tensor: torch.Tensor) -> torch.Tensor:
        """将浮点输入 tensor 转为 OCR 推理精度，整型/布尔辅助输入保持原 dtype。"""
        if torch.is_tensor(tensor) and torch.is_floating_point(tensor):
            inference_dtype = getattr(self, "ocr_inference_dtype", torch.float32)
            return tensor.to(dtype=inference_dtype)
        return tensor

    @staticmethod
    def _load_weight_file(weights_path: str | Path) -> dict[str, torch.Tensor]:
        """仅接受 safetensors 格式的 OCR 权重，统一加载到 CPU。"""
        if Path(weights_path).suffix.lower() != ".safetensors":
            raise ValueError(f"OCR weights must use the .safetensors extension: {weights_path}")

        from safetensors.torch import load_file

        return load_file(str(weights_path), device="cpu")

    @staticmethod
    def _normalize_ppocrv6_state_dict(weights: dict[str, torch.Tensor]) -> dict[str, torch.Tensor]:
        """去掉 PP-OCRv6 的外层 `model.` 前缀，无前缀的印章权重直接复用。"""
        if not any(key.startswith("model.") for key in weights):
            return weights
        return {key.removeprefix("model."): value for key, value in weights.items()}

    def read_pytorch_weights(self, weights_path: str | Path) -> dict[str, torch.Tensor]:
        """读取 OCR safetensors 权重并归一化参数名。"""
        if not os.path.exists(weights_path):
            raise FileNotFoundError(f"OCR weights not found: {weights_path}")
        weights = self._load_weight_file(weights_path)
        return self._normalize_ppocrv6_state_dict(weights)

    def get_out_channels(self, weights: dict[str, torch.Tensor]) -> int:
        """从权重结构推断识别输出通道数。"""
        if "head.head.weight" in weights:
            # PP-OCRv6 safetensors 的识别分类层固定命名为 head.head。
            return weights["head.head.weight"].shape[0]
        if list(weights.keys())[-1].endswith('.weight') and len(list(weights.values())[-1].shape) == 2:
            out_channels = list(weights.values())[-1].numpy().shape[1]
        else:
            out_channels = list(weights.values())[-1].numpy().shape[0]
        return out_channels

    def load_state_dict(self, weights: dict[str, torch.Tensor]) -> None:
        self.net.load_state_dict(weights)
        # print('weights is loaded.')

    def load_pytorch_weights(self, weights_path: str | Path) -> None:
        """将归一化后的 safetensors 权重载入 OCR 网络；LKPAN 导出额外归一键名。"""
        weights = self.read_pytorch_weights(weights_path)
        if self._official_neck == "LKPAN":
            weights = {_rename_lkpan_official_key(key): value for key, value in weights.items()}
        self.net.load_state_dict(weights)
        # print('model is loaded: {}'.format(weights_path))

    def inference(self, inputs: torch.Tensor) -> torch.Tensor | dict[str, torch.Tensor]:
        with torch.inference_mode():
            infer = self.net(inputs)
        return infer
