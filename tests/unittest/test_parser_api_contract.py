from docvortex.schema import Producer
from mineru.integrations.docvortex import build_metadata
import asyncio
import base64
import importlib
import inspect
import io
import json
import logging
import subprocess
import sys
import time
import zipfile
from types import SimpleNamespace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pypdf import PdfWriter
from test_tasks_sdk import bind_transport, parse, task_snapshot, zip_output

import mineru.parser.api_client as api_client
import mineru.parser.api_server as api_server
import mineru.parser.tier as parser_tier
from mineru.config import VlmConfig
from mineru.parser import MIDDLE_JSON_SCHEMA_VERSION
from mineru.parser.api_client import (
    MinerUApiParser,
    _pages_from_middle_json,
    _parse_result_from_zip_bytes,
    should_trust_env_for_url,
)
from mineru.parser.api_server import (
    _API_SERVER_LANGUAGES,
    CreateJobRequest,
    CreateUploadRequest,
    FileParseInfo,
    FileStore,
    HealthResponse,
    JobLinks,
    JobListItem,
    OutputFiles,
    create_app,
    main,
)
from mineru.tasks.contracts import OutputFileRef
from mineru.parser.base import ParseResult
from mineru.types import (
    ModelJson,
    DEFAULT_QUALITY_TIER_SELECTION_ORDER,
    DEPLOYMENT_TIERS,
    DeploymentTier,
    PARSING_RULE_TIER_SELECTION_ORDER,
    QUALITY_TIERS,
    SERVER_TIERS,
    TIER_ORDER,
    TIERS,
    TIERS_BY_SERVER_TIER,
    Tier,
    BlockType,
    ImageBlock,
    ImageBodyBlock,
    MiddleJson,
    PageInfo,
    select_default_quality_tier,
    select_parsing_rule_tier,
    validate_tier,
)
from mineru.version import __version__

runner = CliRunner()

_REMOVED_DISABLE_TABLE_PARAM = "disable" + "_table"
_REMOVED_DISABLE_FORMULA_PARAM = "disable" + "_formula"
_REMOVED_TABLE_ENABLE_PARAM = "table" + "_enable"
_REMOVED_FORMULA_ENABLE_PARAM = "formula" + "_enable"
_REMOVED_DISABLE_TABLE_OPTION = "--disable-" + "table"
_REMOVED_DISABLE_FORMULA_OPTION = "--disable-" + "formula"
_REMOVED_TABLE_ENABLE_ENV = "MINERU_" + "TABLE" + "_ENABLE"
_REMOVED_FORMULA_ENABLE_ENV = "MINERU_" + "FORMULA" + "_ENABLE"


def _stub_api_server_dependency_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """只跳过服务依赖预检，避免覆盖全局导入而破坏运行时的惰性加载。"""
    monkeypatch.setattr(api_server, "ensure_tier_runtime_dependencies", lambda *_args, **_kwargs: None)


def _full_middle_json(*pages: PageInfo) -> MiddleJson:
    """构造未抽页的严格 MiddleJson 测试对象。"""
    return MiddleJson(
        pages=list(pages),
        is_full_document=True,
        metadata={"file_suffix": "pdf", "producer": Producer(name="mineru", version=__version__)},
        extensions=build_metadata(
            effort="medium",
            parse_mode="txt",
        ),
    )


def _model_payload() -> dict[str, Any]:
    """构造 ZIP 内的完整分析协议，保留原始模型块用于传输回归。"""

    return ModelJson(
        pages=[[{"raw": "model"}]],
        page_index_map=[],
        metadata={"file_suffix": "pdf", "producer": {"name": "mineru", "version": __version__}},
    ).to_dict()


