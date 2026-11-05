# Copyright (c) Opendatalab. All rights reserved.
"""模型运行设备与独立的小模型后端选择。"""

from __future__ import annotations

from collections.abc import MutableMapping
import importlib.util
import os
from typing import Final, Literal


# 通过 getattr(torch, name) 探测可用性的附加加速后端，按优先级排列；xpu 为 Intel GPU 原生后端。
PROBE_TORCH_DEVICE_APIS: tuple[str, ...] = ("xpu", "gcu", "musa", "mlu", "sdaa")

# 服务默认只用第一张卡，多卡机器上其余显卡留给其他进程。
DEFAULT_CUDA_VISIBLE_DEVICE: Final = "0"


def get_device() -> str:
    """返回显式配置或当前环境中可用的首选模型设备。"""
    configured_device = os.getenv("MINERU_DEVICE_MODE")
    if configured_device is not None:
        return configured_device

    try:
        import torch
    except ImportError:
        return "cpu"

    try:
        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    try:
        if torch.backends.mps.is_available():
            return "mps"
    except Exception:
        pass
    try:
        import torch_npu

        if torch_npu.npu.is_available():
            return "npu"
    except Exception:
        pass
    for device_name in PROBE_TORCH_DEVICE_APIS:
        try:
            device_api = getattr(torch, device_name)
            if device_api.is_available():
                return device_name
        except Exception:
            pass
    return "cpu"


TORCH_REQUIRED_MODULES: tuple[str, ...] = ("torch", "torchvision", "transformers", "accelerate", "safetensors")


def module_available(name: str) -> bool:
    """只检查模块是否安装，避免自动选择时初始化无关的重依赖。"""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def resolve_small_model_backend(backend: str | None = None) -> Literal["onnx", "torch"]:
    """独立解析小模型后端；显式选择可用于离线下载，依赖由运行入口预检。"""
    from ...config import config

    selected = config.model.small_backend if backend is None else backend
    if selected == "onnx":
        return "onnx"
    if selected == "torch":
        return "torch"
    if selected != "auto":
        raise ValueError(f"Unsupported small backend '{selected}'. Expected one of: auto, onnx, torch.")
    if all(module_available(name) for name in TORCH_REQUIRED_MODULES) and get_device().split(":")[0] != "cpu":
        return "torch"
    return "onnx"


def prefer_first_cuda_device(*, env: MutableMapping[str, str] | None = None) -> str:
    """服务入口共用：未显式指定可见设备时把推理钉到第一张卡。

    已设置 `CUDA_VISIBLE_DEVICES`（包括空串）时原样返回，不覆盖调用方的选择。引擎只在
    import 时读这个值，所以调用点必须早于 vLLM/LMDeploy 的 import。
    """
    target = os.environ if env is None else env
    configured = target.get("CUDA_VISIBLE_DEVICES")
    if configured is not None:
        return configured
    target["CUDA_VISIBLE_DEVICES"] = DEFAULT_CUDA_VISIBLE_DEVICE
    return DEFAULT_CUDA_VISIBLE_DEVICE


__all__ = [
    "DEFAULT_CUDA_VISIBLE_DEVICE",
    "PROBE_TORCH_DEVICE_APIS",
    "TORCH_REQUIRED_MODULES",
    "get_device",
    "module_available",
    "prefer_first_cuda_device",
    "resolve_small_model_backend",
]
