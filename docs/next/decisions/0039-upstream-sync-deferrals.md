# ADR-0039: 上游同步的三处延后采用

- 状态: 已接受
- 日期: 2026-11-06
- 关联: [ADR-0011](./0011-unified-job-queue.md)、[ADR-0018](./0018-vlm-server-boundary.md)、[ADR-0022](./0022-file-type-tier-availability.md)、[ADR-0024](./0024-no-flash-tier.md)、[ADR-0035](./0035-doclib-persistent-token.md)、[ADR-0036](./0036-monitor-shared-snapshot.md)

## 背景

本轮把上游 `opendatalab/MinerU` master（4.1.7，360 个提交）合入 fork。上游有三处结构与
fork 现有语义直接冲突，全部接入会同时改掉作业面、队列归属和 WebUI 参数面，风险集中且
不可验证。因此本轮采用“机械合入 + 显式延后”，fork 行为保持不变，延后项集中在本文件。

DocVortex 依赖已顺带解决：fork 的 `main` = 上游 `main`（`v0.6.21`）的 merge，内含
`block_id` 填充补丁）。该补丁会进入 EPUB 内容指纹，因此渲染侧新增 `block_id` 剔除，
详见 DocVortex 仓库 `src/docvortex/render/_internal/epub/renderer.py`。

## 决策

### D1 api-server 保留 fork 的 jobs 实现

> 状态：**jobs 面的保留立场仍成立，实现已换**——由 ADR-0041 D1-a 定为「Tasks 之上的
> 只读投影」，P1 把 jobs 路由翻到 Tasks 内核，P2 把 Router 的建模翻译成 `POST /v1/tasks`，
> P3 接入 tier 协商与启动校准。本节的「不接入」仅对当时那一轮成立。

`mineru/parser/api_server.py` 取 fork 版本：`/v1/parse/jobs`、`/v1/uploads`、`/v1/files`、
`/monitor` 全部保留。上游 `7f250e23 feat(api)!: make Tasks the only asynchronous parsing
API` 引入的 `/v1/tasks`、Tasks 状态机、启动校准（startup calibration）、tier 协商与
`_ExecutionRecord` 等内部符号本轮**不接入**。

上游新增的 Tasks 实现留在树里但不接线：`mineru/tasks/{contracts,errors,execution,http,service}.py`、
`mineru/task_types.py`、`mineru/parser/task_backend.py`、`task_outputs.py`、`server_tiers.py`。
它们是收口轮（ADR-0041）的输入，不是已生效行为。

例外是 Router：`mineru/kit/router/tasks.py` 已经全部说 `/v1/tasks`，因此 **`router` 模式对接
fork api-server 当前不可用**（已复现：`503 upstream_unavailable`；三个探测端点单独请求均为
200，Router 日志里看不到探测请求）。该契约由 ADR-0041 的 P0 钉死。

> 后续（2026-07-29）：本条的「本轮不接入」已按 ADR-0041 分轮收掉大半——P1 把 jobs 路由
> 翻到 Tasks 内核、P2 把 Router 的 jobs 建模翻译成 `POST /v1/tasks`、P3 接入 tier 协商与
> 启动校准（并实测解跳六个模块）。「jobs 面长期保留」的立场不变；仍延后的只剩
> `test_server_tiers`／`test_hardware_*` 三块，原因实测写在 `tests/unittest/conftest.py`。

### D2 doclib 继续走 mineru/queue

`mineru/doclib/` 整目录取 fork 版本，解析仍走 ADR-0011 的 `mineru/queue`。上游
`680d56ee refactor: separate doclib parse queue and execution` 带来的
`parse_queue_svc` / `parse_execution_svc` / `parse_policy` / `parse_errors` 留在树里但不接入。

### D3 webui 保留 fork 的命令与托管参数结构