def _current_payload(pages: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    """构造严格 Middle JSON 2.0 API envelope。"""
    payload: dict[str, Any] = {
        "schema_version": MIDDLE_JSON_SCHEMA_VERSION,
        "pages": pages,
        "is_full_document": True,
        "metadata": {"file_suffix": "pdf", "producer": {"name": "mineru", "version": __version__}},
        "schema": "docvortex.middle",
        "extensions": {"mineru": {"tier": "basic", "parse_mode": "txt"}},
    }
    payload.update(extra)
    return payload


def _current_image_page(image_path: str, *, page_idx: int = 0) -> dict[str, Any]:
    """构造带一个图片 sidecar 的严格 PDF 页面。"""
    bbox = [0.0, 0.0, 0.1, 0.1]
    return {
        "page_idx": page_idx,
        "blocks": [
            {
                "type": "image",
                "index": 0,
                "bbox": bbox,
                "content": [
                    {
                        "type": "image_body",
                        "index": 0,
                        "bbox": bbox,
                        "content": "",
                        "image_path": image_path,
                    }
                ],
            }
        ],
    }


def _middle_json_with_image_path(image_path: str) -> MiddleJson:
    """构造带指定 sidecar 路径的 PDF 页面，用于素材路径防护契约。"""
    return MiddleJson.from_dict(_current_payload([_current_image_page(image_path)]))


_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _zip_bytes(payload: dict[str, Any], sidecars: dict[str, bytes] | None = None, *, name: str = "middle_json.json") -> bytes:
    """构造 API 结果 zip，供客户端产物解析契约直接使用。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, json.dumps(payload, ensure_ascii=False))
        for entry, data in (sidecars or {}).items():
            archive.writestr(entry, data)
    return buffer.getvalue()


def _stored_input(file_store: FileStore, data: bytes, *, filename: str = "demo.pdf", mime_type: str = "application/pdf") -> str:
    """把字节登记成可引用的输入文件，返回其内部 ``file_id``。"""
    upload = file_store.create_upload(
        CreateUploadRequest.model_validate({"filename": filename, "bytes": len(data), "mime_type": mime_type})
    )
    file_store.store_upload_data(upload.id, data)
    completed = file_store.complete_upload(upload.id, None)
    assert completed.file is not None
    return completed.file.id


def _execution_request(file_store: FileStore, file_id: str, data: bytes, **overrides: Any) -> api_server._ExecutionRequest:
    """构造执行内核的单文件请求：公开产物身份与内部源引用分开保存。"""
    payload: dict[str, Any] = {
        "source": {"type": "file_id", "file_id": file_id},
        "file_id": file_store.reserve_file_id(),
        "file_name": "demo.pdf",
        "bytes": len(data),
        "sha256sum": None,
        "tier": "standard",
        "ocr_mode": "auto",
        "output_formats": ["default"],
    }
    payload.update(overrides)
    return api_server._ExecutionRequest.model_validate(payload)


def test_backend_analyze_import_does_not_require_vlm_utils() -> None:
    """校验统一 backend 入口导入阶段不强依赖 VLM 工具包。"""
    repo_root = Path(__file__).resolve().parents[2]
    code = """
import importlib.abc
import sys


class BlockVlmUtilsFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        # 阻断 mineru_vl_utils 导入，用来验证 Hybrid basic 的 lazy import 边界。
        if fullname == "mineru_vl_utils" or fullname.startswith("mineru_vl_utils."):
            raise ModuleNotFoundError(f"blocked VLM utility import: {fullname}")
        return None


sys.meta_path.insert(0, BlockVlmUtilsFinder())
import mineru.backend.analyze
print("ok")
"""

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_dependency_preflight_does_not_load_hybrid_runtime_without_torch() -> None:
    """校验 light stack 的依赖预检不会在检查前加载 Hybrid 与 Torch。"""
    repo_root = Path(__file__).resolve().parents[2]
    code = """
import importlib.abc
import os
import sys

os.environ["MINERU_MODEL_SMALL_BACKEND"] = "onnx"


class BlockTorchFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        # 阻断 Torch 导入，验证依赖预检只加载轻量设备选择模块。
        if fullname == "torch" or fullname.startswith("torch."):
            raise ModuleNotFoundError(f"blocked Torch import: {fullname}", name=fullname)
        return None


sys.meta_path.insert(0, BlockTorchFinder())
from mineru.parser.tier import required_modules_for_tier

assert required_modules_for_tier("basic") == ["onnxruntime"]
assert "mineru.model.runtime.hybrid" not in sys.modules
print("ok")
"""

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_light_pdf_pipeline_import_does_not_require_torch() -> None:
    """校验 light stack 首次加载 PDF pipeline 时不会导入 Torch。"""
    repo_root = Path(__file__).resolve().parents[2]
    code = """
import builtins
import importlib.util
import os
import sys

os.environ["MINERU_MODEL_SMALL_BACKEND"] = "onnx"
real_import = builtins.__import__
real_find_spec = importlib.util.find_spec


def block_torch_import(name, globals=None, locals=None, fromlist=(), level=0):
    # 阻断真实 Torch 导入，同时允许第三方依赖探测到“未安装”状态。
    if name == "torch" or name.startswith("torch."):
        raise ModuleNotFoundError(f"blocked Torch import: {name}", name=name)
    return real_import(name, globals, locals, fromlist, level)


def hide_torch_spec(name, package=None):
    # 模拟 core 安装中不存在 Torch distribution，避免能力探测误判。
    if name == "torch" or name.startswith("torch."):
        return None
    return real_find_spec(name, package)


builtins.__import__ = block_torch_import
importlib.util.find_spec = hide_torch_spec

import mineru.model.runtime.hybrid
import mineru.backend.analysis.pdf.pipeline

assert not any(name == "torch" or name.startswith("torch.") for name in sys.modules)
print("ok")
"""

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_hybrid_context_does_not_resolve_full_weights_before_stack_selection() -> None:
    """校验 Context 获取 Layout/MFR 时不提前解析 full-stack 权重路径。"""
    from mineru.model.download import ModelPath
    from mineru.model.runtime.contracts import AtomicModelName
    from mineru.model.runtime.hybrid import HybridLocalModelContext

    class _RecordingAtomManager:
        """记录 Context 交给 atom model 分派器的参数。"""

        def __init__(self) -> None:
            """初始化原子模型请求列表。"""
            self.calls: list[dict[str, Any]] = []

        def get_atom_model(self, **kwargs: Any) -> dict[str, Any]:
            """记录原子模型请求并原样返回。"""
            self.calls.append(dict(kwargs))
            return dict(kwargs)

    context = object.__new__(HybridLocalModelContext)
    manager = _RecordingAtomManager()
    context.device = "cpu"
    context.small_backend = "onnx"
    from mineru.model.runtime.device_types import OnnxSelection, RuntimeDevice

    context._resource = None
    context._device_decision = RuntimeDevice(OnnxSelection())
    context.atom_model_manager = manager  # type: ignore[assignment]

    with patch.object(ModelPath, "ensure", side_effect=AssertionError("full weight path resolved too early")):
        context.get_layout_model()
        context.get_mfr_model()

    assert manager.calls == [
        {"atom_model_name": AtomicModelName.Layout, "device": "cpu", "small_backend": "onnx"},
        {"atom_model_name": AtomicModelName.MFR, "device": "cpu", "small_backend": "onnx"},
    ]


def test_public_parser_import_does_not_load_opencv() -> None:
    """校验公共 parser 导入在无 libGL 的 headless 环境中不加载 OpenCV。"""
    repo_root = Path(__file__).resolve().parents[2]
    code = """
import importlib.abc
import sys


class BlockCv2Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        # 模拟 headless Linux 缺少 libGL 时 cv2 的导入错误。
        if fullname == "cv2" or fullname.startswith("cv2."):
            raise ImportError("libGL.so.1: cannot open shared object file: No such file or directory")
        return None


sys.meta_path.insert(0, BlockCv2Finder())
import mineru.parser

assert "cv2" not in sys.modules
print("ok")
"""

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_hybrid_local_runtime_uses_context_names_and_local_lock_env() -> None:
    """校验 Hybrid 本地模型运行时只暴露 context 命名，并优先读取新的本地锁环境变量。"""
    repo_root = Path(__file__).resolve().parents[2]
    code = """
import os

os.environ["MINERU_ENABLE_LOCAL_MODEL_INFERENCE_LOCKS"] = "true"
os.environ["MINERU_ENABLE_PIPELINE_INFERENCE_LOCKS"] = "false"

from mineru.model.runtime import hybrid as local_model_runtime

assert hasattr(local_model_runtime, "HybridLocalModelContext")
assert hasattr(local_model_runtime, "HybridLocalModelContextSingleton")
for removed_name in [
    "Mineru" + "PipelineModel",
    "Mineru" + "HybridModel",
    "Hybrid" + "ModelSingleton",
]:
    assert not hasattr(local_model_runtime, removed_name)
assert local_model_runtime.LOCAL_MODEL_INFERENCE_LOCKS_ENABLED is True
print("ok")
"""

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_effort_for_tier_rejects_unknown_tier() -> None:
    """校验 effort 由 tier 派生，非法 tier 被拒绝。"""
    from mineru.parser.tier import effort_for_tier

    assert effort_for_tier("basic") == "medium"
    assert effort_for_tier("standard") == "high"
    assert effort_for_tier("advanced") == "xhigh"
    with pytest.raises(ValueError, match="Unsupported tier 'ultra'"):
        effort_for_tier("ultra")


def test_tier_runtime_options_map_hybrid_effort() -> None:
    """校验 tier 到 effort 的共享映射，避免 API/Gradio 分叉维护。"""
    from mineru.parser.tier import runtime_options_for_tier

    assert runtime_options_for_tier("flash").effort == "flash"
    assert runtime_options_for_tier("basic").effort == "medium"
    assert runtime_options_for_tier("standard").effort == "high"
    assert runtime_options_for_tier("advanced").effort == "xhigh"


@pytest.mark.parametrize("module_name", ["torch", "vllm", "lmdeploy", "mlx_vlm", "onnxruntime", "mineru_llama_cpp"])
def test_standard_dependency_error_recommends_backend_extra(monkeypatch: pytest.MonkeyPatch, module_name: str) -> None:
    """各后端缺依赖时保留模块名称，并且只推荐项目中真实存在的安装 extra。"""
    import re

    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib

    monkeypatch.setattr(parser_tier, "installed_distribution_name", lambda: "mineru")

    error = parser_tier.TierDependencyError("standard", [module_name])
    message = str(error)
    project = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    recommended_extras = set(re.findall(r"mineru\[([^\]]+)\]", message))

    assert module_name in message
    assert "mineru[standard]" not in message
    assert recommended_extras == {"torch", "full"}
    assert recommended_extras <= project["optional-dependencies"].keys()
    assert "standard" not in project["optional-dependencies"]


def test_advanced_is_not_a_deployment_dependency_tier() -> None:
    with pytest.raises(ValueError, match="Unsupported deployment tier 'advanced'"):
        parser_tier.required_modules_for_tier("advanced")  # type: ignore[arg-type]


def test_public_tier_literals_match_product_contract() -> None:
    from mineru.parser.tier import runtime_options_for_tier

    assert TIERS == ("flash", "basic", "standard", "advanced")
    assert TIER_ORDER == {"flash": 0, "basic": 1, "standard": 2, "advanced": 3}
    assert validate_tier("advanced") == "advanced"
    with pytest.raises(ValueError, match="Unsupported tier 'ultra'"):
        runtime_options_for_tier("ultra")


def test_server_and_deployment_tier_constants_match_product_contract() -> None:
    assert SERVER_TIERS == ("flash", "basic", "standard", "advanced")
    assert DEPLOYMENT_TIERS == ("basic", "standard")
    assert TIERS_BY_SERVER_TIER == {
        "flash": ("flash",),
        "basic": ("flash", "basic"),
        "standard": ("flash", "basic", "standard"),
        "advanced": ("flash", "basic", "standard", "advanced"),
    }


def test_implicit_tier_selection_excludes_advanced() -> None:
    assert DEFAULT_QUALITY_TIER_SELECTION_ORDER == ("standard", "basic")
    assert QUALITY_TIERS == frozenset(("basic", "standard", "advanced"))
    assert PARSING_RULE_TIER_SELECTION_ORDER == ("standard", "basic", "flash")
    assert select_default_quality_tier(("basic", "advanced", "standard")) == "standard"
    assert select_default_quality_tier(("advanced", "basic")) == "basic"
    assert select_default_quality_tier(("advanced",)) is None
    assert select_parsing_rule_tier(("advanced", "basic", "flash")) == "basic"
    assert select_parsing_rule_tier(("advanced", "flash")) == "flash"


def test_api_client_builds_file_page_range_without_options(tmp_path: Path) -> None:
    """创建请求只携带清单身份字段与默认结果包，不再携带 options 外壳。"""
    pdf = tmp_path / "demo.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    parser = MinerUApiParser(api_url="http://localhost:8000", tier="standard")

    payload = parser._payload(pdf, "1,3-5")

    assert payload["output_formats"] == ["default"]
    assert payload["tier"] == "standard"
    assert payload["files"][0]["file_name"] == "demo.pdf"
    assert payload["files"][0]["page_range"] == "1,3-5"
    assert payload["files"][0]["bytes"] == pdf.stat().st_size
    assert payload["files"][0]["sha256sum"]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("page_range, expected", [("", None), ("   ", None), (" 2 - 4 ", "2-4"), ("all", "all")])
def test_api_client_payload_omits_only_empty_page_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asynchronous: bool, page_range: str, expected: str | None
) -> None:
    """同步和异步解析 PDF 时，提交请求省略空白页范围，并规范化显式范围。"""
    source = tmp_path / "source.pdf"
    writer = PdfWriter()
    for _ in range(4):
        writer.add_blank_page(width=72, height=72)
    writer.write(source)
    snapshot = task_snapshot(file_name=source.name, size=source.stat().st_size)
    submitted: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        """记录任务创建请求，并提供已完成的任务详情和结果包。"""
        if request.method == "POST" and request.url.path == "/v1/tasks":
            submitted.append(json.loads(request.content)["files"][0])
            return httpx.Response(202, json=snapshot)
        if request.method == "GET" and request.url.path == "/v1/tasks/task-one":
            return httpx.Response(200, json=snapshot)
        assert request.method == "GET" and request.url.host == "storage.test"
        return httpx.Response(200, content=zip_output())

    bind_transport(monkeypatch, respond)
    parse(MinerUApiParser(api_url="https://api.test"), source, asynchronous, page_range=page_range)
    (file,) = submitted
    if expected is None:
        assert "page_range" not in file
    else:
        assert file["page_range"] == expected


def test_api_client_uses_env_api_key_when_no_api_key_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINERU_API_KEY", "env-key")

    parser = MinerUApiParser(api_url="https://mineru.net/api", tier="standard")

    assert parser._headers()["Authorization"] == "Bearer env-key"


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, object], text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> dict[str, object]:
        return self._payload


def test_api_client_maps_remote_401_to_invalid_api_key() -> None:
    response = _FakeResponse(
        401,
        {
            "traceId": "trace-1",
            "msgCode": "A0202",
            "msg": "user authenticate failed",
            "data": None,
            "success": False,
            "total": 0,
        },
        text='{"msgCode":"A0202","msg":"user authenticate failed"}',
    )

    with pytest.raises(api_client._V1APIError) as exc_info:
        MinerUApiParser._check(response)

    assert exc_info.value.code == "invalid_api_key"
    assert exc_info.value.message == "Remote authentication failed: user authenticate failed"
    assert exc_info.value.param == "parse_server.remote.api_key"


def test_api_client_preserves_structured_error_body_on_http_error() -> None:
    response = _FakeResponse(
        401,
        {
            "error": {
                "type": "authentication_error",
                "code": "invalid_api_key",
                "message": "Invalid or missing API key",
                "param": "api_key",
            }
        },
        text='{"error":{"code":"invalid_api_key"}}',
    )

    with pytest.raises(api_client._V1APIError) as exc_info:
        MinerUApiParser._check(response)

    assert exc_info.value.code == "invalid_api_key"
    assert exc_info.value.message == "Invalid or missing API key"
    assert exc_info.value.param == "api_key"


def test_api_client_ignores_legacy_detail_error_envelope() -> None:
    response = _FakeResponse(
        400,
        {
            "detail": {
                "error": {
                    "type": "invalid_request_error",
                    "code": "invalid_request",
                    "message": "legacy detail envelope",
                }
            }
        },
        text='{"detail":{"error":{"code":"invalid_request"}}}',
    )

    with pytest.raises(api_client._V1APIError) as exc_info:
        MinerUApiParser._check(response)

    assert exc_info.value.code == "http_error"
    assert exc_info.value.message.startswith("HTTP 400:")


def test_api_client_inlines_image_sidecar_from_zip() -> None:
    """include_images 时把 zip 内的图片 sidecar 内联为 data URI。"""
    payload = _zip_bytes(_current_payload([_current_image_page("images/chart.png")]), {"images/chart.png": _PNG_BYTES})

    result = _parse_result_from_zip_bytes(payload, include_images=True)

    image_body = result.pages[0].blocks[0].content[0]  # type: ignore[union-attr]
    assert image_body.image_base64 == "data:image/png;base64," + base64.b64encode(_PNG_BYTES).decode("ascii")  # type: ignore[union-attr]
    assert image_body.image_path is None  # type: ignore[union-attr]


def test_api_client_accepts_legacy_official_layout_json() -> None:
    """官方历史包名 layout.json 仍是可接受的 middle_json 条目。"""
    payload = _zip_bytes(_current_payload([{"page_idx": 0, "blocks": []}]), name="layout.json")

    result = _parse_result_from_zip_bytes(payload, include_images=False)

    assert isinstance(result, ParseResult)
    assert [page.page_idx for page in result.pages] == [0]


def test_api_client_include_images_downloads_single_zip() -> None:
    """单个 zip 同时提供 middle_json 与图片素材，无需第二次请求。"""
    payload = _zip_bytes(
        _current_payload([_current_image_page("images/chart.png"), {"page_idx": 1, "blocks": []}]),
        {"images/chart.png": _PNG_BYTES},
    )

    result = _parse_result_from_zip_bytes(payload, include_images=True)

    assert [page.page_idx for page in result.pages] == [0, 1]
    assert result.pages[0].blocks[0].content[0].image_base64 is not None  # type: ignore[union-attr]


def test_api_client_does_not_read_image_cache_from_zip_unless_requested() -> None:
    """未请求图片素材时保留 sidecar 相对路径，不读取 zip 内的图片字节。"""
    payload = _zip_bytes(_current_payload([_current_image_page("images/chart.png")]), {"images/chart.png": _PNG_BYTES})

    result = _parse_result_from_zip_bytes(payload, include_images=False)

    image_body = result.pages[0].blocks[0].content[0]  # type: ignore[union-attr]
    assert image_body.image_base64 is None  # type: ignore[union-attr]
    assert image_body.image_path == "images/chart.png"  # type: ignore[union-attr]


def test_api_client_async_include_images_downloads_single_zip() -> None:
    """异步与同步共用同一个 zip 解析入口。"""
    payload = _zip_bytes(_current_payload([_current_image_page("images/chart.png")]), {"images/chart.png": _PNG_BYTES})

    result = _parse_result_from_zip_bytes(payload, include_images=True)

    assert result.pages[0].page_idx == 0
    assert result.pages[0].blocks[0].content[0].image_base64 is not None  # type: ignore[union-attr]


def test_api_client_include_images_rejects_unsafe_image_entries() -> None:
    """middle_json 引用越界路径时在读取前拒绝。"""
    payload = _zip_bytes(_current_payload([_current_image_page("../secret.png")]), {"../secret.png": b"secret"})

    with pytest.raises(api_client._V1APIError) as exc_info:
        _parse_result_from_zip_bytes(payload, include_images=True)

    assert exc_info.value.code == "invalid_image_sidecar"


def test_api_client_include_images_rejects_unsafe_zip_image_sidecar_paths() -> None:
    """zip 只含越界条目名时不把它当作 sidecar 读取。"""
    payload = _zip_bytes(_current_payload([_current_image_page("images/chart.png")]), {"../images/chart.png": _PNG_BYTES})

    with pytest.raises(api_client._V1APIError) as exc_info:
        _parse_result_from_zip_bytes(payload, include_images=True)

    assert exc_info.value.code == "invalid_image_sidecar"
    assert "Missing image sidecar in ZIP" in exc_info.value.message


def test_async_api_client_include_images_rejects_unsafe_zip_image_sidecar_paths() -> None:
    """异步路径共用同一 sidecar 安全校验。"""
    payload = _zip_bytes(_current_payload([_current_image_page("images/chart.png")]), {"../images/chart.png": _PNG_BYTES})

    with pytest.raises(api_client._V1APIError) as exc_info:
        _parse_result_from_zip_bytes(payload, include_images=True)

    assert exc_info.value.code == "invalid_image_sidecar"


def test_api_client_disables_env_proxy_for_local_network_urls() -> None:
    assert should_trust_env_for_url("http://localhost:8000") is False
    assert should_trust_env_for_url("http://127.0.0.1:8000") is False
    assert should_trust_env_for_url("http://192.168.1.20:8000/api") is False
    assert should_trust_env_for_url("https://mineru.net/api") is True


def test_api_client_passes_trust_env_from_api_url() -> None:
    """本机地址不使用环境代理，公网地址使用。"""
    assert MinerUApiParser(api_url="http://127.0.0.1:8000")._trust_env is False
    assert MinerUApiParser(api_url="https://mineru.net/api")._trust_env is True


def test_api_client_poll_timeout_budget_is_one_hour() -> None:
    """验证 v1 job 轮询最大等待预算为 1 小时。"""
    assert api_client._POLL_INTERVAL_SECONDS == 1
    assert MinerUApiParser().poll_timeout_seconds == 60 * 60


def test_api_client_retries_upload_content_put(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    class _Client:
        def put(self, _url: str, *, headers: dict[str, str], content: bytes) -> httpx.Response:
            nonlocal calls
            assert headers == {"Content-Type": "application/pdf"}
            assert content == b"pdf"
            calls += 1
            if calls == 1:
                raise httpx.WriteError("connection closed")
            return httpx.Response(200)

    monkeypatch.setattr(api_client.time, "sleep", lambda _delay: None)

    response = api_client._request_with_retry(
        _Client(),  # type: ignore[arg-type]
        "PUT",
        "https://upload.example/content",
        stage="upload content",
        headers={"Content-Type": "application/pdf"},
        content=b"pdf",
    )

    assert response.status_code == 200
    assert calls == 2


def test_api_client_omits_tier_when_unspecified(tmp_path: Path) -> None:
    """未指定 tier 时不发送 tier，由服务端选择默认档。"""
    pdf = tmp_path / "demo.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    parser = MinerUApiParser(api_url="http://localhost:8000")

    assert "tier" not in parser._payload(pdf, "")


def test_api_client_constructor_exposes_request_ocr_without_legacy_options() -> None:
    """验证 OCR 使用显式请求参数，且不恢复旧 method 或图片分析选项。"""
    parameters = inspect.signature(MinerUApiParser).parameters

    assert parameters["ocr_mode"].default is None
    assert "method" not in parameters
    assert "image_analysis" not in parameters


def test_api_client_rejects_missing_middle_json_output() -> None:
    """结果包缺少 middle_json 条目时报告可用条目。"""
    payload = _zip_bytes(_current_payload([{"page_idx": 0, "blocks": []}]), name="notes.txt")

    with pytest.raises(api_client._V1APIError) as exc_info:
        _parse_result_from_zip_bytes(payload, include_images=False)

    assert exc_info.value.code == "missing_middle_json_output"
    assert "available entries: notes.txt" in exc_info.value.message


def test_api_client_accepts_middle_json_current_pages() -> None:
    """验证 API client 恢复严格 2.0 pages envelope；legacy pdf_info 由 accepts_remote_pdf_info 系列覆盖。"""
    pages = _pages_from_middle_json(_current_payload([{"page_idx": 2, "blocks": []}]))

    assert len(pages) == 1
    assert pages[0].page_idx == 2


@pytest.mark.parametrize(
    "payload",
    [
        {"pages": [{"page_idx": 0, "blocks": []}]},
        {"schema_version": "3.0", "pages": [{"page_idx": 0, "blocks": []}]},
    ],
)
def test_api_client_rejects_unknown_schema_version(payload: dict[str, object]) -> None:
    """验证缺失版本与未知版本 payload 仍要求重新解析；pdf_info 走 legacy 迁移单独覆盖。"""
    with pytest.raises((ValueError, api_client._V1APIError), match="reparse the source document"):
        _pages_from_middle_json(payload)


def test_create_job_request_accepts_new_format_names_and_rejects_options() -> None:
    req = CreateJobRequest.model_validate(
        {
            "files": [
                {
                    "source": {"type": "local", "path": "/tmp/demo.pdf"},
                    "page_range": None,
                }
            ],
            "output_formats": ["middle_json", "structured_content"],
        }
    )
    assert req.files[0].page_range is None
    assert req.output_formats == ["middle_json", "structured_content"]

    unsupported = CreateJobRequest.model_validate(
        {
            "files": [{"source": {"type": "local", "path": "/tmp/demo.pdf"}}],
            "output_formats": ["images"],
        }
    )
    assert unsupported.output_formats == ["images"]

    with pytest.raises(ValidationError):
        CreateJobRequest.model_validate(
            {
                "files": [{"source": {"type": "local", "path": "/tmp/demo.pdf"}}],
                "wait": 5,
            }
        )

    with pytest.raises(ValidationError):
        CreateJobRequest.model_validate(
            {
                "files": [
                    {
                        "source": {"type": "local", "path": "/tmp/demo.pdf"},
                        "options": {"page_range": "1"},
                    }
                ],
            }
        )


def test_api_server_rejects_local_source_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    source = tmp_path / "demo.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    app = create_app(upload_dir=str(tmp_path / "api"), tiers=("flash",))

    with TestClient(app) as client:
        response = client.post(
            "/v1/parse/jobs",
            json={"tier": "flash", "files": [{"source": {"type": "local", "path": str(source)}}]},
        )

    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "unsupported_source"
    assert body["error"]["param"] == "files.0.source"
    assert "--allow-local-source" in body["error"]["message"]


def test_api_server_health_sources_reflect_local_source_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    default_app = create_app(upload_dir=str(tmp_path / "default"), tiers=("flash",))
    local_app = create_app(upload_dir=str(tmp_path / "local"), tiers=("flash",), allow_local_source=True)

    with TestClient(default_app) as client:
        default_sources = client.get("/v1/health").json()["features"]["parse_sources"]
    with TestClient(local_app) as client:
        local_sources = client.get("/v1/health").json()["features"]["parse_sources"]

    assert default_sources == ["file_id", "url", "inline"]
    assert local_sources == ["file_id", "url", "inline", "local"]


def test_api_server_rejects_inline_source_over_configured_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path), tiers=("flash",), max_inline_bytes=3)

    with TestClient(app) as client:
        response = client.post(
            "/v1/parse/jobs",
            json={
                "tier": "flash",
                "files": [
                    {
                        "source": {
                            "type": "inline",
                            "name": "demo.pdf",
                            "data": base64.b64encode(b"1234").decode("ascii"),
                        }
                    }
                ],
            },
        )

    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "unsupported_source"
    assert body["error"]["param"] == "files.0.source"
    assert "max_inline_bytes" in body["error"]["message"]


def test_api_server_rejects_plain_http_url_source_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path), tiers=("flash",))

    with TestClient(app) as client:
        response = client.post(
            "/v1/parse/jobs",
            json={"tier": "flash", "files": [{"source": {"type": "url", "url": "http://example.test/demo.pdf"}}]},
        )

    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "unsupported_source"
    assert body["error"]["param"] == "files.0.source"
    assert "https" in body["error"]["message"]


def test_api_server_rejects_unsupported_output_format_with_specific_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    source = tmp_path / "demo.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    app = create_app(upload_dir=str(tmp_path), tiers=("flash",), allow_local_source=True)

    with TestClient(app) as client:
        response = client.post(
            "/v1/parse/jobs",
            json={
                "tier": "flash",
                "files": [{"source": {"type": "local", "path": str(source)}}],
                "output_formats": ["images"],
            },
        )

    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "unsupported_output_format"
    assert body["error"]["param"] is None
    assert "Unknown output format: images" in body["error"]["message"]


def test_api_server_rejects_unsupported_source_type_with_specific_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path), tiers=("flash",))

    with TestClient(app) as client:
        response = client.post(
            "/v1/parse/jobs",
            json={
                "tier": "flash",
                "files": [{"source": {"type": "s3", "uri": "s3://bucket/demo.pdf"}}],
            },
        )

    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "unsupported_source"
    assert body["error"]["param"] == "files.0.source"


def test_local_parse_server_rejects_callback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path))
    client = TestClient(app)

    response = client.post(
        "/v1/parse/jobs",
        json={
            "files": [{"source": {"type": "local", "path": str(tmp_path / "demo.pdf")}}],
            "callback": {"url": "https://example.com/mineru-webhook", "secret": "secret"},
        },
    )

    assert response.status_code == 400
    body = response.json()
    assert "detail" not in body
    assert body["error"]["code"] == "invalid_request"
    assert "Webhook callback is not supported" in body["error"]["message"]


def test_api_server_validation_errors_use_error_envelope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path))
    client = TestClient(app)

    response = client.post("/v1/parse/jobs", json={"files": []})

    assert response.status_code == 400
    body = response.json()
    assert "detail" not in body
    assert body["error"]["type"] == "invalid_request_error"
    assert body["error"]["code"] == "invalid_request"
    assert "Invalid request" in body["error"]["message"]


def test_api_server_unhandled_exceptions_use_error_envelope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path))

    @app.get("/boom")
    async def _boom() -> None:
        raise RuntimeError("boom")

    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/boom")

    assert response.status_code == 500
    body = response.json()
    assert "detail" not in body
    assert body["error"] == {
        "code": "internal_error",
        "message": "Internal server error",
    }


def test_create_app_does_not_read_runtime_settings_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mineru.model.runtime import tier_recommendation

    _stub_api_server_dependency_preflight(monkeypatch)
    monkeypatch.setattr(tier_recommendation, "recommend_tiers", lambda **kwargs: SimpleNamespace(pdf_image_tiers=TIERS))
    monkeypatch.setenv("MINERU_TIER", "advanced")
    monkeypatch.setenv("MINERU_BACKEND", "hybrid-auto-engine")
    monkeypatch.setenv("MINERU_CONCURRENCY", "9")
    monkeypatch.setenv("MINERU_URL_TIMEOUT", "99")
    monkeypatch.setenv("MINERU_LANGUAGE", "en")
    monkeypatch.setenv("MINERU_OCR_MODE", "ocr")
    monkeypatch.setenv("MINERU_EFFORT", "high")
    monkeypatch.setenv(_REMOVED_TABLE_ENABLE_ENV, "false")
    monkeypatch.setenv(_REMOVED_FORMULA_ENABLE_ENV, "false")
    monkeypatch.setenv("MINERU_IMAGE_ANALYSIS", "false")

    app = create_app(upload_dir=str(tmp_path))

    assert app.state.model_tier == "standard"
    assert app.state.concurrency == 1
    assert app.state.url_timeout == 60
    assert app.state.allow_local_source is False
    assert app.state.max_inline_bytes == 1024 * 1024
    assert app.state.allow_http_source is False
    assert app.state.language == "ch"
    assert not hasattr(app.state, "ocr_mode")
    assert app.state.effort == "high"
    assert app.state.image_analysis is True
    assert not hasattr(app.state, _REMOVED_TABLE_ENABLE_PARAM)
    assert not hasattr(app.state, _REMOVED_FORMULA_ENABLE_PARAM)


def test_api_server_cli_no_longer_exposes_reload() -> None:
    result = runner.invoke(main, ["--reload"])

    assert result.exit_code != 0
    assert "No such option" in result.output
    assert "--reload" in result.output


def test_output_files_expose_new_names_without_inline_content() -> None:
    ref = OutputFileRef(file_id="file-1", bytes=12)
    outputs = OutputFiles(middle_json=ref, structured_content=ref)

    assert outputs.model_dump(by_alias=True, exclude_none=True) == {
        "middle_json": {"file_id": "file-1", "bytes": 12},
        "structured_content": {"file_id": "file-1", "bytes": 12},
    }

    with pytest.raises(ValidationError):
        OutputFileRef.model_validate({"file_id": "file-1", "bytes": 12, "content": "inline"})


def test_job_links_do_not_expose_sse_events() -> None:
    links = JobLinks(self="/v1/parse/jobs/job_1", cancel="/v1/parse/jobs/job_1")

    assert links.model_dump() == {
        "self": "/v1/parse/jobs/job_1",
        "cancel": "/v1/parse/jobs/job_1",
    }

    with pytest.raises(ValidationError):
        JobLinks.model_validate(
            {
                "self": "/v1/parse/jobs/job_1",
                "events": "/v1/parse/jobs/job_1/events",
                "cancel": "/v1/parse/jobs/job_1",
            }
        )


@pytest.mark.parametrize(
    ("output_format", "output_attr"),
    [
        ("markdown", "markdown"),
        ("structured_content", "structured_content"),
    ],
)
def test_api_server_rendered_outputs_do_not_return_image_sidecars(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    output_format: str,
    output_attr: str,
) -> None:
    image_body = ImageBodyBlock(
        type=BlockType.IMAGE_BODY,
        index=0,
        bbox=(0.0, 0.0, 0.1, 0.1),
        content="",
        image_base64=f"data:image/png;base64,{base64.b64encode(_PNG_BYTES).decode('ascii')}",
    )
    image_block = ImageBlock(
        type=BlockType.IMAGE,
        index=0,
        bbox=(0.0, 0.0, 0.1, 0.1),
        content=[image_body],
    )
    parse_result = ParseResult(
        middle_json=_full_middle_json(
            PageInfo(
                page_idx=0,
                blocks=[image_block],
            )
        ),
    )

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return parse_result

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    file_store = FileStore(tmp_path / "api-files")
    payload = b"%PDF-1.7\n"
    input_file_id = _stored_input(file_store, payload)
    rec = api_server.ExecutionStore().create(
        _execution_request(file_store, input_file_id, payload, artifact_formats=[output_format]),
        file_store,
    )

    asyncio.run(api_server._run_execution(rec, file_store, image_analysis=True))

    assert rec.status == "completed", rec.error
    output_files = rec.output_files
    assert output_files is not None
    assert getattr(output_files, output_attr) is not None
    # 图片 sidecar 不进入 jobs 的 output_files：素材只在自包含 zip 里外置。
    assert "images" not in output_files.model_dump(by_alias=True, exclude_none=True)


def test_api_server_run_job_normalizes_lightweight_file_tier_to_flash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        calls.append({"path": args[0], **kwargs})
        return ParseResult(middle_json=_full_middle_json(PageInfo(page_idx=0)))

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    file_store = FileStore(tmp_path / "api-files")
    payload = b"<p>content</p>"
    input_file_id = _stored_input(file_store, payload, filename="demo.html", mime_type="text/html")
    rec = api_server.ExecutionStore().create(
        _execution_request(
            file_store,
            input_file_id,
            payload,
            file_name="demo.html",
            tier="standard",
            artifact_formats=["middle_json"],
        ),
        file_store,
    )

    asyncio.run(api_server._run_execution(rec, file_store, image_analysis=True))

    assert [call["tier"] for call in calls] == ["flash"]
    assert calls[0]["source_context"] is not None
    # 请求档位保持 standard，只有实际执行按 ADR-0024 归一到 flash。
    assert rec.request.tier == "standard"
    assert rec.status == "completed", rec.error


def test_store_upload_data_rejects_declared_size_mismatch(tmp_path: Path) -> None:
    """声明 bytes 与 PUT 实际大小不一致时在落盘前拒绝。"""
    file_store = FileStore(tmp_path / "api-files")
    upload = file_store.create_upload(
        CreateUploadRequest.model_validate({"filename": "demo.pdf", "bytes": 4, "mime_type": "application/pdf"})
    )

    with pytest.raises(api_server.ApiServerError) as exc_info:
        file_store.store_upload_data(upload.id, b"too-many-bytes")

    assert exc_info.value.status_code == 413
    assert exc_info.value.error.code == "upload_size_mismatch"
    assert not (tmp_path / "api-files" / "blobs" / "_uploads" / upload.id).is_file()


def test_complete_upload_rejects_size_mismatch(tmp_path: Path) -> None:
    """complete 阶段复核实际大小，防止绕过 store_upload_data 的写入路径。"""
    file_store = FileStore(tmp_path / "api-files")
    upload = file_store.create_upload(
        CreateUploadRequest.model_validate({"filename": "demo.pdf", "bytes": 4, "mime_type": "application/pdf"})
    )
    blob = file_store._blobs / "_uploads" / upload.id
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"0123456789")

    with pytest.raises(api_server.ApiServerError) as exc_info:
        file_store.complete_upload(upload.id, None)

    assert exc_info.value.status_code == 413
    assert exc_info.value.error.code == "upload_size_mismatch"


def test_get_upload_expires_pending_records_and_discards_staged_data(tmp_path: Path) -> None:
    """expires_at 过后 pending 上传惰性转为 expired 终态并丢弃暂存数据，后续 PUT/complete 收到 409。"""
    file_store = FileStore(tmp_path / "api-files")
    upload = file_store.create_upload(
        CreateUploadRequest.model_validate({"filename": "demo.pdf", "bytes": 4, "mime_type": "application/pdf"})
    )
    file_store.store_upload_data(upload.id, b"demo")
    staged = tmp_path / "api-files" / "blobs" / "_uploads" / upload.id
    assert staged.is_file()

    file_store._uploads[upload.id].expires_at = int(time.time()) - 1

    rec = file_store.get_upload(upload.id)

    assert rec.status == "expired"
    assert not staged.is_file()
    with pytest.raises(api_server.ApiServerError) as exc_info:
        file_store.store_upload_data(upload.id, b"demo")
    assert exc_info.value.status_code == 409
    with pytest.raises(api_server.ApiServerError) as exc_info:
        file_store.complete_upload(upload.id, None)
    assert exc_info.value.status_code == 409


def test_get_upload_keeps_completed_records_after_expiry(tmp_path: Path) -> None:
    """completed 是终态，expires_at 过后不再翻转，文件保留交给独立的 retention 机制。"""
    file_store = FileStore(tmp_path / "api-files")
    sha = "00" * 32
    file_store.store_blob(b"demo", sha256hex=sha)
    upload = file_store.create_upload(
        CreateUploadRequest.model_validate(
            {"filename": "demo.pdf", "bytes": 4, "mime_type": "application/pdf", "sha256sum": sha}
        )
    )
    assert upload.status == "completed"

    file_store._uploads[upload.id].expires_at = int(time.time()) - 1

    assert file_store.get_upload(upload.id).status == "completed"


def test_run_job_preserves_input_file_id_and_keeps_source_undownloadable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """完成的 job 保留输入 file_id，不为源文件创建可下载的 parse_output 副本。"""

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return ParseResult(middle_json=_full_middle_json(PageInfo(page_idx=0)))

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    file_store = FileStore(tmp_path / "api-files")
    payload = b"%PDF-1.7 demo"
    input_file_id = _stored_input(file_store, payload)
    rec = api_server.ExecutionStore().create(
        _execution_request(file_store, input_file_id, payload, artifact_formats=["middle_json"]),
        file_store,
    )

    asyncio.run(api_server._run_execution(rec, file_store, image_analysis=True))

    assert rec.status == "completed", rec.error
    # 输入引用与产物身份分离：执行记录仍指向原输入，产物用新的公开 id。
    assert rec.request.source.file_id == input_file_id
    assert rec.request.file_id != input_file_id
    output_entries = {
        item.file_name: item.id
        for item in file_store.list_files(after=None, limit=1000, order="asc", purpose="parse_output").data
    }
    assert input_file_id not in set(output_entries.values())
    assert {"demo.pdf.middle.json", "demo.zip"} <= set(output_entries)
    # 源文件不被复制成可下载的 parse_output 产物。
    for file_id in output_entries.values():
        assert file_store.read_file_data(file_id) != payload
    with pytest.raises(api_server.ApiServerError) as exc_info:
        file_store.read_file_data(input_file_id)
    assert exc_info.value.status_code == 403


def test_create_job_request_rejects_more_than_max_files_per_job(tmp_path: Path) -> None:
    """超过广告的 max_files_per_job 时拒绝创建请求。"""
    source = str(tmp_path / "demo.pdf")
    entries = [{"source": {"type": "local", "path": source}}] * (api_server._MAX_FILES_PER_JOB_DEFAULT + 1)

    with pytest.raises(ValidationError):
        CreateJobRequest.model_validate({"files": entries, "tier": "flash"})


def test_job_responses_report_resolved_access_level(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """job 创建与查询响应携带按 api_key 解析的 access_level，而不是固定 registered。"""

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return ParseResult(middle_json=_full_middle_json(PageInfo(page_idx=0)))

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    source = tmp_path / "demo.html"
    source.write_text("<p>content</p>", encoding="utf-8")
    payload = {
        "files": [{"source": {"type": "local", "path": str(source)}}],
        "tier": "flash",
        "output_formats": ["middle_json"],
    }

    anonymous_app = create_app(upload_dir=str(tmp_path / "api-anonymous"), tiers=("flash",), allow_local_source=True)
    with TestClient(anonymous_app) as client:
        created = client.post("/v1/parse/jobs", json=payload)
        assert created.status_code == 202
        assert created.json()["access_level"] == "anonymous"
        fetched = client.get(f"/v1/parse/jobs/{created.json()['job_id']}")
        assert fetched.status_code == 200
        assert fetched.json()["access_level"] == "anonymous"

    registered_app = create_app(
        upload_dir=str(tmp_path / "api-registered"), tiers=("flash",), allow_local_source=True, api_key="secret-key"
    )
    with TestClient(registered_app) as client:
        created = client.post("/v1/parse/jobs", json=payload, headers={"Authorization": "Bearer secret-key"})
        assert created.status_code == 202
        assert created.json()["access_level"] == "registered"
        fetched = client.get(f"/v1/parse/jobs/{created.json()['job_id']}", headers={"Authorization": "Bearer secret-key"})
        assert fetched.status_code == 200
        assert fetched.json()["access_level"] == "registered"


def test_usage_counts_completed_files_and_reports_configured_concurrency(tmp_path: Path) -> None:
    """files_processed 按完成的文件计数，max_concurrent_jobs 报告配置上限而非剩余信号量。"""
    file_store = FileStore(tmp_path / "api-files")
    store = api_server.ExecutionStore(concurrency=2)
    payload = b"%PDF-1.7 demo"

    def _record(status: str) -> None:
        """登记一次单文件执行并直接置成终态，用量只按终态结算。"""
        file_id = _stored_input(file_store, payload)
        rec = store.create(_execution_request(file_store, file_id, payload), file_store)
        rec.status = status

    _record("completed")
    _record("failed")
    _record("completed")

    async def _report_while_busy() -> "api_server.UsageResponse":
        await store._semaphore.acquire()
        return store.usage("anonymous")

    usage = asyncio.run(_report_while_busy())

    assert usage.current.jobs_created == 3
    assert usage.current.files_processed == 2
    assert usage.limits.max_concurrent_jobs == 2


@pytest.mark.parametrize(("request_tier", "response_tier"), [("standard", "flash"), (None, "flash")])
def test_api_server_accepts_lightweight_job_without_requested_quality_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    request_tier: str | None,
    response_tier: str,
) -> None:
    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return ParseResult(middle_json=_full_middle_json(PageInfo(page_idx=0)))

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    source = tmp_path / "demo.html"
    source.write_text("<p>content</p>", encoding="utf-8")
    app = create_app(upload_dir=str(tmp_path / "api"), tiers=("flash",), allow_local_source=True)

    payload: dict[str, object] = {
        "files": [{"source": {"type": "local", "path": str(source)}}],
        "output_formats": ["middle_json"],
    }
    if request_tier is not None:
        payload["tier"] = request_tier

    response = TestClient(app).post("/v1/parse/jobs", json=payload)

    assert response.status_code == 202
    assert response.json()["tier"] == response_tier


@pytest.mark.parametrize(("request_tier", "response_tier"), [("standard", "flash"), (None, "flash")])
def test_api_server_lightweight_inputs_normalize_without_flash_tier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    request_tier: str | None,
    response_tier: str,
) -> None:
    """服务未开放 Flash 时，全轻量输入仍按 ADR-0024 归一到 flash 执行；显式档位不升降级。"""

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return ParseResult(middle_json=_full_middle_json(PageInfo(page_idx=0)))

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    source = tmp_path / "demo.html"
    source.write_text("<p>content</p>", encoding="utf-8")
    app = create_app(
        upload_dir=str(tmp_path / "api"),
        tiers=("basic", "standard"),
        allow_local_source=True,
    )

    payload: dict[str, object] = {
        "files": [{"source": {"type": "local", "path": str(source)}}],
        "output_formats": ["middle_json"],
    }
    if request_tier is not None:
        payload["tier"] = request_tier

    response = TestClient(app).post("/v1/parse/jobs", json=payload)

    assert response.status_code == 202
    assert response.json()["tier"] == response_tier


def test_api_server_mixed_batch_with_lightweight_input_uses_default_tier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """混批不是全轻量，档位取服务默认档而不是 flash 归一。"""

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return ParseResult(middle_json=_full_middle_json(PageInfo(page_idx=0)))

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    pdf_source = tmp_path / "demo.pdf"
    html_source = tmp_path / "demo.html"
    pdf_source.write_bytes(b"%PDF-1.7\n")
    html_source.write_text("<p>content</p>", encoding="utf-8")
    app = create_app(
        upload_dir=str(tmp_path / "api"),
        tiers=("basic", "standard"),
        allow_local_source=True,
    )

    response = TestClient(app).post(
        "/v1/parse/jobs",
        json={
            "files": [
                {"source": {"type": "local", "path": str(pdf_source)}},
                {"source": {"type": "local", "path": str(html_source)}},
            ],
            "output_formats": ["middle_json"],
        },
    )

    assert response.status_code == 202
    assert response.json()["tier"] == "standard"


def test_api_server_zip_is_self_contained_without_model_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """自包含 zip 落协议与素材，不再携带 model_output.json。"""
    parse_result = ParseResult(middle_json=_full_middle_json(PageInfo(page_idx=0)))

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return parse_result

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    file_store = FileStore(tmp_path / "api-files")
    payload = b"%PDF-1.7\n"
    input_file_id = _stored_input(file_store, payload)
    rec = api_server.ExecutionStore().create(
        _execution_request(file_store, input_file_id, payload, artifact_formats=["zip"]),
        file_store,
    )

    asyncio.run(api_server._run_execution(rec, file_store, image_analysis=True))

    assert rec.status == "completed", rec.error
    assert rec.output_files is not None
    zip_ref = rec.output_files.zip
    assert zip_ref is not None
    with zipfile.ZipFile(io.BytesIO(file_store.read_file_data(zip_ref.file_id))) as archive:
        entries = set(archive.namelist())
    assert {"markdown.md", "middle_json.json", "structured_content.json"} <= entries
    assert "model_output.json" not in entries


def test_api_server_zip_rejects_unsafe_image_sidecar_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """ZIP writer 的下游路径防护仍生效：不安全 sidecar 路径让该文件失败。"""

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        return ParseResult(middle_json=_middle_json_with_image_path("../escape.png"))

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    file_store = FileStore(tmp_path / "api-files")
    payload = b"%PDF-1.7\n"
    input_file_id = _stored_input(file_store, payload)
    rec = api_server.ExecutionStore().create(
        _execution_request(file_store, input_file_id, payload, artifact_formats=["zip"]),
        file_store,
    )

    asyncio.run(api_server._run_execution(rec, file_store, image_analysis=True))

    assert rec.status == "failed"
    assert rec.error is not None
    assert "Unsafe image sidecar path" in rec.error.message


def test_api_server_logs_traceback_when_job_file_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        raise RuntimeError("boom")

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    file_store = FileStore(tmp_path / "api-files")
    payload = b"%PDF-1.7\n"
    input_file_id = _stored_input(file_store, payload)
    rec = api_server.ExecutionStore().create(
        _execution_request(file_store, input_file_id, payload, artifact_formats=["middle_json"]),
        file_store,
    )
    mineru_logger = logging.getLogger("mineru")
    api_logger = logging.getLogger("mineru.parser.api_server")
    monkeypatch.setattr(mineru_logger, "disabled", False)
    monkeypatch.setattr(mineru_logger, "propagate", True)
    monkeypatch.setattr(api_logger, "disabled", False)
    monkeypatch.setattr(api_logger, "propagate", True)

    with caplog.at_level(logging.ERROR, logger="mineru.parser.api_server"):
        asyncio.run(api_server._run_execution(rec, file_store, image_analysis=True))

    assert rec.status == "failed"
    assert rec.error is not None
    assert rec.error.message == "boom"
    assert "Parse-server job file failed" in caplog.text
    assert f"job_id={rec.id}" in caplog.text
    assert "RuntimeError: boom" in caplog.text


def test_job_list_item_uses_file_count() -> None:
    item = JobListItem(job_id="job_1", status="queued", created_at="2026-06-10T00:00:00Z", file_count=2)

    assert item.model_dump() == {
        "job_id": "job_1",
        "status": "queued",
        "created_at": "2026-06-10T00:00:00Z",
        "file_count": 2,
    }


def test_parse_info_uses_parser_version_not_backend_version() -> None:
    parse = FileParseInfo(model_used="model-a", duration_ms=12, parser_version="3.2.1")
    assert parse.model_dump(exclude_none=True) == {
        "model_used": "model-a",
        "duration_ms": 12,
        "parser_version": "3.2.1",
    }

    with pytest.raises(ValidationError):
        FileParseInfo.model_validate({"backend_version": "3.2.1"})


@pytest.mark.parametrize("field", ["backend_version", "parser_version"])
def test_health_response_rejects_nonstandard_version_fields(field: str) -> None:
    with pytest.raises(ValidationError):
        HealthResponse.model_validate({"status": "ok", "version": "3.2.1", field: "3.2.1"})


def test_api_server_tier_selects_compatible_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    flash_app = create_app(upload_dir=str(tmp_path / "flash"), tiers=("flash",))
    basic_app = create_app(upload_dir=str(tmp_path / "basic"), tiers=("flash", "basic"))
    standard_app = create_app(upload_dir=str(tmp_path / "standard"), tiers=("flash", "basic", "standard"))

    assert flash_app.state.model_tier is None
    assert [tier["id"] for tier in flash_app.state.tiers] == ["flash"]
    assert flash_app.state.tier_runtime_options["flash"].effort == "flash"
    assert basic_app.state.model_tier == "basic"
    assert basic_app.state.effort == "medium"
    assert [tier["id"] for tier in basic_app.state.tiers] == ["flash", "basic"]
    assert standard_app.state.model_tier == "standard"
    assert standard_app.state.effort == "high"
    assert [tier["id"] for tier in standard_app.state.tiers] == ["flash", "basic", "standard"]


def test_api_server_defaults_to_hardware_recommendation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """省略 tiers= 时按启动校准集合发布；模型配置与逐档执行参数保持一致。"""
    from mineru.model.runtime import tier_recommendation

    _stub_api_server_dependency_preflight(monkeypatch)
    monkeypatch.setattr(tier_recommendation, "recommend_tiers", lambda **kwargs: SimpleNamespace(pdf_image_tiers=TIERS))
    app = create_app(upload_dir=str(tmp_path))

    assert app.state.model_tier == "standard"
    assert app.state.default_tier == "standard"
    assert [tier["id"] for tier in app.state.tiers] == ["flash", "basic", "standard", "advanced"]
    assert app.state.tier_runtime_options["flash"].effort == "flash"
    assert app.state.tier_runtime_options["basic"].effort == "medium"
    assert app.state.tier_runtime_options["standard"].effort == "high"
    assert app.state.tier_runtime_options["advanced"].effort == "xhigh"


def test_api_server_standard_no_flash_state_and_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验显式集合的档位状态；flash 开关已随 ADR-0017 移除，只由集合表达。"""
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path), tiers=("basic", "standard", "advanced"))

    assert app.state.model_tier == "standard"
    assert app.state.default_tier == "standard"
    assert not hasattr(app.state, "flash_enabled")
    assert [tier["id"] for tier in app.state.tiers] == ["basic", "standard", "advanced"]
    assert app.state.model_ids == ["Hybrid-Basic", "MinerU-HTML", "MinerU2.5-Pro-2605-1.2B"]
    assert app.state.tier_runtime_options["basic"].effort == "medium"
    assert app.state.tier_runtime_options["standard"].effort == "high"
    assert app.state.tier_runtime_options["advanced"].effort == "xhigh"


