# Copyright (c) Opendatalab. All rights reserved.
import os
from pathlib import Path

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
    def __init__(self, config, **kwargs):
        self.config = config
        # build_neck 会从 config 里 pop 掉 "name"；官方导出改名需要这个标记，必须在建网前取。
        self._official_neck = (config.get("Neck") or {}).get("name")
        self.build_net(**kwargs)
        self.ocr_inference_dtype = torch.float32
        self.net.eval()


    def build_net(self, **kwargs):
        self.net = BaseModel(self.config, **kwargs)

    def _resolve_inference_dtype(self, device, precision_override=None):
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

    def _apply_inference_precision(self, device, precision_override=None):
        """将 OCR 网络移动到目标设备，并按实例级覆盖或默认规则设置精度。"""
        self.net.to(device)
        self.ocr_inference_dtype = self._resolve_inference_dtype(
            device,
            precision_override=precision_override,
        )
        if self.ocr_inference_dtype == torch.float16:
            self.net.to(dtype=torch.float16)

    def _to_inference_dtype(self, tensor):
        """将浮点输入 tensor 转为 OCR 推理精度，整型/布尔辅助输入保持原 dtype。"""
        if torch.is_tensor(tensor) and torch.is_floating_point(tensor):
            inference_dtype = getattr(self, "ocr_inference_dtype", torch.float32)
            return tensor.to(dtype=inference_dtype)
        return tensor

    @staticmethod
    def _is_safetensors_path(weights_path):
        """判断权重文件是否为 safetensors 格式。"""
        return Path(weights_path).suffix == ".safetensors"

    @staticmethod
    def _load_weight_file(weights_path):
        """根据文件后缀选择 safetensors 或 torch 原生加载方式。"""
        if BaseOCRV20._is_safetensors_path(weights_path):
            from safetensors.torch import load_file

            return load_file(str(weights_path), device="cpu")
        try:
            return torch.load(weights_path, map_location="cpu", weights_only=True)
        except TypeError:
            return torch.load(weights_path, map_location="cpu")

    @staticmethod
    def _normalize_ppocrv6_state_dict(weights, weights_path):
        """归一化 HF OCR safetensors 的外层 `model.` 前缀。"""
        if not BaseOCRV20._is_safetensors_path(weights_path):
            return weights
        if not any(key.startswith("model.") for key in weights.keys()):
            return weights
        return {
            key.removeprefix("model."): value
            for key, value in weights.items()
        }

    def read_pytorch_weights(self, weights_path):
        """读取 PyTorch OCR 权重，并兼容 PP-OCRv6 safetensors。"""
        if not os.path.exists(weights_path):
            raise FileNotFoundError('{} is not existed.'.format(weights_path))
        weights = self._load_weight_file(weights_path)
        return self._normalize_ppocrv6_state_dict(weights, weights_path)

    def get_out_channels(self, weights):
        """从权重结构推断识别输出通道数。"""
        if "head.head.weight" in weights:
            # PP-OCRv6 safetensors 的识别分类层固定命名为 head.head。
            return weights["head.head.weight"].shape[0]
        if list(weights.keys())[-1].endswith('.weight') and len(list(weights.values())[-1].shape) == 2:
            out_channels = list(weights.values())[-1].numpy().shape[1]
        else:
            out_channels = list(weights.values())[-1].numpy().shape[0]
        return out_channels

    def load_state_dict(self, weights):
        self.net.load_state_dict(weights)
        # print('weights is loaded.')

    def load_pytorch_weights(self, weights_path):
        """加载 PyTorch OCR 权重，按后缀兼容 safetensors；LKPAN 导出额外归一键名。"""
        weights = self.read_pytorch_weights(weights_path)
        if self._official_neck == "LKPAN":
            weights = {_rename_lkpan_official_key(key): value for key, value in weights.items()}
        self.net.load_state_dict(weights)
        # print('model is loaded: {}'.format(weights_path))

    def inference(self, inputs):
        with torch.inference_mode():
            infer = self.net(inputs)
        return infer