> 状态：**已关闭**（[ADR-0044](./0044-webui-gradio-alignment-mode.md)）。**归因更正**：下文描述的
> 是上游的一个中间形态。`mineru/cli/gradio_app.py` 已在 `d7437694`（2026-06-17 `feat: add mineru-kit`）
> 被上游删除，界面在 `da5c6e01`（2026-09-04）落进 `mineru/kit/gradio/`——与 fork 同一形状，本项没有
> 迁移对象。fork 该路径已完全跟上（上游领先 0 个提交），剩下的只是 fork 增量与一处 JS 计时认领路径，
> 按 ADR-0044 记为记录分歧。

`mineru/kit/commands/webui.py` 与 `mineru/kit/gradio/` 取 fork 版本。上游把 WebUI 入口迁到
`mineru/cli/gradio_app.py` 并把托管参数并入 `launch_gradio` 的签名，本轮不接入；`gradio`
依赖按上游升到 `>=6.21,<7`，平台标记的 `mlx-vlm` 条目（ADR-0038）保留。

### D4 客户端跟随上游，jobs 轮询出现已知缺口

> 状态：**已关闭**（ADR-0041 P2）。`--remote-url` / `MinerUApiParser` 指向 fork api-server
> 已可用：Router 侧把 jobs 建模翻译成 `POST /v1/tasks`，能力公告按实现落地为
> `features.parse_sources`（jobs 通道）＋`features.sources`（Tasks 通道），不是下文预想的
> `features.async_api`。

`mineru/parser/api_client.py` 与 `mineru/parser/__init__.py` 取上游版本，因为 fork 版客户端
缺少上游 `mineru.parser` 导出所需的 `ApiTaskStatus`，保留 fork 版会让包导入失败。代价是
fork 的 `_parse_result_from_job` 随上游删除，远端解析客户端改为 Tasks 轮询；在 D1 未收口前，
`mineru-kit parse --remote-url`（或 `MinerUApiParser`）指向 fork api-server 时远程路径不可用
（已实测 `HTTP 404`）。

2026-11-06 决定：该缺口**随 D1 一起收**，不在本轮做过渡垫片。

后续修正（ADR-0041 D1-a）：jobs 表面已定为长期保留，因此能力公告从「重复决策」变成必需
——服务端要能显式声明自己支持哪条异步表面。实际落地用的是
`features.parse_sources`（jobs 通道）与 `features.sources`（Tasks 通道）两个字段，
而不是这里预想的 `features.async_api`；用户文档见 `docs/{zh,en}/usage/http_api.md` 的
「异步表面」一节。

### D5 延后项的测试按模块声明跳过

`tests/unittest/conftest.py` 新增两张表：

- `SYNC_DEFERRED_SKIPS`：模块可导入但断言的是未接入的上游结构，按模块 `skip` 并写明所属
  延后项。
- `collect_ignore`：模块在导入期就依赖上游符号（`ApiTaskStatus`、`_ExecutionRecord` 等），
  整文件忽略，等价于按模块跳过。

两张表都必须逐模块对应 D1–D4，收口时删除对应条目并恢复该模块。禁止加入宽泛目录或
`if True` 式跳过。

### D6 DocVortex 补丁由 fork 长期维护，不提上游 PR

`block_id` 填充（Block 上的生产者记账字段）与 EPUB 内容指纹剔除由 `narrativeos/DocVortex` 的
`main` 上维护：`cb384b55` 是 `Merge remote-tracking-branch upstream/main` + `Merge sync/v0.6.21-block-id` 两个合并提交，树内容与 cherry-pick 分支逐字节一致。**同步方式改为 merge**：下次上游发版只需 `git merge upstream/main`（版本文件冲突取上游），抬 pin，跑体检与两侧套件；不再 force-push、不再逐版 cherry-pick。
本轮明确**不向 `myhloli/DocVortex` 提 PR**：该字段语义属于 MinerU 侧的生产者记账，上游没有
对应的契约需求，提上去反而把 MinerU 的取舍压给 DocVortex。

维护流程（跟 DocVortex 发版走）：