@pytest.mark.parametrize(
    ("tiers", "default"),
    [
        (("flash", "standard"), "standard"),
        (("standard",), "standard"),
        (("basic",), "basic"),
        (("flash",), "flash"),
        (("advanced",), "advanced"),
    ],
)
def test_api_server_explicit_capability_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tiers: tuple[Tier, ...],
    default: Tier | None,
) -> None:
    """精确集合独立控制能力发现、执行 runtime 与请求默认档位。"""
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path), tiers=tiers)
    assert tuple(tier_info["id"] for tier_info in app.state.tiers) == tiers
    assert tuple(app.state.tier_runtime_options) == tiers
    assert app.state.default_tier == default


def test_api_server_standard_http_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验 /v1/tiers 与 /v1/models 返回 Standard 上限展开后的全部能力。"""
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path), tiers=("flash", "basic", "standard"))

    with TestClient(app) as client:
        health_response = client.get("/v1/health")
        tiers_response = client.get("/v1/tiers")
        models_response = client.get("/v1/models")

    assert health_response.status_code == 200
    assert health_response.json()["status"] == "ok"
    assert "models" not in health_response.json()
    assert "parser_version" not in health_response.json()
    assert "runtime" not in health_response.json()
    assert tiers_response.status_code == 200
    assert [tier["id"] for tier in tiers_response.json()["data"]] == ["flash", "basic", "standard"]
    assert models_response.status_code == 200
    assert [model["id"] for model in models_response.json()["data"]] == [
        "MinerU-Flash",
        "Hybrid-Basic",
        "MinerU-HTML",
        "MinerU2.5-Pro-2605-1.2B",
    ]


def test_api_server_no_advanced_http_metadata_keeps_shared_models(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证能力接口隐藏 Advanced，同时保留 Standard 仍需使用的共享模型。"""
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(upload_dir=str(tmp_path), tiers=("flash", "basic", "standard"))

    with TestClient(app) as client:
        tiers_response = client.get("/v1/tiers")
        models_response = client.get("/v1/models")

    assert tiers_response.status_code == 200
    assert [tier["id"] for tier in tiers_response.json()["data"]] == ["flash", "basic", "standard"]
    assert models_response.status_code == 200
    assert [model["id"] for model in models_response.json()["data"]] == [
        "MinerU-Flash",
        "Hybrid-Basic",
        "MinerU-HTML",
        "MinerU2.5-Pro-2605-1.2B",
    ]


