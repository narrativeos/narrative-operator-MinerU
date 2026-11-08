"""Unit tests must not benchmark real GPUs or persist choices in the developer's config."""

from __future__ import annotations

import os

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
# doclib 那一组已在 D-14 S1 接线后整组恢复（见下方 SYNC_DEFERRED_SKIPS 的说明）。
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
    "test_parse_result_assets.py",
    "test_parser_api_contract.py",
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
    "test_vlm_app_and_parser_snapshot_configuration.py",
]

# 门禁给出的 8 条失败身份，逐条读过断言（旧结论建立在只数一个文件的漏测之上，作废）：
#
# 【fork 立场，保持不修】5 条
#   test_task_api:234 ×2 —— 上游断言 GET /v1/parse/jobs/{task_id} 404，该面在上游已删。
#   test_task_api:1151  —— 上游断言 GET /v1/files 404，全局枚举在上游已删。
#   test_split_responses:79 —— 404 对 405，同一族「上游删了这条路由」。
#   test_split_responses:141、test_openapi_separates_operation_schemas ——
#     OpenAPI 里 DELETE /v1/files 的存在性。
#   依据 D1-a：jobs 面作为长期只读投影保留。为绿删表面正好违背已定立场。
#
# 【已修】test_task_http::test_router_keeps_tls_proxy_headers_on_the_public_hop_only
#   根因不在 router，在 api-server：结果下载入口不支持 Range，`Range: bytes=0-31` 得到 200
#   而不是 206。改成解析单段 Range（206 + Content-Range + 只发这一段，越界回 416），
#   非 Range 请求仍是整份流式。router 侧本来就转发 Range（proxy.py 只滤 hop-by-hop 头）。
#   注意这是我上一轮把下载改流式时**留下的缺口**——流式和 Range 是一件事的两半，
#   只做一半等于把断点续传悄悄删了。测试抓的就是这个。
#
# 【已修】test_task_http::test_hash_preflight_sends_only_missing_file_bytes[router]
#   worker 的 401 经 Router 变 502。根因是错误体形状：Router 的 Tasks 转发口用上游 Tasks 的
#   strict 错误模型（无 type、extra=forbid）校验 worker 错误体，多一个 type 就整条判成
#   invalid_upstream_response，状态码也从 401 掉进 502 分支。改成「只有 jobs 面保留 type」的
#   反向判定；/v1/usage 不算 jobs 面——它同时是 Router 的能力预检端点，形状只能取上游那个。
#
# 【待查】1 条
#   test_task_api::test_tasks_only_routes_and_health[api] —— 上游要求 OpenAPI 里没有
#   /v1/uploads* 与 /v1/parse/jobs*；两者都是 fork 自引用的公共面（api_server.py:949 把
#   /v1/uploads URL 发给客户端），删除属公共 API 删除，按立场保留。
#
PARITY_PROBE_ENV = "MINERU_PARITY_PROBE"

# 上游 Tasks 面的延后文件：门禁按这些文件统计失败位置。
PARITY_PROBE_MODULES: tuple[str, ...] = (
    "test_task_api",
    "test_task_file_states",
    "test_task_http",
    "test_task_outputs",
    "test_task_response_contract",
    "test_task_split_responses",
)

