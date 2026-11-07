"""Unit tests must not benchmark real GPUs or persist choices in the developer's config."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_onnx_device_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Individual policy tests explicitly override this CPU default with isolated files."""
    from mineru.config import get_config
    from mineru.model.runtime import onnx_device

    monkeypatch.setattr(get_config().model, "onnx_device", "cpu")
    monkeypatch.setattr(onnx_device, "_selections", {})


# ADR-0039 记录本轮上游同步的两处延后：api-server 的 Tasks/tier/启动校准结构，以及
# doclib 的 ingest/queue/execution 拆分。下列模块断言的是尚未接入的上游结构，在收口
# 轮之前按模块跳过，避免把“有意延后”误读成“回归”。收口时删除本表并逐模块恢复。
# ADR-0039：这些模块在导入期就依赖尚未接入的上游 Tasks / api-server 内部符号，
# 因此整文件忽略（等价于按模块跳过）。收口轮接入上游结构后删除本列表。
collect_ignore = [
    "test_api_error_contract.py",
    "test_async_job_lifecycle.py",
    "test_engine_dead_lifecycle.py",
    "test_file_parse_http.py",
    "test_flash_csv.py",
    "test_flash_epub.py",
    "test_flash_html.py",
    "test_flash_odf.py",
    "test_flash_ofd.py",
    "test_gradio_task_cancellation.py",
    "test_kit_gradio_image_names.py",
    "test_native_server_contract.py",
    "test_parse_result_assets.py",
    "test_parser_api_contract.py",
    "test_parser_api_status.py",
    "test_pdf_page_id.py",
    "test_resource_retention.py",
    # P2：create_app(tiers=..., retention_seconds=...) 已被 fork 接受；Router 的
    # /v1/health 现在聚合 task_sources，级联后不再把自己降成「无上传通道」（原 503）。
    # test_router_admin / test_router_cascade 已移出跳过表。
    "test_task_api.py",
    "test_task_file_states.py",
    "test_task_http.py",
    "test_task_outputs.py",
    "test_task_response_contract.py",
    "test_task_split_responses.py",
    "test_task_tiers.py",
    "test_vlm_app_and_parser_snapshot_configuration.py",
]

SYNC_DEFERRED_SKIPS: dict[str, list[str]] = {
    # ADR-0039 D5：理由必须具体。P1 之后实测复核（2026-07-29）——
    # test_task_api / test_task_outputs / test_task_tiers / test_task_http /
    # test_task_response_contract / test_task_split_responses / test_task_file_states
    # 解除跳过 = 217 passed / 111 failed，fork 移植的内核尚未与上游 Tasks 面行为等价，
    # 理由**未过期**；test_v1_router 与 router 系列已复核转绿并移出本表。
    "ADR-0039 延后项：api-server 采用上游 Tasks / tier 协商 / 启动校准结构": [
        "test_api_server_logging",
        "test_api_offline_docs",
        "test_file_parse",
        "test_hardware_info",
        "test_hardware_recommendation",
        "test_native_server_contract",
        "test_parse_result_assets",
        "test_parser_api_contract",
        "test_parser_api_ocr",
        "test_parser_api_status",
        "test_pdf_page_id",
        "test_resource_retention",
        "test_server_tiers",
        "test_task_api",
        "test_task_file_states",
        "test_task_http",
        "test_task_outputs",
        "test_task_response_contract",
        "test_task_split_responses",
        "test_task_tiers",
        "test_tier_recommendation",
        "test_vlm_remote",
    ],
    "ADR-0039 延后项：doclib 采用上游 ingest / queue / execution 拆分": [
        "test_doclib_app_startup",
        "test_doclib_background_workers",
        "test_doclib_ingest_service",
        "test_doclib_instance_dependencies",
        "test_doclib_instance_lock",
        "test_doclib_interface_contract",
        "test_doclib_lifespan",
        "test_doclib_parse_services",
    ],
    "ADR-0039 延后项：webui 采用上游 Gradio 命令与托管参数结构": [
        "test_kit_gradio",
    ],
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """按 ADR-0039 的延后清单给相关测试打上 skip，保留可 grep 的理由。"""
    reasons = {module: reason for reason, modules in SYNC_DEFERRED_SKIPS.items() for module in modules}
    for item in items:
        module_module = getattr(item, "module", None)
        if module_module is None:
            continue
        module = module_module.__name__.rsplit(".", 1)[-1]
        reason = reasons.get(module)
        if reason is not None:
            item.add_marker(pytest.mark.skip(reason=reason))