def test_api_server_model_preload_failure_keeps_health_diagnostics_and_rejects_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)

    def _fail_preload(tier: DeploymentTier, *, vlm_config: VlmConfig | None = None) -> api_server._ModelPreloadResult:
        """模拟包含 VLM 初始化在内的服务预加载失败。"""
        raise ValueError("CUDA is not available.")

    monkeypatch.setattr(api_server, "_preload_server_models", _fail_preload)
    app = create_app(upload_dir=str(tmp_path), tiers=("flash", "basic", "standard"), preload_models=True)

    with TestClient(app) as client:
        health_response = client.get("/v1/health")
        tiers_response = client.get("/v1/tiers")
        models_response = client.get("/v1/models")

    assert health_response.status_code == 503
    assert health_response.json()["error"]["code"] == "model_preload_device_unavailable"
    assert health_response.json()["error"]["message"] == "CUDA is not available."
    assert tiers_response.status_code == 503
    assert tiers_response.json()["error"]["code"] == "model_preload_device_unavailable"
    assert models_response.status_code == 503
    assert models_response.json()["error"]["code"] == "model_preload_device_unavailable"


def test_api_server_model_preload_is_opt_in_and_ignored_for_flash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    calls: list[str] = []

    def _preload(tier: DeploymentTier, *, vlm_config: VlmConfig | None = None) -> api_server._ModelPreloadResult:
        """记录预加载调用，兼容显式 VLM 配置传入。"""
        calls.append(tier)
        return api_server._ModelPreloadResult(tier=tier, engine="test")

    monkeypatch.setattr(api_server, "_preload_server_models", _preload)

    with TestClient(create_app(upload_dir=str(tmp_path / "lazy"), tiers=("flash", "basic"))) as lazy_client:
        assert lazy_client.get("/v1/health").status_code == 200
    with TestClient(
        create_app(upload_dir=str(tmp_path / "preload"), tiers=("flash", "basic"), preload_models=True)
    ) as preload_client:
        assert preload_client.get("/v1/health").status_code == 200
    with TestClient(create_app(upload_dir=str(tmp_path / "flash"), tiers=("flash",), preload_models=True)) as flash_client:
        assert flash_client.get("/v1/health").status_code == 200

    assert calls == ["basic"]


