"""Unit tests must not benchmark real GPUs or persist choices in the developer's config."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def isolate_onnx_device_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离进程设备快照和 ONNX 偏好，策略测试显式注入独立配置与探测替身。"""
    from mineru.config import get_config
    from mineru.model.runtime import device_state

    monkeypatch.setattr(get_config().model, "onnx_device", "cpu")
    monkeypatch.setattr(device_state, "_states", {})


# 收敛复核开关：把上面两张延后清单**整体放开来跑**，用来回答「这条延后理由今天还成立吗」。
# MINERU_PARITY_PROBE 只放开 Tasks 面并按失败位置比对基线；这个开关是给人做逐条收口用的，
# 不参与常规套件。跳过表是长期状态，长期状态必须能被重新数一遍，否则差异会在没人看的时候
# 自己长大——这几轮里出过的错就是这么来的。
SYNC_PROBE_ENV = "MINERU_SYNC_PROBE"
SYNC_PROBE = os.environ.get(SYNC_PROBE_ENV) == "1"

# ADR-0039 记录本轮上游同步的两处延后：api-server 的 Tasks/tier/启动校准结构，以及
# doclib 的 ingest/queue/execution 拆分。下列模块断言的是尚未接入的上游结构，在收口
# 轮之前按模块跳过，避免把“有意延后”误读成“回归”。收口时删除本表并逐模块恢复。
# doclib 那一组已在 D-14 S1 接线后整组恢复（见下方 SYNC_DEFERRED_SKIPS 的说明）。
# ADR-0039：这些模块在导入期就依赖尚未接入的上游 Tasks / api-server 内部符号，
# 因此整文件忽略（等价于按模块跳过）。收口轮接入上游结构后删除本列表。
_COLLECT_IGNORE = [
    # 2026-11-12 复核。先记方法上的教训：**「单文件放开来跑绿」不等于「可以移出跳过表」**。
    # 第一轮用 MINERU_SYNC_PROBE 把这些文件单文件跑，144 passed / 2 failed，于是把表从 22 项
    # 缩到 7 项；再用完整套件（-n 8）与 HEAD 逐测试身份对照，结果是**多 75 条红、0 条转绿**。
    # 现在按完整套件的结果定表，判据是「完整套件里不新增红」，不是「单独跑绿」。
    #
    # 已移出且完整套件对照确认不新增红：test_api_error_contract、test_async_job_lifecycle、
    # test_flash_csv/epub/html/ofd、test_gradio_task_cancellation、test_kit_gradio_image_names、
    # test_task_file_states、test_task_outputs、test_task_response_contract。
    #
    # 剩下的分四类，理由必须分开写，不能混成一句「延后」：
    #
    # 立场（D1-a：jobs 轮询路由与全局 /v1/files 的存在性，见 ADR-0041）：
    #   test_task_api           — 4 条「上游要求这些路由 404」的计数断言；
    #   test_task_split_responses — OpenAPI 里 DELETE /v1/files 的存在性 2 条。
    #
    # 环境（与差异无关）——**2026-11-12 已解决**：本 venv 的 DocVortex 原生扩展此前缺失，
    # 现已按 fork 的 DocVortex checkout（`origin narrativeos/DocVortex`，`cb384b5`＝merge
    # upstream 0.6.21 ＋ block_id rebase）用 cargo 构建并装进 editable 源码树，
    # `PROTOCOL_VERSION` 45 与 Python 侧一致。`test_file_parse_http`／`test_flash_odf`／
    # `test_task_tiers` 随即实测 101 passed，前两项因此移出本表；`test_task_http` 的真实文档／
    # URL／大页数用例同时转绿，门禁回到 failing 6 / passing 237 无 drift。构建配方见
    # docs/next/upstream-behavior-review.md 的「开发环境基线」。
    #
    # 真实差异：
    #   test_engine_dead_lifecycle — 2 条：engine 失败时上游要求 503/engine_dead，fork 发
    #                               200/model_preload_failed；
    #   test_task_http             — 2 条：fork 的 WebUI 状态面板结构（D-15）。原先同列的
    #                               真实文档／URL／大页数用例是环境红，已随原生扩展修复转绿；
    #   test_parser_api_contract   — 文件里有一处运行时 import
    #                               api_client._parse_result_from_job，该私有辅助在上游
    #                               7f250e23 已删除，启用前要改写这条测试走 Tasks 路径，
    #                               不是加回兼容别名。
    #
    # 测试隔离缺失（**单文件跑绿，完整套件 -n 8 跑红**，2026-11-12 用 HEAD 与改动后各跑一遍
    # 全套按测试身份对照得出）：这三项依赖进程级的一次性状态（设备快照 / 日志与配置快照 /
    # 资源保留计时），并行套件里邻居测试会先改到它们。移出本表前必须先在完整套件里绿。
    "test_parse_result_assets.py",
    "test_pdf_page_id.py",
    "test_resource_retention.py",
    "test_engine_dead_lifecycle.py",
    "test_parser_api_contract.py",
    "test_task_api.py",
    "test_task_http.py",
    "test_task_split_responses.py",
]

