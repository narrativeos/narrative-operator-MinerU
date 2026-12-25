"""验证设备探测顺序与 XPU 的缓存释放、显存探测分支。"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mineru.model.runtime import memory
from mineru.model.runtime.device import get_device, prefer_first_cuda_device
from mineru.model.runtime.memory import clean_memory, get_vram


def _accelerator_api(available: bool) -> SimpleNamespace:
    """构造只包含设备可用性查询的加速器 API 替身。"""
    return SimpleNamespace(is_available=lambda: available)


def _fake_torch(xpu_available: bool = True, generic_available: bool = True) -> SimpleNamespace:
    """构造只暴露探测与缓存释放所需 API 的 torch 替身。"""
    return SimpleNamespace(
        cuda=_accelerator_api(False),
        backends=SimpleNamespace(mps=_accelerator_api(False)),
        xpu=_accelerator_api(xpu_available),
        gcu=_accelerator_api(generic_available),
        musa=_accelerator_api(generic_available),
        mlu=_accelerator_api(generic_available),
        sdaa=_accelerator_api(generic_available),
    )


def _install_fake_torch(monkeypatch: pytest.MonkeyPatch, fake_torch: SimpleNamespace) -> None:
    """隔离设备环境变量与可选 NPU 扩展，安装测试用 torch 替身。"""
    monkeypatch.delenv("MINERU_DEVICE_MODE", raising=False)
    monkeypatch.delenv("MINERU_VIRTUAL_VRAM_SIZE", raising=False)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    # sys.modules 中置 None 使 import torch_npu 直接抛 ImportError，避免宿主环境干扰探测顺序。
    monkeypatch.setitem(sys.modules, "torch_npu", None)


def test_get_device_probes_xpu_before_generic_accelerators(monkeypatch: pytest.MonkeyPatch) -> None:
    """xpu 可用时优先于国产加速后端命中。"""
    _install_fake_torch(monkeypatch, _fake_torch())
    assert get_device() == "xpu"


def test_get_device_falls_back_to_cpu_without_accelerators(monkeypatch: pytest.MonkeyPatch) -> None:
    """xpu 与国产后端都不可用时回退 CPU。"""
    _install_fake_torch(monkeypatch, _fake_torch(xpu_available=False, generic_available=False))
    assert get_device() == "cpu"


def test_configured_device_overrides_autodetect(monkeypatch: pytest.MonkeyPatch) -> None:
    """MINERU_DEVICE_MODE 显式配置优先于任何探测结果。"""
    _install_fake_torch(monkeypatch, _fake_torch())
    monkeypatch.setenv("MINERU_DEVICE_MODE", "cpu")
    assert get_device() == "cpu"


def test_clean_memory_releases_xpu_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """xpu 设备调用 torch.xpu.empty_cache 释放框架缓存。"""
    empty_cache = Mock()
    fake_torch = _fake_torch()
    fake_torch.xpu = SimpleNamespace(is_available=lambda: True, empty_cache=empty_cache)
    _install_fake_torch(monkeypatch, fake_torch)
    clean_memory("xpu")
    empty_cache.assert_called_once_with()


def test_get_vram_reads_xpu_total_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """xpu 显存按 get_device_properties().total_memory 换算为整数 GB。"""
    fake_torch = _fake_torch()
    fake_torch.xpu = SimpleNamespace(
        is_available=lambda: True,
        get_device_properties=lambda device: SimpleNamespace(total_memory=12 * 1024**3 + 200 * 1024**2),
    )
    _install_fake_torch(monkeypatch, fake_torch)
    assert get_vram("xpu") == 12


def test_clean_memory_collects_references_before_empty_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """显存块先经 Python 回收才会进入框架缓存分配器，gc 必须排在 empty_cache 之前。"""
    events: list[str] = []
    fake_torch = _fake_torch()
    fake_torch.cuda = SimpleNamespace(is_available=lambda: True, empty_cache=lambda: events.append("empty_cache"))
    _install_fake_torch(monkeypatch, fake_torch)
    monkeypatch.setattr(memory, "gc", SimpleNamespace(collect=lambda: events.append("gc")))
    clean_memory("cuda")
    assert events == ["gc", "empty_cache"]


def test_clean_memory_collects_when_no_accelerator_is_loadable(monkeypatch: pytest.MonkeyPatch) -> None:
    """torch 缺失或设备不可用时仍回收引用，不能静默跳过。"""
    events: list[str] = []
    _install_fake_torch(monkeypatch, _fake_torch(xpu_available=False, generic_available=False))
    monkeypatch.setattr(memory, "gc", SimpleNamespace(collect=lambda: events.append("gc")))
    clean_memory("xpu")
    clean_memory("cpu")
    assert events == ["gc", "gc"]


def test_prefer_first_cuda_device_defaults_to_first_gpu() -> None:
    """未指定可见设备时，服务默认只暴露第一张卡。"""
    env: dict[str, str] = {}
    assert prefer_first_cuda_device(env=env) == "0"
    assert env == {"CUDA_VISIBLE_DEVICES": "0"}


def test_prefer_first_cuda_device_keeps_explicit_choice() -> None:
    """显式设置（含空串表示不用 GPU）一律保持原样。"""
    for value in ("1", "0,1", ""):
        env = {"CUDA_VISIBLE_DEVICES": value}
        assert prefer_first_cuda_device(env=env) == value
        assert env == {"CUDA_VISIBLE_DEVICES": value}


def test_mps_aliases_share_document_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认设备与显式设备的文档交错时，在最后一份文档退出时同步清理一次。"""
    from mineru.model.runtime import execution

    monkeypatch.setattr(execution, "_devices", {})
    cleanup = Mock()
    execution.acquire_document("mps")
    execution.acquire_document("mps:0")
    execution.release_document("mps", cleanup)
    cleanup.assert_not_called()
    execution.release_document("mps:0", cleanup)
    cleanup.assert_called_once_with("mps:0")
