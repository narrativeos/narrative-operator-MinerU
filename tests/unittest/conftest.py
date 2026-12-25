"""Unit tests must not benchmark real GPUs or persist choices in the developer's config."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


def pytest_configure(config: pytest.Config) -> None:
    """在收集模块及缓存配置之前，为每个并行进程隔离 MinerU 和 Gradio 的默认目录。"""
    if worker := os.environ.get("PYTEST_XDIST_WORKER"):
        temp = tempfile.TemporaryDirectory(prefix=f"mineru-{worker}-", ignore_cleanup_errors=True)
        config.add_cleanup(temp.cleanup)
        patch = pytest.MonkeyPatch()
        config.add_cleanup(patch.undo)
        patch.setenv("MINERU_HOME", str(Path(temp.name) / ".mineru"))
        patch.setenv("GRADIO_TEMP_DIR", str(Path(temp.name) / "gradio"))


@pytest.fixture
def direct_worker_concurrency() -> int:
    """真实 HTTP 服务默认使用一个直连 API 执行槽，容量测试按用例覆盖。"""
    return 1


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
    # 立场（D1-a：jobs 轮询路由与全局 /v1/files 的存在性，见 ADR-0041）——**2026-11-12 已按立场
    # 写进断言并移出两张表**：test_task_api 4 条、test_task_split_responses 2 条原先只写了上游
    # 形状（要求这些路由 404／405、OpenAPI 里没有 DELETE /v1/files）。fork 的立场是 api-server 保留
    # 投影面、Router 面不暴露，因此断言按 `test_transport` 分侧：api-server 断投影存在且与 Tasks
    # 状态一致，Router 断与上游同形。立场本身没变，变的是它终于被写成了断言而不是红。
    #
    # 环境（与差异无关）——**2026-11-12 已解决**：本 venv 的 DocVortex 原生扩展此前缺失，
    # 现已按 fork 的 DocVortex checkout（`origin narrativeos/DocVortex`，`cb384b5`＝merge
    # upstream 0.6.21 ＋ block_id rebase）用 cargo 构建并装进 editable 源码树，
    # `PROTOCOL_VERSION` 45 与 Python 侧一致。`test_file_parse_http`／`test_flash_odf`／
    # `test_task_tiers` 随即实测 101 passed，前两项因此移出本表；`test_task_http` 的真实文档／
    # URL／大页数用例同时转绿，门禁回到 failing 6 / passing 237 无 drift。构建配方见
    # docs/next/upstream-behavior-review.md 的「开发环境基线」。
    # 同一类问题当天又犯了一次：pyproject 声明了 `fastapi-offline>=1.7.7,<2` 而 venv 里没装，
    # 于是 test_api_offline_docs 的文档资源断言整片红，被读成「fork 没实现离线文档」。
    # **声明的依赖没装 = 环境红，不是差异**；先查 `importlib.util.find_spec` 再下结论。
    #
    # 真实差异：
    #   test_engine_dead_lifecycle — 2 条：engine 失败时上游要求 503/engine_dead，fork 发
    #                               200/model_preload_failed。
    #
    # test_parser_api_contract 已实测收口（2026-11-12，115 passed）：整份按 fork 当前契约重写，
    # 不是补兼容别名——Jobs 侧改走 ExecutionStore / _run_execution（JobStore 与 _run_job 在
    # D-13 P1 已退役），client 侧改走 _parse_result_from_zip_bytes / MinerUApiParser._payload
    # （旧 Uploads/Jobs 场景由 test_tasks_sdk.py 承接），state 面改读 model_tier / default_tier /
    # tiers / tier_runtime_options（不再有 tier / backend / effort / flash_enabled 布尔面），
    # zip 面按当前自包含产物钉住（不再断言 model_output.json）。旧说明里的 69 条红因此清零。
    #
    # 测试隔离缺失：只剩下面两项（设备快照与素材租约都是进程级一次性状态，-n 8 里邻居测试会
    # 先改到它们）。原先同列的 test_resource_retention **不是**隔离问题：它的 5 条红在单跑里也
    # 红，根因是保留期实现与上游的三处实质差异，已按实测修好并移出本表（见
    # docs/next/upstream-behavior-review.md 的 D-29 一节）。test_api_server_logging／
    # test_api_offline_docs／test_hardware_recommendation **不是**隔离问题：它们在单文件里就红
    # 21／2／1 条，根因在代码与立场，已实测修复并移出两张表（见 SYNC_DEFERRED_SKIPS 的说明与
    # docs/next/upstream-behavior-review.md 的 D-13 一节）。
    "test_parse_result_assets.py",
    "test_pdf_page_id.py",
    "test_engine_dead_lifecycle.py",
]

# 复核开关打开时整表失效：这些文件全部照常收集，理由是否过期由实测回答，不由表格回答。
collect_ignore = [] if SYNC_PROBE else _COLLECT_IGNORE

# 门禁给出的 8 条失败身份，逐条读过断言（旧结论建立在只数一个文件的漏测之上，作废）：
#
# 【fork 立场，已写成断言】5 条 — **2026-11-12 收口**
#   test_task_api:234 ×2 —— 上游断言 GET /v1/parse/jobs/{task_id} 404，该面在上游已删。
#   test_task_api:1151  —— 上游断言 GET /v1/files 404，全局枚举在上游已删。
#   test_split_responses:79 —— 404 对 405，同一族「上游删了这条路由」。
#   test_split_responses:141、test_openapi_separates_operation_schemas ——
#     OpenAPI 里 DELETE /v1/files 的存在性。
#   依据 D1-a：jobs 面作为长期只读投影保留。为绿删表面正好违背已定立场——所以修的是**断言**：
#   api-server 侧断投影存在且与 Tasks 状态一致，Router 侧断与上游同形（Router 不暴露投影）。
#   实测复核还纠正了一处旧诊断：DELETE 已上传文件在 api-server 上是 200 并**真的删掉**
#   result_url 指向的那条记录（删后元数据与下载都 404），不是「路由存在但拒绝」。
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
# 【已按立场写成断言】1 条 — **2026-11-12 收口**
#   test_task_api::test_tasks_only_routes_and_health[api] —— 上游要求 OpenAPI 里没有
#   /v1/uploads* 与 /v1/parse/jobs*；两者都是 fork 自引用的公共面（api_server.py:949 把
#   /v1/uploads URL 发给客户端），删除属公共 API 删除。断言改为按入口分侧：api-server 断
#   投影存在且与 Tasks 一致，Router 断与上游同形。函数随之改名
#   test_removed_entries_gone_and_projection_surface_kept。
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
    # test_hardware_recommendation 与 test_server_tiers —— 2026-11-12 复核后转绿并移出：前者那
    #   条不是立场，`TIERS_BY_SERVER_TIER["standard"]` 含 advanced 同时违反 fork 自己的 ADR-0017
    #   与 CLI 文档 §3，映射已按文档收口；后者那 16 红加一次挂死是 api-server 还留着 ADR-0017
    #   已移除的 `--no-flash` / `--no-advanced` 与 `create_app(tier=/no_flash=/no_advanced=)`。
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
    # 2026-11-12 复核。判据是**完整套件（-n 8）里不新增红**，不是单文件跑绿——第一轮只按单文件
    # 结果把这一组从 16 项缩到 5 项，完整套件对照多出 75 条红，已按实测把 4 项放回。
    # 移出且完整套件对照确认不新增红：test_file_parse、test_hardware_info、
    # test_parse_result_assets、test_pdf_page_id、test_resource_retention、test_task_file_states、
    # test_task_outputs、test_task_response_contract。
    # test_hardware_info 那 7 条是真红，根因是入口惰性缺失：mineru.kit.commands 的包 __init__
    # 一律 eager import 全部命令模块，于是 mineru-kit --help 也把 fastapi / httpx /
    # mineru.parser 拖进进程。现在按显式映射惰性加载，帮助与版本路径不再触发重依赖。
    #
    # 2026-11-12 第二轮（D-13）。上一轮把 test_api_server_logging／test_api_offline_docs／
    # test_hardware_recommendation 记成「测试隔离缺失，单文件跑全绿」——**那句话是假的**：
    # 当时的复核开关只对 PARITY_PROBE_MODULES 生效，这三个文件在开关打开时整片报 skipped
    # （开关本身已修，见 pytest_collection_modifyitems 的说明）。按测试身份实测后：
    #   test_api_server_logging      21 红 → **0**：模块入口 main() 把 --log-level 灌进
    #       configure_global_log_level，而 fork 自己的
    #       docs/next/cli/mineru-kit-api-server.md「服务日志级别」与 kit 入口写的都是
    #       「仅服务侧，全局 loguru 始终跟随 log.level」。改回上游形（全局级与服务级分离），
    #       CLI 帮助文本里那句「Also filters the Loguru default model-log sink」同步删掉。
    #   test_api_offline_docs         2 红 → **1 条立场**：离线文档装配整段缺失（按上游
    #       mineru/parser/api_server.py:1928-1985 落地 FastAPIOffline + /docs/assets 四路由）、
    #       root_path 没从认证与错误体选形里剥掉（前缀部署下 /mineru/docs 平白 401，
    #       /mineru/v1/parse/jobs 的错误体会少一个 type）、OpenAPI 不声明 bearer scheme
    #       （/docs 里没有 Authorize 按钮）。剩下的一条是 D1-a 立场：GET /v1/files 在 fork
    #       存在（200）而上游已删（404），断言已按 fork 事实改准并写明出处。
    #   test_hardware_recommendation  1 红 → **0**：不是「12 核推荐含 advanced」——推荐在 fork
    #       与上游都是 flash/basic/standard。差异在 `/v1/tiers` 的上限映射：fork 代码把
    #       TIERS_BY_SERVER_TIER["standard"] 开成含 advanced，而 fork 自己的 ADR-0017 与
    #       docs/next/cli/mineru-kit-api-server.md §3 都写「standard 不再隐含 advanced」，上游
    #       也在那里只开到 standard。按文档收口映射（mineru/types.py），断言把「推荐上限」与
    #       「API 开放集合」拆成两个变量这件事保留下来，但它不再是立场而是同一件事的两端。
    #   test_task_http                0 红：实测 60 passed，原先记的两条 WebUI 状态面板差异
    #       已不存在，移出两张表。
    # test_parser_api_contract 实测 115 passed，已移出两张表（收口方式见 _COLLECT_IGNORE 的说明）。
    # test_server_tiers 实测 65 passed 已移出：它的 16 红加一次挂死不是
    # 「需要设备选型 fixture」，而是 api-server 还留着 ADR-0017 已移除的 `--no-flash` /
    # `--no-advanced` 与 `create_app(tier=/no_flash=/no_advanced=)`——测试 invoke 那个 CLI 时会
    # 真的起一个 uvicorn，这才是挂死的原因。顺带修掉两处入口不一致：默认档公告改用与
    # tasks/service.resolve_task_tier、Gradio 与 CLI 文档同形的 select_default_task_tier；Jobs
    # 面的全轻量输入归一不再只在默认档为 None 时才生效。原先记为「D1-a 立场」的
    # test_task_api（4 条）与 test_task_split_responses（2 条）已按立场写成断言并移出。
    # ADR-0039 延后项「api-server 采用上游 Tasks / tier 协商 / 启动校准结构」的最后一块
    # test_parser_api_contract 已实测收口并移出本表；D-13 因此不再有跳过表承载项。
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
    # 上游对齐门禁（scripts/ci/check_tasks_parity.py）用这两个开关把延后文件**放开来跑**，
    # 然后按「失败身份集合」与基线比对。跳过表是给人看的长期状态，
    # 门禁要的是每次都能重新数一遍——靠人临时删表项去核对，就是这几轮里出过错的做法。
    #
    # 两个开关的作用域**必须分开**。`MINERU_SYNC_PROBE` 的声明是「两张延后清单整体放开来跑」，
    # 此前却只对 `PARITY_PROBE_MODULES` 生效——那三个「隔离缺失」模块在开关打开时仍然整片报
    # skipped，于是「我实测过了」这句话是假的（2026-11-12 数 D-13 存量时暴露）。
    parity_probing = os.environ.get(PARITY_PROBE_ENV) == "1"
    for item in items:
        module_module = getattr(item, "module", None)
        if module_module is None:
            continue
        module = module_module.__name__.rsplit(".", 1)[-1]
        if SYNC_PROBE:
            continue
        if parity_probing and module in PARITY_PROBE_MODULES:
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


@pytest.fixture
def tiny_model_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """保留发布清单的完整路径，只把测试模型内容替换为单字节样本。"""
    import hashlib

    from mineru.model import _release

    manifest = _release.manifest

    def tiny_manifest(name: str) -> dict[str, _release.FileSpec]:
        """以真实摘要验证小样本，仍可检测缺失、截断及同大小篡改。"""
        return dict.fromkeys(manifest(name), (1, hashlib.sha256(b"x").hexdigest()))

    monkeypatch.setattr(_release, "manifest", tiny_manifest)
