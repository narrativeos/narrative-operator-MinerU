# Copyright (c) Opendatalab. All rights reserved.
"""随 wheel 分发的 CUDA toolkit 定位与 JIT 兼容开关。

flashinfer / torch 的扩展在运行时用 nvcc 做 JIT 编译。它们找 nvcc 的顺序是
``CUDA_HOME`` → ``CUDA_PATH`` → ``which nvcc``，最后一条会命中**系统** CUDA：机器上
装着 CUDA 12.0 的 ``/usr/bin/nvcc`` 时，flashinfer 0.6.x 自带的 CCCL 头会因版本太低
编译掉 ``cub::BlockAdjacentDifference::FlagHeads``，VLM 服务直接起不来。

torch 的 wheel 已经把与自身同代的 CUDA toolkit 装进了 ``site-packages``，这里做两件事：

1. 用户没显式指定 ``CUDA_HOME`` 时，把 JIT 指向那份 toolkit；
2. 默认关掉 flashinfer 的 sampling 内核（vllm 默认开启）：CCCL 要求编译器与 CUDART 头的
   major.minor 完全相等，torch(cu13) + flashinfer(自带 CUDA 12 代 CCCL) + 系统 nvcc 12.0
   这类组合永远不相等，JIT 必败且 vllm 不做回退；sampler 不在解析热路径上，
   而它是这条链上唯一需要 JIT 的部分。设了环境变量就尊重用户的选择。
"""

from __future__ import annotations

import os
from importlib.util import find_spec
from pathlib import Path
from typing import Any

# 已知的 toolkit 布局，按优先级静态列出：nvidia-cu{N} 元包与旧版 torch/nvidia 布局。
TOOLKIT_LAYOUTS: tuple[str, ...] = ("nvidia/cu{major}", "torch/nvidia/cu{major}")

CUDA_HOME_ENV = "CUDA_HOME"
CUDA_PATH_ENV = "CUDA_PATH"

# vllm 默认为 True，即无条件尝试 flashinfer 的 sampling 内核；关掉才能避开必败的 JIT。
FLASHINFER_SAMPLER_ENV = "VLLM_USE_FLASHINFER_SAMPLER"
FLASHINFER_SAMPLER_DEFAULT = "0"


def torch_cuda_major(torch_module: Any = None) -> int | None:  # noqa: ANN401 - 可选注入的 torch
    """torch 编译时用的 CUDA 主版本号；没有 CUDA 或没有 torch 时返回 None。"""
    if torch_module is None:
        try:
            import torch as torch_module  # type: ignore[no-redef]
        except ImportError:
            return None
    version = getattr(getattr(torch_module, "version", None), "cuda", None)
    if not version:
        return None
    try:
        return int(str(version).split(".")[0])
    except ValueError:
        return None


def site_packages(torch_module: Any = None) -> Path | None:  # noqa: ANN401 - 可选注入的 torch
    """torch 所在的 site-packages 目录（不触发 torch 导入时的重依赖）。"""
    if torch_module is not None:
        return Path(str(torch_module.__file__)).parent.parent
    spec = find_spec("torch")
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).parent.parent


def wheel_cuda_home(torch_module: Any = None) -> str | None:  # noqa: ANN401 - 可选注入的 torch
    """与 torch 同代、随 wheel 安装的 CUDA toolkit 根目录；找不到则 None。"""
    major = torch_cuda_major(torch_module)
    root = site_packages(torch_module)
    if major is None or root is None:
        return None
    for layout in TOOLKIT_LAYOUTS:
        home = root / layout.format(major=major)
        if (home / "bin" / _nvcc_name()).is_file():
            return str(home)
    return None


def _nvcc_name() -> str:
    return "nvcc.exe" if os.name == "nt" else "nvcc"


def ensure_jit_cuda_home(environ: dict[str, str] | None = None, torch_module: Any = None) -> str | None:  # noqa: ANN401
    """把 JIT 指向 wheel 自带的 toolkit，返回实际使用（或已存在）的 CUDA_HOME。

    用户显式设置过 ``CUDA_HOME`` / ``CUDA_PATH`` 时**不覆盖**；找不到 toolkit 时保持现状，
    由调用方决定是否再提示。必须在导入 vllm / flashinfer 之前调用。
    """
    environ = environ if environ is not None else os.environ
    if environ.get(CUDA_HOME_ENV) or environ.get(CUDA_PATH_ENV):
        return environ.get(CUDA_HOME_ENV) or environ.get(CUDA_PATH_ENV)
    home = wheel_cuda_home(torch_module)
    if home:
        environ[CUDA_HOME_ENV] = home
    return home


def prefer_stable_vllm_sampler(environ: dict[str, str] | None = None) -> str:
    """默认关掉 flashinfer 的 sampling JIT；已设置的环境变量原样保留并返回。"""
    environ = environ if environ is not None else os.environ
    environ.setdefault(FLASHINFER_SAMPLER_ENV, FLASHINFER_SAMPLER_DEFAULT)
    return environ[FLASHINFER_SAMPLER_ENV]


__all__ = [
    "CUDA_HOME_ENV",
    "CUDA_PATH_ENV",
    "FLASHINFER_SAMPLER_DEFAULT",
    "FLASHINFER_SAMPLER_ENV",
    "TOOLKIT_LAYOUTS",
    "ensure_jit_cuda_home",
    "prefer_stable_vllm_sampler",
    "site_packages",
    "torch_cuda_major",
    "wheel_cuda_home",
]
