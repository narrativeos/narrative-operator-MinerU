# ADR-0041: Tasks 内核与 jobs 兼容层（D1 收口方案）

- 状态: Proposed
- 日期: 2026-11-06
- 关联: [ADR-0011](./0011-unified-job-queue.md)、[ADR-0018](./0018-vlm-server-boundary.md)、[ADR-0022](./0022-file-type-tier-availability.md)、[ADR-0024](./0024-no-flash-tier.md)、[ADR-0036](./0036-monitor-shared-snapshot.md)、[ADR-0039](./0039-upstream-sync-deferrals.md)

本文件是 ADR-0039 D1 的落地方案，不改变当前行为；接受后按阶段执行，每阶段一个 PR。

三项子决策已先定：D1-a（jobs 轮询长期保留，作为 `TaskStore` 只读投影）、D1-b（D2 分开一轮）、
D1-c（fork 独有表面独立且移出冲突热点文件，已实现）。整体方案接受后即可开工 P0。

## 背景：当前树里的实际形状

合并后同时存在两套异步解析实现，只有一套接线：

| 层 | fork 在用的 | 上游带来的（未接线） |
|---|---|---|
| api-server | `mineru/parser/api_server.py`（3314 行，jobs 内核，直接依赖 `mineru/queue`） | `mineru/tasks/{contracts,errors,execution,http,service}.py`（1224 行，`TaskStore`）、`mineru/task_types.py` |
| 客户端 | 跟随上游，Tasks 轮询（D4） | `mineru/parser/task_backend.py`、`task_outputs.py`、`server_tiers.py` |
| Router | `mineru/kit/router/tasks.py` 已经全部说 `/v1/tasks` | — |
| Doclib | `doclib/services/parse_svc.py` + `mineru/queue` | `parse_queue_svc.py`、`parse_execution_svc.py`、`parse_policy.py`、`parse_errors.py` |

已实测的两处缺口：

1. `mineru-kit parse --remote-url http://127.0.0.1:8401/v1` → `HTTP 404`（客户端走 Tasks）。
2. `mineru-kit router --upstream-url http://127.0.0.1:8401 --local-gpus none` →
   `503 upstream_unavailable`「No healthy MinerU V1 upstream is available」。三个探测请求
   （`/v1/health`、`/v1/tiers`、`/v1/models`）单独打都返回 200 且
   `_read_tier_metadata` 能解析，Router 日志里看不到这些探测请求，说明健康判定在到达 HTTP
   探测之前就被挡住。**这条契约需要在 P0 钉死**，不能靠猜。

fork api-server 的公开面：`/v1/health`、`/v1/models`、`/v1/models/{model}`、`/v1/tiers`、
`/v1/usage`、`/v1/files*`、`/v1/uploads*`、`/v1/parse/jobs*`，加上 `/monitor` 与
`/monitor/state`。上游的对应面是 `/v1/tasks*`（含 task uploads）加 `/docs`、`/redoc`。

## 决策（待接受）

**采用上游 Tasks 作为唯一内核，把 jobs 做成同一状态机之上的只读投影，并长期保留（D1-a）。**

- 状态机只有一份：`TaskStore` 承担异步任务生命周期；`/v1/parse/jobs*` 只做请求与响应的
  形状转换，不维护第二套记录、第二套存储、第二套配额。
- 监控页与 `mineru-kit monitor` 的队列计数从 `mineru/queue` 切到 `TaskStore`，来源仍然唯一
  （ADR-0036 的约束不变）。
- `mineru/queue` 继续服务 doclib 与批处理，直到 D2 收口；不因 D1 提前退役。
- 不做双内核开关。两套路由可以同时存在，但只能有一个状态机；配置项只用于选择暴露哪些路由，
  不用于选择内核。

理由：Router、客户端、doclib 上游版本都已经在 Tasks 上。jobs 若继续作为内核，每一轮上游同步
都要逆着上游方向翻译一次，而且 Router/客户端这条链路会长期保持断裂。