def test_api_server_standard_jobs_use_requested_tier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验 Standard server 把每个 job 请求的 tier 传给统一 parser。"""
    _stub_api_server_dependency_preflight(monkeypatch)
    calls: list[dict[str, object]] = []

    async def fake_parse_async(*args: object, **kwargs: object) -> ParseResult:
        """记录 API server 传给 parser 的 runtime 参数，并返回最小解析结果。"""
        calls.append(dict(kwargs))
        return ParseResult(middle_json=_full_middle_json(PageInfo(page_idx=0)))

    monkeypatch.setattr("mineru.parser.api_server.parse_async", fake_parse_async)
    file_store = FileStore(tmp_path / "api-files")
    payload = b"%PDF-1.7\n"
    input_file_id = _stored_input(file_store, payload)
    app = create_app(upload_dir=str(tmp_path / "api"), tiers=("flash", "basic", "standard"), allow_local_source=True)
    execution_store = api_server.ExecutionStore()

    async def run_request(tier: Tier | None) -> "api_server._ExecutionRecord":
        request = _execution_request(
            file_store,
            input_file_id,
            payload,
            tier=tier or app.state.default_tier,
            artifact_formats=["middle_json"],
        )
        rec = execution_store.create(request, file_store)
        await api_server._run_execution(rec, file_store, image_analysis=app.state.image_analysis)
        return rec

    default_response = asyncio.run(run_request(None))
    basic_response = asyncio.run(run_request("basic"))
    advanced_response = asyncio.run(run_request("standard"))

    assert default_response.request.tier == "standard"
    assert basic_response.request.tier == "basic"
    assert advanced_response.request.tier == "standard"
    assert [call["tier"] for call in calls] == ["standard", "basic", "standard"]


def test_api_server_basic_rejects_advanced_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验 Basic 能力上限不接受 Advanced 请求。"""
    _stub_api_server_dependency_preflight(monkeypatch)
    source = tmp_path / "demo.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    app = create_app(upload_dir=str(tmp_path / "api"), tiers=("flash", "basic"), allow_local_source=True)

    with TestClient(app) as client:
        response = client.post(
            "/v1/parse/jobs",
            json={
                "files": [{"source": {"type": "local", "path": str(source)}}],
                "tier": "advanced",
            },
        )

    assert response.status_code == 400
    assert "Tier 'advanced' not available in this server" in response.text