# 复核开关打开时整表失效：这些文件全部照常收集，理由是否过期由实测回答，不由表格回答。
collect_ignore = [] if SYNC_PROBE else _COLLECT_IGNORE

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
    # 2026-11-12 复核。判据是**完整套件（-n 8）里不新增红**，不是单文件跑绿——第一轮只按单文件
    # 结果把这一组从 16 项缩到 5 项，完整套件对照多出 75 条红，已按实测把 4 项放回。
    # 移出且完整套件对照确认不新增红：test_file_parse、test_hardware_info、
    # test_parse_result_assets、test_pdf_page_id、test_resource_retention、test_task_file_states、
    # test_task_outputs、test_task_response_contract。
    # test_hardware_info 那 7 条是真红，根因是入口惰性缺失：mineru.kit.commands 的包 __init__
    # 一律 eager import 全部命令模块，于是 mineru-kit --help 也把 fastapi / httpx /
    # mineru.parser 拖进进程。现在按显式映射惰性加载，帮助与版本路径不再触发重依赖。
    #
    # test_api_server_logging / test_api_offline_docs / test_hardware_recommendation 是
    # **测试隔离缺失**：单文件跑全绿，完整套件 -n 8 跑红 21 / 2 / 1 条。它们读的是进程级的一次
    # 性状态（loguru 与配置快照、静态资源与代理路径的装配、设备与推荐的缓存），并行套件里会被
    # 邻居测试先改到。修法是给这些测试显式隔离 fixture，不是把它们永久留在表里——见
    # docs/next/backlog.md。
    "ADR-0039 延后项：api-server 采用上游 Tasks / tier 协商 / 启动校准结构": [
        "test_api_offline_docs",
        "test_api_server_logging",
        "test_hardware_recommendation",
        "test_parser_api_contract",
        "test_server_tiers",
        "test_task_api",
        "test_task_http",
        "test_task_split_responses",
    ],
    # ADR-0039 D2 / D-14 的 doclib 拆分已接线（入口与日志签名、每应用一个健康对象、
    # 入库/队列/执行平级组装、ParseWorkerPool 按两个服务构造），那 8 个模块实测
    # 78 passed，已整组移出本表。D-14 未完的部分（parse_svc 自持 QueueStore、
    # mineru/queue 退化为可选后端）不再由跳过表承载，见 docs/next/backlog.md 的 D-14
    # 与 docs/next/upstream-behavior-review.md 的 D-14 一节。
    #
    # 「webui 采用上游 Gradio 命令与托管参数结构」这一组（test_kit_gradio）已整组移出。
    # D-28 实测修复（2026-11-12）：`launch_webui` 曾向 `launch_gradio` 转发三个它不接受的
    # 关键字（api_server_tier／api_server_language／latex_delimiters_type），真实启动必然
    # TypeError；命令门面还留着 `--api-server-tier` 别名并按 SERVER_TIERS 校验，于是
    # `--tier auto` 被拒。三处都按 fork 自己已发布的规范改回：只留 `--tier`、默认 auto、
    # 按 ServerStartupTier（含 auto）校验、以 `tier=` 转发；两个没有任何消费者的 CLI 选项
    # （`--api-server-language`／`--latex-delimiters-type`）删除。测试侧同时删掉
    # test_kit_commands.py 里的 ADR-0039 webui 跳过 helper（145 passed / 0 skipped），并新增
    # tests/unittest/test_kit_webui_forwarding.py 用 AST 静态钉住转发关键字 ⊆ launch_gradio
    # 参数集——当初 mock 掩盖了签名漂移，静态比对不再依赖 mock。
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """按 ADR-0039 的延后清单给相关测试打上 skip，保留可 grep 的理由。"""
    reasons = {module: reason for reason, modules in SYNC_DEFERRED_SKIPS.items() for module in modules}
    # 上游对齐门禁（scripts/ci/check_tasks_parity.py）用这个开关把 Tasks 面的延后文件
    # **放开来跑**，然后按「失败位置集合」与基线比对。跳过表是给人看的长期状态，
    # 门禁要的是每次都能重新数一遍——靠人临时删表项去核对，就是这几轮里出过错的做法。
    probing = os.environ.get(PARITY_PROBE_ENV) == "1" or SYNC_PROBE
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


@pytest.fixture(scope="session", autouse=True)
def _wide_terminal_for_cli_output() -> Iterator[None]:
    """把测试环境的终端宽度钉宽，让 CLI 帮助断言与终端大小无关。

    这类断言按**可见文本**匹配选项名（`"--max-pages" in unstyle(output)`），而 rich 会在
    窄终端把选项名折行——同一个断言在 80 列终端红、在宽终端绿，红的是终端宽度而不是代码。
    真实终端里选项始终完整存在，所以宽度属于环境，这里显式钉住并在使用后还原。
    """
    previous = os.environ.get("COLUMNS")
    os.environ["COLUMNS"] = "200"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("COLUMNS", None)
        else:
            os.environ["COLUMNS"] = previous