0. 先跑体检：`.venv/bin/python scripts/ci/check_docvortex_patch.py`。它核对 pyproject 的
   pin / wheel URL 与已安装来源是否一致（wheel 安装比 URL，git 回退安装比 commit），并检查下面
   两处锚点在已安装的包里**确实存在**——补丁失效是静默的（MinerU 照跑，epub 的 `urn:uuid` 却会
   漂移），不能靠人记得复核。
1. 把补丁分支 rebase 到新 tag，保持单提交。
2. 复核两处必须跟随的点：`postprocess/visual.py::regroup_visual_blocks` 的 `block_id` 填充位置，
   以及 `render/_internal/epub/renderer.py` 里对指纹输入的 `block_id` 剔除（漏掉会让每个 epub
   的 `urn:uuid` 随 schema 字段变化而变）。
3. 跑 DocVortex 自己的套件（基线：7801 passed / 14 skipped）。
4. 抬 `pyproject.toml` 的依赖到新提交，再跑 MinerU 套件。

因此 git pin 是长期状态，不再计划改回 `docvortex>=0.6.15,<0.7`；MinerU 侧仍只消费公开接口，
除 `block_id` 外不依赖 fork 私有行为。

**后续演进（2026-12-09）**：部署痛点从「维护 pin」变成「每台部署机器都要 Rust 工具链现场编译 git 依赖」。
解法是不改仓库形态：fork 版本 bump 为 `0.8.2+narrative`（PEP 440 本地版本），在 DocVortex 仓
发 GitHub Release 附自产 wheel；macOS arm64 与 Linux x86_64 两个已覆盖平台在 `pyproject.toml` 里
直接引 wheel URL，其余平台回退 git 源码。同步上游后第 4 步变为：先构建并发 wheel，再抬
两条 URL 里的版本号（未覆盖平台仍需同步抬 git 回退行的 commit）。

## 后果

- fork 的作业面、队列归属、监控页、档位语义与 ADR-0011/0018/0022/0024/0036/0037/0038 保持一致。
- 上游新增文件在树里但未被引用，属于静态可见的待接线输入，不会被误认为已生效行为。
- 延后项被集中记录且有可 grep 的测试标记，后续每轮收口只需删除对应条目。
- 本轮合并同时修掉的真实问题：`aio_analyze_pdf` 丢失 `progress_callback`（页级进度在异步
  路径失效）、`mineru-kit webui --preload-models/--disable-image-analysis` 的 Typer 斜杠式
  短拼写把布尔取反、`ModelSingleton.unload_all` 与上游 shutdown barrier 的合并、
  `mineru.cli.commands.translate` 残留的 `config` 直接引用。

## 收口清单

1. 采用上游 api_server（Tasks、tier 协商、启动校准），把 fork 的 jobs 面改为 Tasks 之上的
   兼容层或删除；同一轮恢复 `api_client` 的 jobs/Tasks 轮询一致性，关闭 D4 缺口。
2. doclib 切到 `parse_queue_svc` + `parse_execution_svc`，`mineru/queue` 退化为可选后端。
   D-14 S1/S2/S3 已收口：入口已接线，旧的复合服务已删除，`mineru/doclib` 对 `mineru.queue`
   的引用为零并有静态门禁；服务侧的引用也收进了 `mineru/tasks/journal.py` 一条缝。
   诚实边界：对 jobs 路径共享队列仍是硬依赖（ADR-0041 D1-d：复用 `QueueStore`，不新增存储
   实现），所以「可选」只对 doclib 与不走 jobs API 的入口成立；要不要无队列的 jobs
   模式已记为 backlog D-18。
3. webui/gradio：**已关闭**（ADR-0044）。上游已把自身结构收敛到 kit 形状，本项没有迁移对象；
   保留平台标记的 `mlx-vlm` 与 ADR-0038 的引擎选择，fork 增量按记录分歧处理。
4. DocVortex：无收口动作，按 D6 由 fork 长期维护；只在 DocVortex 发版时 rebase 补丁并抬 git pin。
5. 删除 `tests/unittest/conftest.py` 中对应的 skip/ignore 条目。
