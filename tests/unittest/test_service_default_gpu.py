# Copyright (c) Opendatalab. All rights reserved.
"""服务入口默认只用第一张卡；显式选择优先。"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

import pytest
import typer

from mineru.kit.commands import vlm_server as vlm_server_command
from mineru.kit.router import cli as router_cli
from mineru.model.runtime.device import DEFAULT_CUDA_VISIBLE_DEVICE

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def clean_cuda_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CUDA_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES_ALL", "MINERU_ROUTER_LOCAL_GPUS"):
        monkeypatch.delenv(name, raising=False)


def _run_vlm_server(monkeypatch: pytest.MonkeyPatch, *, stop: object) -> None:
    monkeypatch.setattr(vlm_server_command, "_resolve_auto_engine", stop)
    monkeypatch.setattr(vlm_server_command, "_module_available", lambda _name: True)
    monkeypatch.setattr(sys, "argv", ["mineru-kit", "vlm-server"])
    with pytest.raises(SystemExit):
        vlm_server_command.main()


def test_vlm_server_confines_to_first_gpu(clean_cuda_env: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch) -> None:
    """本机引擎在选引擎前就把可见设备钉到第一张卡，推理栈不会看到全部显卡。"""
    seen: list[str | None] = []

    def stop() -> str:
        seen.append(os.environ.get("CUDA_VISIBLE_DEVICES"))
        raise typer.Exit(0)

    _run_vlm_server(monkeypatch, stop=stop)
    assert seen == [DEFAULT_CUDA_VISIBLE_DEVICE]


def test_vlm_server_keeps_explicit_cuda_visible_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    """已经设置 CUDA_VISIBLE_DEVICES 时不覆盖（launcher 的 --gpu 走的就是这条）。"""

    def stop() -> str:
        raise typer.Exit(0)

    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1")
    _run_vlm_server(monkeypatch, stop=stop)
    assert os.environ["CUDA_VISIBLE_DEVICES"] == "1"


def _run_router(monkeypatch: pytest.MonkeyPatch, *, local_gpus: str, seen: dict[str, str | None]) -> None:
    monkeypatch.setattr(router_cli, "create_app", lambda _settings: object())
    # 4.5 的 router 入口不再直接持有 uvicorn，经 run_server 缝转发；在这里记录可见设备。
    monkeypatch.setattr(
        router_cli,
        "run_server",
        lambda _target, **_kwargs: seen.__setitem__("CUDA_VISIBLE_DEVICES", os.environ.get("CUDA_VISIBLE_DEVICES")),
    )
    router_cli.router_cmd(
        host="127.0.0.1",
        port=45999,
        reload=False,
        upstream_url=[],
        local_gpus=local_gpus,
        worker_host="127.0.0.1",
        worker_tier="standard",
        worker_concurrency=1,
        # 直接调用绕过 typer，默认值是 OptionInfo 对象；需要把数值参数钉死。
        task_timeout=3600,
        retention_seconds=None,
        preload_models=False,
        admin_api_key=None,
    )


def test_router_auto_does_not_fan_out_to_every_gpu(
    clean_cuda_env: pytest.MonkeyPatch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--local-gpus auto` 会逐卡起 worker，所以先限制可见设备，默认不在第二张卡上开 worker。"""
    seen: dict[str, str | None] = {}
    _run_router(monkeypatch, local_gpus="auto", seen=seen)
    assert seen["CUDA_VISIBLE_DEVICES"] == DEFAULT_CUDA_VISIBLE_DEVICE


def test_router_honours_explicit_cuda_visible_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式给出可见设备时按用户意图执行。"""
    seen: dict[str, str | None] = {}
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1")
    monkeypatch.delenv("MINERU_ROUTER_LOCAL_GPUS", raising=False)
    _run_router(monkeypatch, local_gpus="auto", seen=seen)
    assert seen["CUDA_VISIBLE_DEVICES"] == "1"


def test_inline_vlm_engine_limits_visible_devices_before_import() -> None:
    """内联引擎的选卡必须早于 vLLM 的 import。"""
    source = (REPO_ROOT / "mineru/model/vlm/runtime.py").read_text(encoding="utf-8")
    block = source.split('elif backend != "http-client":', 1)[1].split("import vllm", 1)[0]
    assert "prefer_first_cuda_device()" in block


def _module_constant(source: str, name: str) -> object:
    for node in ast.parse(source).body:
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        elif isinstance(node, ast.Assign):
            targets = node.targets
        else:
            continue
        if any(getattr(target, "id", None) == name for target in targets) and isinstance(node.value, ast.Constant):
            return node.value.value
    raise AssertionError(f"{name} not found")


def test_launcher_default_gpu_matches_runtime_default() -> None:
    """launcher 的默认 --gpu 与运行时常量保持一致。"""
    launch_source = (REPO_ROOT / "mineru/kit/launch.py").read_text(encoding="utf-8")
    assert _module_constant(launch_source, "DEFAULT_GPU") == DEFAULT_CUDA_VISIBLE_DEVICE == "0"