def test_api_server_no_advanced_rejects_advanced_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 Standard 上限不会只隐藏 Advanced 而仍允许执行。"""
    _stub_api_server_dependency_preflight(monkeypatch)
    source = tmp_path / "demo.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    app = create_app(
        upload_dir=str(tmp_path / "api"),
        tiers=("flash", "basic", "standard"),
        allow_local_source=True,
    )

    with TestClient(app) as client:
        response = client.post(
            "/v1/parse/jobs",
            json={
                "files": [{"source": {"type": "local", "path": str(source)}}],
                "tier": "advanced",
            },
        )

    assert response.status_code == 400
    assert "Tier 'advanced' not available in this server" in response.text


def test_api_server_no_flash_rejects_flash_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    source = tmp_path / "demo.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    app = create_app(
        upload_dir=str(tmp_path / "api"),
        tiers=("basic", "standard", "advanced"),
        allow_local_source=True,
    )

    response = TestClient(app).post(
        "/v1/parse/jobs",
        json={
            "files": [{"source": {"type": "local", "path": str(source)}}],
            "tier": "flash",
        },
    )

    assert response.status_code == 400
    assert "Tier 'flash' not available in this server" in response.text


def test_api_server_rejects_invalid_startup_tier_configuration(tmp_path: Path) -> None:
    """拒绝非法档位与非法集合形态。"""
    with pytest.raises(ValueError, match="Unsupported tier 'ultra'"):
        create_app(upload_dir=str(tmp_path / "invalid"), tiers=("ultra",))  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="non-empty collection"):
        create_app(upload_dir=str(tmp_path / "string"), tiers="standard")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="non-empty collection"):
        create_app(upload_dir=str(tmp_path / "empty"), tiers=())


def test_api_server_skips_dependency_preflight_for_flash(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fail_import_module(module_name: str) -> None:
        pytest.fail(f"Flash startup unexpectedly imported dependency module: {module_name}")

    monkeypatch.setattr(importlib, "import_module", fail_import_module)

    create_app(upload_dir=str(tmp_path), tiers=("flash",))


def test_api_server_preflights_basic_tier_dependencies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    imported_modules: list[str] = []

    def fake_import_module(module_name: str) -> object:
        imported_modules.append(module_name)
        return object()

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(api_server.get_config().model, "small_backend", "torch")
    monkeypatch.setattr(api_server.get_config().model.vlm, "engine", "llama-cpp")

    create_app(upload_dir=str(tmp_path), tiers=("flash", "basic"))

    assert imported_modules == [
        "onnxruntime",
        "torch",
        "torchvision",
        "transformers",
        "accelerate",
        "safetensors",
    ]


def test_api_server_preflights_standard_tier_dependencies_for_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    imported_modules: list[str] = []

    def fake_import_module(module_name: str) -> object:
        imported_modules.append(module_name)
        return object()

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(api_server.get_config().model, "small_backend", "torch")
    monkeypatch.setattr(api_server.get_config().model.vlm, "engine", "llama-cpp")

    create_app(upload_dir=str(tmp_path), tiers=("flash", "basic", "standard"))

    assert imported_modules == [
        "onnxruntime",
        "torch",
        "torchvision",
        "transformers",
        "accelerate",
        "safetensors",
        "mineru_llama_cpp",
    ]


def test_api_server_preflights_standard_tier_dependencies_skip_mlx_on_intel_macos(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    imported_modules: list[str] = []

    def fake_import_module(module_name: str) -> object:
        imported_modules.append(module_name)
        return object()

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(api_server.get_config().model, "small_backend", "torch")
    monkeypatch.setattr(api_server.get_config().model.vlm, "engine", "llama-cpp")

    create_app(upload_dir=str(tmp_path), tiers=("flash", "basic", "standard"))

    assert imported_modules == [
        "onnxruntime",
        "torch",
        "torchvision",
        "transformers",
        "accelerate",
        "safetensors",
        "mineru_llama_cpp",
    ]


def test_api_server_preflight_rejects_missing_tier_dependency(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake_import_module(module_name: str) -> object:
        if module_name == "torch":
            raise ModuleNotFoundError("No module named 'torch'")
        return object()

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(api_server.get_config().model, "small_backend", "torch")
    monkeypatch.setattr(parser_tier.importlib_metadata, "packages_distributions", lambda: {"mineru": ["mineru"]})

    with pytest.raises(api_server.ParseServerStartupError, match="tier 'basic'.*torch.*mineru\\[torch\\]"):
        create_app(upload_dir=str(tmp_path), tiers=("flash", "basic"))


def test_api_server_create_app_rejects_backend_and_effort_parameters(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="backend"):
        create_app(upload_dir=str(tmp_path / "backend"), backend="pipeline")  # type: ignore[call-arg]

    with pytest.raises(TypeError, match="effort"):
        create_app(upload_dir=str(tmp_path / "effort"), effort="high")  # type: ignore[call-arg]


def test_api_server_stores_parser_runtime_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_api_server_dependency_preflight(monkeypatch)
    app = create_app(
        upload_dir=str(tmp_path),
        tiers=("flash", "basic"),
        language="en",
        image_analysis=False,
    )

    assert app.state.language == "ch"
    assert not hasattr(app.state, "ocr_mode")
    assert app.state.effort == "medium"
    assert app.state.image_analysis is False
    assert not hasattr(app.state, _REMOVED_TABLE_ENABLE_PARAM)
    assert not hasattr(app.state, _REMOVED_FORMULA_ENABLE_PARAM)


def test_api_server_rejects_removed_ch_lite_language(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Language ch_lite not supported"):
        create_app(upload_dir=str(tmp_path), language="ch_lite")


def test_api_server_cli_exposes_parser_runtime_options() -> None:
    option_names = {name for param in main.params for name in param.opts}

    assert "--tier" in option_names
    assert "--backend" not in option_names
    assert "--language" in option_names
    assert "--ocr-mode" not in option_names
    assert "--allow-local-source" in option_names
    assert "--max-inline-bytes" in option_names
    assert "--allow-http-source" in option_names
    assert "--effort" not in option_names
    assert "--disable-image-analysis" in option_names
    assert "--preload-models" in option_names
    assert _REMOVED_DISABLE_TABLE_OPTION not in option_names
    assert _REMOVED_DISABLE_FORMULA_OPTION not in option_names
    assert _API_SERVER_LANGUAGES == (
        "ch",
        "ch_server",
        "korean",
        "ta",
        "te",
        "ka",
        "th",
        "el",
        "arabic",
        "east_slavic",
        "cyrillic",
        "devanagari",
    )


def test_api_server_cli_rejects_backend_and_effort_options() -> None:
    backend_result = runner.invoke(main, ["--backend", "hybrid-engine"])
    effort_result = runner.invoke(main, ["--effort", "high"])

    assert backend_result.exit_code != 0
    assert "No such option" in backend_result.output
    assert "--backend" in backend_result.output
    assert effort_result.exit_code != 0
    assert "No such option" in effort_result.output
    assert "--effort" in effort_result.output


def test_api_server_cli_defaults_to_hardware_recommendation(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI 省略 --tier 时使用启动推荐集合，默认请求档仍是 standard。"""
    seen: dict[str, object] = {}

    def _fake_run(server: Any) -> None:
        """记录无 --tier 启动后的默认 API server 能力，不启动真实服务。"""
        seen["tiers"] = [tier["id"] for tier in server.config.app.state.tiers]
        seen["default_tier"] = server.config.app.state.default_tier
        seen["effort_by_tier"] = {
            tier: runtime.effort for tier, runtime in server.config.app.state.tier_runtime_options.items()
        }

    monkeypatch.setattr("uvicorn.Server.run", _fake_run)

    result = runner.invoke(main, ["--host", "0.0.0.0", "--port", "15984"])

    assert result.exit_code == 0
    assert seen == {
        "tiers": ["flash", "basic", "standard", "advanced"],
        "default_tier": "standard",
        "effort_by_tier": {"flash": "flash", "basic": "medium", "standard": "high", "advanced": "xhigh"},
    }


