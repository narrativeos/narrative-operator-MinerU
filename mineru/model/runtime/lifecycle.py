# Copyright (c) Opendatalab. All rights reserved.
"""模型运行时的按需生命周期：暖机探测与空闲卸载。

服务端可在任务运行中调用 :func:`models_warm` 区分"模型加载中"与"解析中"；
空闲超时后调用 :func:`unload_idle_models` 归还显存，下一个请求经既有的惰性
构造路径自动重新加载。重依赖均在函数体内按需导入。
"""

from __future__ import annotations

from typing import Any

from .device import get_device
from .hybrid import AtomModelSingleton, HybridLocalModelContextSingleton
from .memory import clean_memory


def _vlm_cached_models() -> dict[Any, Any]:
    """返回 VLM 单例的当前缓存映射。"""
    from ..vlm.runtime import ModelSingleton

    return ModelSingleton()._models


def models_warm() -> bool:
    """进程内是否已有可复用的模型运行时，且没有任何实例仍在初始化。"""
    vlm_models = _vlm_cached_models()
    for predictor in vlm_models.values():
        if not getattr(predictor, "is_ready", True):
            return False
    if vlm_models:
        return True
    return bool(HybridLocalModelContextSingleton._models or AtomModelSingleton._models)


def unload_idle_models() -> dict[str, int]:
    """卸载缓存模型并回收框架缓存，返回各类卸载数量。

    只能在确认没有推理在飞时调用（如服务空闲收割器检查队列为空后）；
    下一次使用会经既有的惰性构造路径按需重新加载。
    """
    from ..vlm.runtime import ModelSingleton

    vlm_count = ModelSingleton().unload_all()
    local_count = AtomModelSingleton().unload_all()
    local_count += HybridLocalModelContextSingleton().unload_all()
    clean_memory(get_device())
    return {"vlm": vlm_count, "local": local_count}


__all__ = ["models_warm", "unload_idle_models"]
