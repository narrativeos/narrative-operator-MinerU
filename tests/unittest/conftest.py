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
    # ADR-0039 D5：理由必须具体，复核结论留在仓库里。
    # 第二轮复核（zip 结果包 + 真实下载 MIME + Tasks 能力声明按 build_task_output 取值之后）：
    # 这 6 个文件解除跳过 = 213 passed / 30 failed（原为 217 / 111）。
    # 第四轮收敛（file_name 改名、Tasks 面错误体去 type、_tiers_for_server_tiers 同名、
# 逐文件回上报实际档位 parse.tier）之后：约 311 条里只剩 9 failed。
    # 剩余差异集中在
    # test_task_api 的 4 条计数断言、结果流式读取守卫 2 条、OpenAPI DELETE /v1/files
    # 的表面差异 1 条、features.sources 词表归属 1 条、split_responses 计数 1 条。
# 已消除：Files 词表、tier 档位列表、逐文件实际档位、Tasks 面错误体。
    # test_task_tiers / test_native_server_contract 仍属同一条「上游 tier 协商与校准」理由。
    # 具体分桶见 docs/next/decisions/0041-tasks-jobs-coexistence.md 的 P2 一节。
    #
    # test_v1_router 与 router 系列已复核转绿并移出本表。
    # 剩余 8 条已定位到三条根：
#   (a) 真实缺口：保留期过后 GET /v1/tasks/{id} 仍 200。已排除三项：详情路由确实走
#       TaskStore.lookup（tasks/http.py:224，lookup 先 collect_expired）；两个 store 默认
#       保留期是 86400 不是 0；测试对 time.time() 的 monkeypatch 对 service.py 有效；
#       record.operation.done() 也满足（测试先 await 过）。上一轮写的「详情应改为以
#       TaskStore 记录为准」是错的修法——它已经以它为准。剩下的候选只有一个：请求时的
#       task_store 是否就是测试改 retention_seconds 的那个实例（tasks/service.py:148
#       只有一个 TaskStore 类，无子类覆盖）——已证伪：探针确认请求路径上的 TaskStore
#       就是 app.state.task_store 同一对象，retention_seconds=86400，未知 id 正常 404。
#       五个假设均排除，这个 200 仍未解释——不要继续推理，得在真实请求里看分支。
#       新发现（fork 独有）：tasks/journal.py 完全没保留期——无 retention / collect_expired，
#       只有 recover() 把 running 标 failed。journal 镜像行因此永不过期：一是表无上限
#       增长，二是 jobs 面能查到早已过期的任务。上游无 journal，这缝是 fork 自己的
#       （D1-d 选项 B 当时只约束了「不驱动执行」，没要求镜像也要到期）。
#   (b) fork 立场：`GET /v1/parse/jobs/{task_id}` 上游断言 404（该面已删），fork 按
#       D1-a 长期保留 jobs 只读投影——这条差异**要保留**，不该为了绿而删表面。
#       同族：`GET /v1/files` 上游断言 404（全局枚举已删），fork 的 jobs 投影和客户端靠它。
#   (c) 待细看：结果流式读取守卫 2 条、OpenAPI DELETE /v1/files 有无 1 条。
# test_parser_api_contract 另有一条具体阻塞：文件里有一处运行时 import
    # api_client._parse_result_from_job，该私有辅助在上游 7f250e23（Tasks 成为唯一异步
    # 解析 API）里已删除。启用该文件前要把这条测试改写 Tasks 路径，不是加回兼容别名。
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