def test_api_server_cli_accepts_advanced_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Advanced 上限包含全部 PDF/图片档位。"""
    seen: dict[str, object] = {}

    def _fake_run(server: Any) -> None:
        """记录显式质量档位集合及其默认请求档位。"""
        seen["tiers"] = [tier["id"] for tier in server.config.app.state.tiers]
        seen["default_tier"] = server.config.app.state.default_tier
        seen["effort_by_tier"] = {
            tier: runtime.effort for tier, runtime in server.config.app.state.tier_runtime_options.items()
        }

    monkeypatch.setattr("uvicorn.Server.run", _fake_run)

    result = runner.invoke(main, ["--tier", "advanced", "--host", "0.0.0.0", "--port", "15984"])

    assert result.exit_code == 0
    assert seen == {
        "tiers": ["flash", "basic", "standard", "advanced"],
        "default_tier": "standard",
        "effort_by_tier": {"flash": "flash", "basic": "medium", "standard": "high", "advanced": "xhigh"},
    }


def test_api_server_cli_accepts_standard_ceiling_without_advanced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Standard 上限不再隐含 Advanced，能力发布与执行 runtime 同时收窄。"""
    seen: dict[str, object] = {}

    def _fake_run(server: Any) -> None:
        """记录 Standard 上限启动后的能力，不启动真实服务。"""
        seen["tiers"] = [tier["id"] for tier in server.config.app.state.tiers]
        seen["default_tier"] = server.config.app.state.default_tier
        seen["effort_by_tier"] = {
            tier: runtime.effort for tier, runtime in server.config.app.state.tier_runtime_options.items()
        }

    monkeypatch.setattr("uvicorn.Server.run", _fake_run)

    result = runner.invoke(main, ["--tier", "standard", "--host", "0.0.0.0", "--port", "15984"])

    assert result.exit_code == 0
    assert seen == {
        "tiers": ["flash", "basic", "standard"],
        "default_tier": "standard",
        "effort_by_tier": {"flash": "flash", "basic": "medium", "standard": "high"},
    }


