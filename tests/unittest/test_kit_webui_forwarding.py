"""WebUI 命令门面的转发契约：静态钉住，不启动 gradio。

来历（D-28）：`launch_webui` 曾把 `api_server_tier`／`api_server_language`／
`latex_delimiters_type` 照原样转给 `launch_gradio`，而后者只接受 `tier`——真实启动必然
TypeError。当时的测试看不见它，因为它 mock 了 `launch_gradio`。所以这条测试**不导入
gradio、不 mock**，直接用 AST 比对命令门面实际转发的关键字与 `launch_gradio` 的参数集：
签名与转发只要再漂移一次，这里就红。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import typer

from mineru.kit.commands.webui import _validate_server_tier

_ROOT = Path(__file__).resolve().parents[2]


def _tree(relative: str) -> ast.Module:
    return ast.parse((_ROOT / relative).read_text(encoding="utf-8"))


def _function(tree: ast.Module, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} 不在语法树里，检查文件是否被改名或删除")


def _accepted_params() -> set[str]:
    launch = _function(_tree("webui/mineru_webui/app.py"), "launch_gradio")
    return {arg.arg for arg in [*launch.args.args, *launch.args.kwonlyargs]}


def _forwarded_kwargs() -> set[str]:
    call_sites = [
        node
        for node in ast.walk(_function(_tree("mineru/kit/commands/webui.py"), "launch_webui"))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "launch_gradio"
    ]
    assert len(call_sites) == 1, "launch_webui 必须只有一个 launch_gradio 调用点，多个就要逐个核对"
    return {kw.arg for kw in call_sites[0].keywords if kw.arg}


def _webui_option_names() -> tuple[set[str], dict[str, str]]:
    command = _function(_tree("mineru/kit/commands/webui.py"), "webui_cmd")
    names: set[str] = set()
    defaults: dict[str, str] = {}
    for arg, default in zip(command.args.args[-len(command.args.defaults) :], command.args.defaults):
        if not isinstance(default, ast.Call):
            continue
        strings = [
            node.value
            for node in [*default.args, *(kw.value for kw in default.keywords)]
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        if not strings:
            continue
        names.update(value for value in strings if value.startswith("--"))
        literal = default.args[0] if default.args else None
        if isinstance(literal, ast.Constant):
            defaults[arg.arg] = str(literal.value)
    return names, defaults


def test_forwarded_kwargs_are_accepted_by_launch_gradio() -> None:
    """真实启动路径的关键字必须是 launch_gradio 参数集的子集。"""
    accepted = _accepted_params()
    forwarded = _forwarded_kwargs()
    assert forwarded <= accepted, f"launch_webui 转发了 launch_gradio 不接受的关键字：{sorted(forwarded - accepted)}"


def test_no_legacy_managed_server_kwargs_survive() -> None:
    """上游测试要求这些旧关键字在 launch_gradio 上根本不存在，命令门面也不得再传。"""
    legacy = {"api_server_tier", "api_server_language", "api_server_ocr_mode", "api_server_no_flash", "api_server_no_advanced"}
    assert not (legacy & _forwarded_kwargs())
    assert not (legacy & _accepted_params())


def test_launch_webui_signature_matches_the_startup_tier_surface() -> None:
    """档位参数叫 tier、默认 auto，且没有已失效的 latex／language 参数。"""
    params = {arg.arg for arg in _function(_tree("mineru/kit/commands/webui.py"), "launch_webui").args.kwonlyargs}
    assert "tier" in params
    assert not ({"latex_delimiters_type", "api_server_language", "api_server_tier"} & params)


def test_webui_command_exposes_only_the_current_tier_option() -> None:
    """CLI 面与 docs/next/cli/mineru-kit-webui.md 一致：只有 --tier，默认 auto。"""
    names, defaults = _webui_option_names()
    assert "--tier" in names
    assert "--api-server-tier" not in names
    assert defaults["tier"] == "auto"


def test_startup_tier_validation_accepts_auto() -> None:
    """auto 是启动面的合法取值，不该被实体档位集合拒掉。"""
    for value in ("auto", "flash", "basic", "standard", "advanced"):
        assert _validate_server_tier(value) == value

    with pytest.raises(typer.Exit):
        _validate_server_tier("unknown")
