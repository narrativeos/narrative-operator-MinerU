# Copyright (c) Opendatalab. All rights reserved.
"""模型设备、资源与本地推理上下文的私有运行时。"""

from .contracts import AtomicModelName
from .cuda_toolkit import ensure_jit_cuda_home, prefer_stable_vllm_sampler, wheel_cuda_home
from .device import (
    DEFAULT_CUDA_VISIBLE_DEVICE,
    get_device,
    prefer_first_cuda_device,
    resolve_small_model_backend,
)
from .memory import clean_memory, get_vram
from .device_types import RuntimeDevice
from .device_state import cached_runtime_device, resolve_runtime_device

__all__ = [
    "AtomicModelName",
    "DEFAULT_CUDA_VISIBLE_DEVICE",
    "RuntimeDevice",
    "cached_runtime_device",
    "resolve_runtime_device",
    "clean_memory",
    "ensure_jit_cuda_home",
    "get_device",
    "prefer_first_cuda_device",
    "prefer_stable_vllm_sampler",
    "resolve_small_model_backend",
    "get_vram",
    "wheel_cuda_home",
]