## 阶段

### P0 契约基线（约 1 天，不改行为）

1. 用快照测试固定 fork 现有 jobs 面的真实响应：创建、查询、取消、上传三段式、`files` 与
   `output_files` 形状、错误分类、`/v1/usage` 与 `/monitor/state` 的队列字段。
2. 在不接 api-server 的前提下跑通 `mineru/tasks/` 的单元契约，得到 jobs↔Tasks 的差异表
   （状态名、文件状态、取消语义、分页、tier 与 effort 上报）。
3. 复现并定位 Router 的健康判定阻断点，产出「Router 需要 upstream 暴露什么」的契约清单。

出口：差异表 + 快照测试进树（现在是绿色），Router 契约有结论。

### P1 Tasks 内核接入（约 2–3 天，改动最大）

1. api-server 换成上游实现，`--tier`／tier 协商暂时保留 fork 语义。
2. `/v1/parse/jobs*`、`/v1/uploads*`、`/v1/files*` 实现为 Tasks 之上的兼容路由，响应形状由
   P0 快照测试守住。
3. 监控快照与 `mineru-kit monitor` 的队列来源切到 `TaskStore`。
4. 给 `TaskProgress` 加可选 `pages` 块（`current_page` / `total_pages` / `stage`），页级进度由
   执行层写入 `TaskStore`；jobs 的 `FileProgress` 与 `/v1/tasks` 都从这一份投影（D1-a）。
5. 逐模块删除 `conftest.py` 里 D1 的 skip／ignore 条目：`test_task_*`（7）、`test_v1_router`、
   `test_file_parse`、`test_parse_result_assets`、`test_resource_retention`、`test_pdf_page_id`、
   `test_parser_api_status`、`test_api_offline_docs`、`test_api_server_logging`。

出口：这些模块全部恢复且全绿；新增一个 jobs↔tasks 进度一致性测试（同一个 job 在两个表面
上轮询，`completed` / `total` / 页级字段逐项相等）；fork 用户文档里的 jobs 契约不变。

### P2 客户端与 Router（约 1–2 天）

1. `mineru/parser/api_client.py` 以 Tasks 为主路径，并保留 jobs 轮询后端；选路由
   `/v1/health` 的显式能力声明决定（例如 `features.async_api: ["tasks", "jobs"]`），
   不允许靠 404 猜。这是 D1-a 把 jobs 定为长期表面的直接推论，不再是过渡垫片。D4 关闭。
2. Router 按 P0 契约清单接入 fork api-server：`setup.sh router` 能真实完成一次解析。
3. 删除 `test_router_*`（5）与 `test_v1_router` 的 ignore 条目。

### P3 tier 协商与启动校准（约 1 天）

1. 采用上游 `server_tiers` / `hardware_advice` / `startup_probe`；OCR 语言移到请求级，
   启动期 `--language` 的去留按 ADR-0022／0024 复核。
2. 兼容层的 tier 语义与之对齐（`standard` 上限仍接受 `advanced`，见 ADR-0040 之前的 ADR-0024）。
3. 删除 `test_server_tiers`、`test_tier_recommendation`、`test_hardware_*`、`test_parser_api_ocr`、
   `test_vlm_remote` 条目。

### P4 收尾

- 更新 ADR-0039：D1／D4 标为已被 ADR-0041 关闭。
- 文档：双语 api 用户文档补 jobs↔Tasks 对照，`LOCAL_START.md` 与 `docs/next/cli/mineru-kit.md`
  的 router 段落改为可用状态。
- 版本号抬到当时上游基线并保留 `+narrative`（ADR-0040）。

## 风险与对策

