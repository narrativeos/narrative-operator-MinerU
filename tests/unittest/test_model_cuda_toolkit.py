"""CUDA toolkit 定位：flashinfer 的 JIT 必须用与 torch 同代的 nvcc。

测试不依赖真实 CUDA：注入伪 torch 与 tmp 目录布局即可跨平台运行；只有「真实环境」
一条会按 torch 是否有 CUDA 自动跳过。
"""

from __future__ import annotations

import ast
import os
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from mineru.model.runtime import cuda_toolkit
from mineru.model.runtime.cuda_toolkit import ensure_jit_cuda_home, torch_cuda_major, wheel_cuda_home

NVCC = "nvcc.exe" if os.name == "nt" else "nvcc"


def fake_torch(site_root: Path, cuda_version: str | None) -> types.ModuleType:
    """伪造一个装在 site-packages 里、编译时用了 cuda_version 的 torch。"""
    module = types.ModuleType("torch")
    module.__file__ = str(site_root / "torch" / "__init__.py")
    module.version = types.SimpleNamespace(cuda=cuda_version)
    return module


def make_toolkit(site_root: Path, layout: str, major: int) -> Path:
    home = site_root / layout.format(major=major)
    (home / "bin").mkdir(parents=True, exist_ok=True)
    (home / "bin" / NVCC).write_text("", encoding="utf-8")
    return home


def test_finds_nvidia_layout(tmp_path: Path) -> None:
    expected = make_toolkit(tmp_path, "nvidia/cu{major}", 13)
    assert wheel_cuda_home(fake_torch(tmp_path, "13.0")) == str(expected)


def test_falls_back_to_legacy_torch_layout(tmp_path: Path) -> None:
    expected = make_toolkit(tmp_path, cuda_toolkit.TOOLKIT_LAYOUTS[1], 12)
    assert wheel_cuda_home(fake_torch(tmp_path, "12.9")) == str(expected)


def test_returns_none_without_nvcc(tmp_path: Path) -> None:
    (tmp_path / "nvidia" / "cu13" / "bin").mkdir(parents=True)
    assert wheel_cuda_home(fake_torch(tmp_path, "13.0")) is None


def test_returns_none_without_cuda_enabled_torch(tmp_path: Path) -> None:
    assert wheel_cuda_home(fake_torch(tmp_path, None)) is None
    assert wheel_cuda_home(fake_torch(tmp_path, "")) is None


def test_major_version_parsing() -> None:
    assert torch_cuda_major(types.ModuleType("t")) is None
    assert torch_cuda_major(types.SimpleNamespace(version=types.SimpleNamespace(cuda="12.4"))) == 12
    assert torch_cuda_major(types.SimpleNamespace(version=types.SimpleNamespace(cuda="13"))) == 13
    assert torch_cuda_major(types.SimpleNamespace(version=types.SimpleNamespace(cuda="x.y"))) is None


def test_ensure_sets_cuda_home_without_touching_others(tmp_path: Path) -> None:
    expected = make_toolkit(tmp_path, "nvidia/cu{major}", 13)
    environ = {"PATH": os.environ.get("PATH", "")}
    assert ensure_jit_cuda_home(environ, fake_torch(tmp_path, "13.0")) == str(expected)
    assert environ["CUDA_HOME"] == str(expected)


def test_ensure_respects_explicit_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cuda_toolkit, "wheel_cuda_home", lambda _torch=None: "/should/not/be/used")
    for name in ("CUDA_HOME", "CUDA_PATH"):
        environ = {name: "/opt/cuda"}
        assert ensure_jit_cuda_home(environ) == "/opt/cuda"
        assert environ == {name: "/opt/cuda"}


def test_ensure_is_silent_when_nothing_is_found(tmp_path: Path) -> None:
    environ: dict[str, str] = {}
    assert ensure_jit_cuda_home(environ, fake_torch(tmp_path, "13.0")) is None
    assert "CUDA_HOME" not in environ


def test_real_environment_matches_the_helper() -> None:
    torch: Any
    try:
        import torch
    except ImportError:
        pytest.skip("torch 未安装")
    if not getattr(torch.version, "cuda", None):
        pytest.skip("该 torch 构建不含 CUDA")
    home = wheel_cuda_home()
    environ: dict[str, str] = {}
    assert ensure_jit_cuda_home(environ) == home
    if home:
        assert (Path(home) / "bin" / NVCC).is_file()


def test_vllm_entry_points_apply_both_jit_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    from mineru.kit.commands import vlm_server as vlm_server_cmd

    # 不导入真 vllm：它的日志会接管 stdout，污染同一进程里后续测试。
    fake_module = types.ModuleType("mineru.kit.vlm_server.vllm_server")
    fake_module.main = lambda: (_ for _ in ()).throw(RuntimeError("stopped after setup"))
    calls: list[str] = []
    monkeypatch.setitem(sys.modules, "mineru.kit.vlm_server.vllm_server", fake_module)
    # 只顶 sys.modules 不够：同一个包里别的测试已经把真模块绑到了父包属性上，
    # `from ..vlm_server import vllm_server` 会拿属性而不是 sys.modules（同 test_vllm_transformers_compatibility 的做法）。
    from mineru.kit import vlm_server as vlm_server_package

    monkeypatch.delattr(vlm_server_package, "vllm_server", raising=False)
    monkeypatch.setattr(vlm_server_cmd, "_module_available", lambda name: name == "vllm")
    monkeypatch.setattr(vlm_server_cmd, "ensure_jit_cuda_home", lambda: calls.append("cuda_home") or "/opt/cuda")
    monkeypatch.setattr(vlm_server_cmd, "prefer_stable_vllm_sampler", lambda: calls.append("sampler"))

    with pytest.raises(RuntimeError, match="stopped after setup"):
        vlm_server_cmd.vlm_server_cmd(ctx=types.SimpleNamespace(args=[]), engine="vllm")
    # 两个开关都必须在引擎启动前生效。
    assert calls == ["cuda_home", "sampler"]


def test_sampler_switch_defaults_off_and_keeps_override() -> None:
    environ: dict[str, str] = {}
    assert cuda_toolkit.prefer_stable_vllm_sampler(environ) == cuda_toolkit.FLASHINFER_SAMPLER_DEFAULT == "0"
    assert environ == {cuda_toolkit.FLASHINFER_SAMPLER_ENV: "0"}
    # 用户显式开了就尊重。
    assert cuda_toolkit.prefer_stable_vllm_sampler({cuda_toolkit.FLASHINFER_SAMPLER_ENV: "1"}) == "1"


def test_inline_runtime_guards_both_vllm_backends() -> None:
    """内联入口的 JIT 守卫必须同时覆盖两个 vllm 后端。

    公开入口会把 vllm-engine 归一成 vllm-async-engine，只挂在 "vllm-engine" 上的
    守卫等于没有：EngineCore 会在 determine_available_memory 里现场 JIT，缺 ninja 就起不来。
    """
    source = Path(__file__).resolve().parents[2] / "mineru" / "model" / "vlm" / "runtime.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    guarded: list[set[str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        calls = [c for c in node.body if isinstance(c, ast.Expr) and isinstance(c.value, ast.Call)]
        if any(getattr(c.value.func, "id", "") == "prefer_stable_vllm_sampler" for c in calls):
            guarded.append({c.value for c in ast.walk(node.test) if isinstance(c, ast.Constant) and isinstance(c.value, str)})
    assert any({"vllm-engine", "vllm-async-engine"} <= names for names in guarded), guarded