def test_api_server_cli_enables_model_preload(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, bool] = {}

    def _fake_run(server: Any) -> None:
        seen["preload_models"] = server.config.app.state.preload_models

    monkeypatch.setattr("uvicorn.Server.run", _fake_run)

    result = runner.invoke(main, ["--tier", "basic", "--preload-models"])

    assert result.exit_code == 0
    assert seen == {"preload_models": True}


def test_api_server_cli_rejects_invalid_tier_names() -> None:
    result = runner.invoke(main, ["--tier", "ultra"])

    assert result.exit_code != 0
    assert "Invalid value for '--tier'" in result.output


def test_api_server_cli_rejects_removed_disable_options() -> None:
    """已移除的 --no-flash / --no-advanced 均被 CLI 拒绝，不静默忽略。"""
    for option in ("--no-flash", "--no-advanced"):
        result = runner.invoke(main, ["--tier", "flash", option])

        assert result.exit_code != 0
        assert "No such option" in result.output


def test_api_server_cli_normalizes_hidden_language_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def _fake_run(server: Any) -> None:
        """记录 Click CLI 创建出的应用语言配置，避免测试启动真实服务。"""
        seen["language"] = server.config.app.state.language

    monkeypatch.setattr("uvicorn.Server.run", _fake_run)

    result = runner.invoke(main, ["--language", "latin", "--host", "0.0.0.0", "--port", "15982"])

    assert result.exit_code == 0
    assert seen == {"language": "ch"}


def test_api_server_cli_rejects_removed_ch_lite_language() -> None:
    result = runner.invoke(main, ["--language", "ch_lite"])

    assert result.exit_code != 0
    assert "Language ch_lite not supported" in result.output


def test_api_server_cli_help_exposes_tier_only_runtime_selection() -> None:
    result = runner.invoke(main, ["--help"])
    normalized_output = result.output.replace("-\n                                  ", "-")

    assert result.exit_code == 0
    assert "--tier" in normalized_output
    assert "flash" in normalized_output
    assert "basic" in normalized_output
    assert "standard" in normalized_output
    assert "advanced" in normalized_output
    assert "--no-advanced" not in normalized_output
    assert "--no-flash" not in normalized_output
    assert "--backend" not in normalized_output
    assert "--effort" not in normalized_output
    assert "hybrid-engine" not in normalized_output
    assert "pipeline" not in normalized_output
    assert "vlm-engine" not in normalized_output
    assert "vlm-http-client" not in normalized_output
    assert "hybrid-auto-engine" not in normalized_output
    assert "vlm-auto-engine" not in normalized_output


def test_api_server_public_exports_are_runtime_entrypoints_only() -> None:
    assert set(api_server.__all__) == {"create_app", "main"}
