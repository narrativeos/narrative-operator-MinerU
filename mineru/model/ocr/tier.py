# Copyright (c) Opendatalab. All rights reserved.
"""PP-OCR 识别档位选择：CUDA 或显存充裕的 ONNX 离散 GPU 用 medium，其余保持 small。

medium 识别模型 34.5M 参数（权重约 76 MB），显存门槛 1–2 GB 封顶；官方延迟对比显示
Apple Silicon 上 medium 明显变慢（M4 ONNX 5.55s vs small 1.29s/图），因此 Mac 的 MPS
统一保持 small。档位判定只做一次设备家族映射，不探测显存。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..runtime.device_types import TorchDeviceSelection

if TYPE_CHECKING:
    from ..runtime.device_types import RuntimeDevice

__all__ = ["uses_medium_ocr_rec"]

# 只有 CUDA 的 torch 设备启用 medium；MPS/CPU/XPU 维持 small。
_CUDA_DEVICE_FAMILY = "cuda"


def uses_medium_ocr_rec(device: RuntimeDevice) -> bool:
    """Torch 侧仅 CUDA 启用 medium；ONNX 侧仅离散 GPU 路由（DML/WebGPU）启用。

    权重取自 ``registry.PP_OCR_V6_MEDIUM_REC_TORCH`` /
    ``registry.PP_OCR_V6_MEDIUM_REC_ONNX``，由调用方在判定为 True 时惰性下载。
    """
    selection = device.selection
    if isinstance(selection, TorchDeviceSelection):
        return selection.device.split(":", 1)[0] == _CUDA_DEVICE_FAMILY
    return selection.device == "gpu"