| 风险 | 对策 |
|---|---|
| 状态机语义差异被静默接受 | P0 快照测试先行；差异表进 PR 描述 |
| jobs 兼容层被误当成内核，长出第二套进度 | D1-a 定为长期只读投影；新增两个表面的进度一致性测试 |
| 监控出现第二个队列来源 | 只允许 `TaskStore` 一个来源，`test_monitor_snapshot` 的既有断言继续钉住 |
| Doclib 与 api-server 共享队列的假设被打断 | D1 不动 doclib；两条链路的队列归属在 D2 一起收 |
| Router 契约猜错导致再次断裂 | P0 出契约清单并有测试，P2 才动 Router |
| 一次性改动过大无法回滚 | 每阶段一个 PR；P1 出问题可整体 revert 到 fork api-server |

## 已定

### D1-a jobs 轮询长期保留，作为 TaskStore 的投影

下游需要靠 job 进度做调度，因此 `/v1/parse/jobs*` 不是过渡层，**长期保留**。长期不等于
双内核：它只能读 `TaskStore`，不得维护第二套计数器或第二套生命周期。

进度字段已核对，投影代价极低：

- 上游 `mineru/tasks/contracts.py::TaskProgress` 与 fork `JobProgress` 字段完全一致
  （`completed` / `failed` / `total`），jobs 响应直接 1:1 投影，字段名不变。
- fork 独有的页级进度 `FileProgress`（`current_page` / `total_pages` / `stage`）上游契约里没有
  对应项。处理方式：给 `TaskProgress` 加可选的 `pages` 块，由执行层写入 `TaskStore`，jobs
  表面再投影回 `FileProgress`。这样进度只有一个来源，`/v1/tasks` 与 `/v1/parse/jobs` 读同一份。
- 轮询频率由下游自定；不引入 SSE / WebSocket。将来若要推送，仍然在同一份状态上挂，不另建计数。

为什么不选其他方式：

- 只留 `/v1/tasks` 让下游迁移——否，下游要稳定的进度面。
- jobs 自己维护进度计数——否，与 TaskStore 必然漂移，且监控会出现两个队列来源（ADR-0036）。
- 推送式进度——延后；需要先定断线语义，不是 D1 的前提。

### D1-b D2（doclib 队列切换）单独一轮

D1 不动 doclib。状态机与队列归属分两轮改，否则回归面翻倍；对应 backlog D-14。

### D1-c fork 独有表面保持独立，并仍出冲突热点文件

结论：**表面独立不够，代码住在哪个文件才决定同步冲突量。**

- `/monitor`、`/monitor/state`、`/monitor/unload` 确为 fork 独有（上游 `mineru/` 内
  `"/monitor` 命中 0 个文件）。已抽到 `mineru/parser/monitor_routes.py`，`create_app` 只剩
  一行 `include_router(build_monitor_router(...))`；上游重写 api-server 时这里不再跟着冲突。
- store 耦合通过 `MonitorDeps` 显式注入（`MonitorStore` 协议 + 一组启动期算好的值），而不是
  在路由里读 `app.state`。D1 换 Tasks 内核时只换 `MonitorStore` 适配器，路由与响应契约不动。
- `/v1/usage` **不**是 fork 独有：两边 `class UsageResponse` 逐字段一致，上游也有该路由。
  直接跟着上游形状，不维护平行版本。
- 监控的采集与判定仍然只有 `mineru.monitor` 一套（ADR-0036）；D1 P1 只需在那里加一个
  TaskStore 计数适配器，状态词表已有一处定义与现有测试钉住。

## 待决问题

无。整体方案接受后即可开工 P0；D1-a／D1-b／D1-c 已定，其中 D1-c 的抽文件已实现。

## 后果

- 上游同步方向重新一致：Router、客户端、doclib 与 api-server 说同一种异步协议。
- jobs 表面长期保留（D1-a），但只是一个只读投影；进度只有 `TaskStore` 一个来源。
- `mineru/queue` 的职责收窄到 doclib 与批处理，D2 收口时再决定是否退役。
