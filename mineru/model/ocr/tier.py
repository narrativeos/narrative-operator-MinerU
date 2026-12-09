# Copyright (c) Opendatalab. All rights reserved.
"""PP-OCR 与公式模型档位解析：显式配置优先，auto 按设备家族推断默认值。

两条规则并存：

- **显式配置**：``ModelConfig.ocr_tier`` / ``ModelConfig.formula_variant``
  （环境变量 ``MINERU_MODEL_OCR_TIER`` / ``MINERU_MODEL_FORMULA_VARIANT``）
  非 auto 时直接采纳，不再看设备。
- **auto 推断**：OCR 识别/检测档位——medium 权重 34.5M 参数、显存门槛 1–2 GB 封顶，
  只有 CUDA 家族启用 medium；官方延迟对比显示 Apple Silicon 上 medium 明显变慢
  （M4 ONNX 5.55s vs small 1.29s/图），因此 Mac 的 MPS 与 CPU 保持 small。
  公式识别——plus-L 约 182M 参数，只在 CUDA 家族启用，其余保持 plus-M。

auto 判定只做一次设备家族映射，不探测显存：档位间的显存差都在 2 GB 量级，
探测复杂度不值。``describe_*`` 返回人读决策说明，供 monitor 页面显式展示。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..runtime.device_types import TorchDeviceSelection

if TYPE_CHECKING:
    from ..runtime.device_types import RuntimeDevice

__all__ = [
    "uses_medium_ocr_rec",
    "resolve_ocr_tier",
    "describe_ocr_tier",
    "describe_formula_variant",
]

# 只有 CUDA 的 torch 设备启用 medium；MPS/CPU/XPU 维持 small。
_CUDA_DEVICE_FAMILY = "cuda"


def _is_cuda_family(device: RuntimeDevice) -> bool:
    """设备是否属于 CUDA 家族（torch 侧 cuda[:N]，onnx 侧离散 GPU 路由）。"""
    selection = device.selection
    if isinstance(selection, TorchDeviceSelection):
        return selection.device.split(":", 1)[0] == _CUDA_DEVICE_FAMILY
    # ONNX 侧 DML/WebGPU 路由落在 "gpu"；CPU/MPS 等其余路由不启用 medium。
    return selection.device == "gpu"


def uses_medium_ocr_rec(device: RuntimeDevice) -> bool:
    """Torch 侧仅 CUDA 启用 medium；ONNX 侧仅离散 GPU 路由启用。

    权重取自 ``registry.PP_OCR_V6_MEDIUM_REC_TORCH`` /
    ``registry.PP_OCR_V6_MEDIUM_REC_ONNX``，由调用方在判定为 True 时惰性下载。
    这是 auto 规则的裸判定；带显式配置覆盖的入口是 ``resolve_ocr_tier``。
    """
    return _is_cuda_family(device)


def resolve_ocr_tier(configured: str, device: RuntimeDevice) -> tuple[str, str]:
    """解析 OCR 档位，返回 ``(档位, 决策说明)``。

    ``configured`` 来自 ``ModelConfig.ocr_tier``（auto/small/medium）；
    auto 按设备家族推断。决策说明供 monitor 展示，格式 ``auto:cuda`` /
    ``explicit:medium``。
    """
    if configured != "auto":
        return configured, f"explicit:{configured}"
    tier = "medium" if _is_cuda_family(device) else "small"
    reason = "cuda" if tier == "medium" else str(device.selection.device)
    return tier, f"auto:{reason}"


def describe_ocr_tier(configured: str, device: RuntimeDevice | None) -> str:
    """monitor 用：OCR 档位的显式决策说明；无设备上下文时只报配置。"""
    if device is None:
        return f"explicit:{configured}" if configured != "auto" else "auto"
    return resolve_ocr_tier(configured, device)[1]


def describe_formula_variant(configured: str, device: RuntimeDevice | None) -> str:
    """monitor 用：公式模型档位的显式决策说明。

    auto 规则与 OCR 同源：CUDA 家族用 plus-L（约 182M 参数），其余 plus-M
    （约 154M）。plus-L 走独立 HF 仓库 ``PP-FormulaNet_plus-L_safetensors``。
    """
    if configured != "auto":
        return f"explicit:{configured}"
    if device is None:
        return "auto"
    variant = "L" if _is_cuda_family(device) else "M"
    reason = "cuda" if variant == "L" else str(device.selection.device)
    return f"auto:{reason}→plus-{variant}"