SYNC_DEFERRED_SKIPS: dict[str, list[str]] = {
    # ADR-0039 D5：理由必须具体。P1 之后实测复核（2026-07-29）——test_task_api /
    # test_task_outputs / test_task_http / test_task_response_contract /
    # test_task_split_responses / test_task_file_states 解除跳过 = 217 passed /
    # 111 failed，fork 移植的内核尚未与上游 Tasks 面行为等价，理由**未过期**；
    # test_v1_router 与 router 系列已复核转绿并移出本表。
    #
    # P3（上游 tier 协商 + 启动校准 + 请求级 OCR 语言）落地后再复核：test_task_tiers /
    # test_native_server_contract / test_parser_api_status / test_tier_recommendation /
    # test_vlm_remote / test_parser_api_ocr 解跳过实测全绿，已整组移出本表。仍红的三个：
    # test_hardware_info 7 条 —— `mineru-kit hardware ... --help` 把 fastapi / mineru.parser
    #   拖进来了，重依赖没有按需惰性；
    # test_hardware_recommendation 1 条 —— standard 上限是否含 advanced：fork 按 ADR-0024
    #   含，上游不含，这是立场差异不是接线；
    # test_server_tiers —— 65 条里 16 红，且**会挂在真实 ONNX 设备选型上**（单跑 600s 不
    #   退出）。它假设 create_app 不碰设备；启用前要先给它隔离设备选型的 fixture。
    # test_api_model_ownership 里还剩一条文件内 skip：它要的是跳应用的 native
    # 会话归属（ADR-0039 D2），不是档位协商。
    #
    # 第五轮之后剩 7 处，按**失败行号集合**跟踪（按总数比会因 xdist 参数化分布不
    # 同而造出假回归）：
    #   234×2 / 1166 —— fork 立场：上游删了 GET /v1/parse/jobs/{id} 与全局 /v1/files，
    #                    fork 按 D1-a 长期保留 jobs 只读投影。这类差异要保留。
    #   454×2 —— 已修：下载入口改流式。FileStore.iter_file_data / iter_blob 按块读受管
    #            blob，read_file_data 保留给确需整份字节的调用方（它也被测试当作
    #            「不许整份进内存」的哨兵）。守卫测试转绿。
    #   551 —— limits 的 max_file_size_bytes / max_pages_per_file：上游报 None，fork 报
    #            209715200 / 1000。不是写法差异——fork 默认就在执行这两个上限。跟上游
    #            等于改默认行为，属产品决定，不应当作「对齐」顺手做掉。
    #   790 —— URL 源在直接部署上应提交时就 400，fork 返 202 后运行期才失败。
    #            两个机制已排除：ApiTaskBackend.validate 确实调了 _validate_source_policy
    #            （三个 kwarg 都传），fixture 也没开关（第 793 行那个 True 是 router 分支的
    #            worker.state）。剩下的解释：validate 抛的错误被 TaskStore.create 当
    #            已修，根因是类型而不是流程：_validate_source_policy 只认 jobs 面的 UrlSource，
    #            而 Tasks 面带的是内核自己的 _UrlSource。三个 isinstance 全部落空 → 校验在
    #            Tasks 路径上是**静默 no-op**，提交照样 202，执行期才由内核拒绝。前几轮把
    #            「谁接住了错误」查了三遍都没查出来，因为根本没有错误被抛出。
    #            教训：三个 isinstance 串起来的函数，只要传入方换了模型就会整段失效，
    #            而且不报错。这类分支要按**模型**而不是按字段名核。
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
    # test_parser_api_contract 另有一条具体阻塞：文件里有一处运行时 import
    # api_client._parse_result_from_job，该私有辅助在上游 7f250e23（Tasks 成为唯一异步
    # 解析 API）里已删除。启用该文件前要把这条测试改写 Tasks 路径，不是加回兼容别名。
    "ADR-0039 延后项：api-server 采用上游 Tasks / tier 协商 / 启动校准结构": [
        "test_api_server_logging",
        "test_api_offline_docs",
        "test_file_parse",
        "test_hardware_info",
        "test_hardware_recommendation",
        "test_parse_result_assets",
        "test_parser_api_contract",
        "test_pdf_page_id",
        "test_resource_retention",
        "test_server_tiers",
        "test_task_api",
        "test_task_file_states",
        "test_task_http",
        "test_task_outputs",
        "test_task_response_contract",
        "test_task_split_responses",
    ],
    # ADR-0039 D2 / D-14 的 doclib 拆分已接线（入口与日志签名、每应用一个健康对象、
    # 入库/队列/执行平级组装、ParseWorkerPool 按两个服务构造），那 8 个模块实测
    # 78 passed，已整组移出本表。D-14 未完的部分（parse_svc 自持 QueueStore、
    # mineru/queue 退化为可选后端）不再由跳过表承载，见 docs/next/backlog.md 的 D-14
    # 与 docs/next/upstream-behavior-review.md 的 D-14 一节。
    "ADR-0039 延后项：webui 采用上游 Gradio 命令与托管参数结构": [
        "test_kit_gradio",
    ],
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """按 ADR-0039 的延后清单给相关测试打上 skip，保留可 grep 的理由。"""
    reasons = {module: reason for reason, modules in SYNC_DEFERRED_SKIPS.items() for module in modules}
    # 上游对齐门禁（scripts/ci/check_tasks_parity.py）用这个开关把 Tasks 面的延后文件
    # **放开来跑**，然后按「失败位置集合」与基线比对。跳过表是给人看的长期状态，
    # 门禁要的是每次都能重新数一遍——靠人临时删表项去核对，就是这几轮里出过错的做法。
    probing = os.environ.get(PARITY_PROBE_ENV) == "1"
    for item in items:
        module_module = getattr(item, "module", None)
        if module_module is None:
            continue
        module = module_module.__name__.rsplit(".", 1)[-1]
        if probing and module in PARITY_PROBE_MODULES:
            continue
        reason = reasons.get(module)
        if reason is not None:
            item.add_marker(pytest.mark.skip(reason=reason))
