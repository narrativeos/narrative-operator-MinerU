# ADR-0041: Tasks 内核与 jobs 兼容层（D1 收口方案）

- 状态: Proposed
- 日期: 2026-11-06
- 关联: [ADR-0011](./0011-unified-job-queue.md)、[ADR-0018](./0018-vlm-server-boundary.md)、[ADR-0022](./0022-file-type-tier-availability.md)、[ADR-0024](./0024-no-flash-tier.md)、[ADR-0036](./0036-monitor-shared-snapshot.md)、[ADR-0039](./0039-upstream-sync-deferrals.md)

本文件是 ADR-0039 D1 的落地方案，不改变当前行为；接受后按阶段执行，每阶段一个 PR。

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

**采用上游 Tasks 作为唯一内核，把 jobs 做成同进程之上的薄兼容层。**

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
4. 逐模块删除 `conftest.py` 里 D1 的 skip／ignore 条目：`test_task_*`（7）、`test_v1_router`、
   `test_file_parse`、`test_parse_result_assets`、`test_resource_retention`、`test_pdf_page_id`、
   `test_parser_api_status`、`test_api_offline_docs`、`test_api_server_logging`。

出口：这些模块全部恢复且全绿；fork 用户文档里的 jobs 契约不变。

### P2 客户端与 Router（约 1–2 天）

1. `mineru/parser/api_client.py` 收敛为单一路径（Tasks），关闭 D4 缺口。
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
| jobs 与 tasks 两套记录被同时写入 | 兼容层只读／写 `TaskStore`，代码审查检查点：不新增 store 字段 |
| 监控出现第二个队列来源 | 只允许 `TaskStore` 一个来源，`test_monitor_snapshot` 的既有断言继续钉住 |
| Doclib 与 api-server 共享队列的假设被打断 | D1 不动 doclib；两条链路的队列归属在 D2 一起收 |
| Router 契约猜错导致再次断裂 | P0 出契约清单并有测试，P2 才动 Router |
| 一次性改动过大无法回滚 | 每阶段一个 PR；P1 出问题可整体 revert 到 fork api-server |

## 待决问题

1. jobs 兼容层的存活周期：一个上游同步周期，还是长期保留？决定 SDK 是否继续提供 jobs 轮询。
2. doclib 的 `parse_queue_svc`／`parse_execution_svc`（D2）是否与 D1 同轮：建议分开，否则
   状态机与队列归属同时改，回归面翻倍。
3. `/v1/usage`、`/monitor` 这类 fork 独有表面：并入 Tasks 语义，还是保持独立表面。

## 后果

- 上游同步方向重新一致：Router、客户端、doclib 与 api-server 说同一种异步协议。
- fork 的 jobs 用户面在一段周期内保持不变，代价是维护一个只读映射层。
- `mineru/queue` 的职责收窄到 doclib 与批处理，D2 收口时再决定是否退役。
