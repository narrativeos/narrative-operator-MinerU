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

> 上表「上游」列的基准更正：那一列当时是从 fork 侧合并分支 `sync/upstream-4.1.7` 读来的。真上游
> 4.1.7（`fe086b3a`）的 `api_server.py` 是 Tasks 原生：`include_router(build_task_router(ApiTaskBackend))`，
> **没有 `JobStore`／`_run_job`，没有 `/v1/parse/jobs`（全文出现 0 次），也不导入 `mineru.queue`**。
> 本 ADR 的结论不受影响（jobs 面作为 fork 独有表面长期保留＝D1-a），但「上游也有这套」的读法
> 不对：jobs 面、`mineru/queue`、`mineru/tasks/journal.py` 三项都是 fork 独有。
| 客户端 | 跟随上游，Tasks 轮询（D4） | `mineru/parser/task_backend.py`、`task_outputs.py`、`server_tiers.py` |
| Router | `mineru/kit/router/tasks.py` 已经全部说 `/v1/tasks` | — |
| Doclib | `parse_queue_svc.py`、`parse_execution_svc.py`、`parse_policy.py`、`parse_errors.py`（D-14 S1/S2 已接线；旧的 `doclib/services/parse_svc.py` + `mineru/queue` 镜像已删除） | — |

已实测的两处缺口：

1. `mineru-kit parse --remote-url http://127.0.0.1:8401/v1` → `HTTP 404`（客户端走 Tasks）。
2. `mineru-kit router --upstream-url http://127.0.0.1:8401/v1 --local-gpus none` →
   `503 upstream_unavailable`。**P0 已定位，原因不是能力缺口**：`--upstream-url` 要传 origin
   （`normalize_base_url` 后再拼 `/v1/health`），传 `.../8401/v1` 会把探测打到
   `/v1/v1/health` → 404 → worker 永不 healthy，所以日志里看不到对 origin 的探测。
   传 origin 后 Router `/v1/health` 返回 `ok` 并把作业正常路由到 fork api-server 的 jobs 面。
   真正的缺口是 Router 挂载了 `build_task_router`，其 Tasks 表面（JSON-only）向下游
   `POST /v1/tasks` 转发，而 fork api-server 没有该端点 —— 这是 P2 的契约工作，不是 P0 的阻断。

fork api-server 的公开面：`/v1/health`、`/v1/models`、`/v1/models/{model}`、`/v1/tiers`、
`/v1/usage`、`/v1/files*`、`/v1/uploads*`、`/v1/parse/jobs*`，加上 `/monitor` 与
`/monitor/state`。上游的对应面是 `/v1/tasks*`（含 task uploads）加 `/docs`、`/redoc`。

## 决策（待接受）

**采用上游 Tasks 作为唯一内核，把 jobs 做成同一状态机之上的只读投影，并长期保留（D1-a）。**

- 状态机只有一份：`TaskStore` 承担异步任务生命周期；`/v1/parse/jobs*` 只做请求与响应的
  形状转换，不维护第二套记录、第二套存储、第二套配额。
- 监控页与 `mineru-kit monitor` 的队列计数从 `mineru/queue` 切到 `TaskStore`，来源仍然唯一
  （ADR-0036 的约束不变）。
- `mineru/queue` 继续服务 doclib 与批处理，直到 D2 收口；不因 D1 提前退役。（D2=D-14 已收口：
  doclib 已不用共享队列，它只剩下 jobs 侧的 journal 存储与运维 CLI。）
- 不做双内核开关。两套路由可以同时存在，但只能有一个状态机；配置项只用于选择暴露哪些路由，
  不用于选择内核。

理由：Router、客户端、doclib 上游版本都已经在 Tasks 上。jobs 若继续作为内核，每一轮上游同步
都要逆着上游方向翻译一次，而且 Router/客户端这条链路会长期保持断裂。

## 阶段

### P0 契约基线（约 1 天，不改行为）✅ 已完成

1. 用快照测试固定 fork 现有 jobs 面的真实响应：创建、查询、取消、上传三段式、`files` 与
   `output_files` 形状、错误分类、`/v1/usage` 与 `/monitor/state` 的队列字段。
2. 在不接 api-server 的前提下跑通 `mineru/tasks/` 的单元契约，得到 jobs↔Tasks 的差异表
   （状态名、文件状态、取消语义、分页、tier 与 effort 上报）。
3. 复现并定位 Router 的健康判定阻断点，产出「Router 需要 upstream 暴露什么」的契约清单。

出口：差异表 + 快照测试进树（现在是绿色），Router 契约有结论。

#### P0 产出

快照测试：`tests/unittest/test_api_jobs_contract_snapshot.py`（12 个用例，不加载模型，替换
`mineru.parser.api_server.parse_async` 作为解析边界）。它只断言公开响应：字段名集合、状态词表、
错误信封、分页形状、上传三段式、页级进度，以及 `/v1/usage`、`/v1/health`、`/v1/tiers`、
`/monitor/state`。P1 每个阶段的退出条件就是它继续全绿。

实测差异表（左：fork jobs 面；右：上游 Tasks 面）：

| 项目 | fork jobs | 上游 Tasks | 投影处理 |
| --- | --- | --- | --- |
| 端点 | `POST/GET /v1/parse/jobs`、`GET /v1/parse/jobs/{id}`、`DELETE /v1/parse/jobs/{id}` | `POST /v1/tasks`、`GET /v1/tasks/{id}`、`PUT /v1/tasks/{id}/uploads/{file_id}`、`POST /v1/tasks/{id}/cancel` | 取消动词不同：jobs 是 DELETE，Tasks 是 POST cancel |
| 任务状态 | `queued running completed partial failed canceled` | 多一个 `waiting-file`，且 `pending` 而非 `queued` | `waiting-file`/`pending` → `queued`，其余 1:1 |
| 文件状态 | `queued running completed failed`（**无 canceled**） | `waiting-file pending running completed failed canceled` | 文件级 canceled 需要 jobs 投影补词，或维持只由 job 级表达 |
| 上传用词 | `pending/completed/cancelled`（双 l） | 文件条目用 `waiting-file` + `TaskUploadLink` | 保持双 l，不在投影层改名 |
| 列表 | `{object,data,first_id,last_id,has_more}`，项为 `{job_id,status,created_at,file_count}`；`/v1/tiers` 退化为 `{object,data}` | 没有任务列表端点 | jobs 列表继续由 `TaskStore` 聚合 |
| 进度 | `JobProgress{completed,failed,total}` + 文件级 `FileProgress{current_page,total_pages,stage}`（仅 running） | `TaskProgress{completed,failed,total}` | 已定 D1-a：`TaskProgress` 增可选 `pages` |
| 输入 | `files[].source` 判别联合 `file_id/url/inline/local`，`page_range` 在文件级 | `files[].file_name` + `file_part/inline_text/url`，`extra="forbid"`，`page_range` 在任务级 | Router 侧强制单文件；jobs 保留文件级 page_range |
| 解析信息 | 声明 `{model_used,duration_ms,parser_version}`；真实解析会多带 `started_at/finished_at/middle_json_size/model_version/mineru_version`（详情路由 `response_model=None` 透传） | `FileParseInfo` 为固定字段 | 投影层按声明字段裁剪，额外键不承诺 |
| 产物 | `output_files` 11 个命名槽，引用为 `{file_id,bytes}` | `output_formats` 只有 `default/docx/html/latex`，每文件一个 `result_url` | 需要 `markdown→default` 映射表，zip/quality 等归 jobs 专属 |
| 文件对象 | `{id,object,bytes,created_at,expires_at,filename,purpose,sha256sum}`；匿名读输入文件 403（ADR-0035） | 上传回执内嵌同名 file 对象 | 一致，无需映射 |
| 错误 | `{type,code,message,param}` | 同一信封 | 直接复用 |
| 能力广告 | `/v1/health` 只有 `{webhook,output_formats,sources}`，`/v1/tiers` 项只有 `{id,description,current_model}` | tier 语义写在字段描述里（缺省按 `standard,basic,flash,advanced` 取第一个可用；原生格式恒为 flash） | 早先推测「P3 要补 per-tier 能力字段」是错的：上游也没有那个字段，P3 实际接的是启动校准与 preload 签名（见 P3 一节） |
| 可见性字段 | `access_level`、`queued_ahead`、`model_status` | 任务详情没有这些字段 | 由 jobs 投影补充，值来自 `TaskStore` 与队列 |

Router 契约清单（upstream 必须暴露什么）：`GET /v1/health`（200 且带 `features`）、
`GET /v1/tiers`、`GET /v1/models`，以及作业面走 `POST /v1/parse/jobs` 时由 Router 翻译成
`POST /v1/tasks`。当前 jobs 路由已通，Tasks 路由待 P2。

### P1 Tasks 内核接入（约 2–3 天，改动最大）——已开工，接缝已定位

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

#### P1 工作分解（P0 实测后补充）

接缝只有一处。Tasks 侧 7 个模块都已可 import（`mineru/tasks/*`、`task_outputs`、
`server_tiers`）；唯一断点是 `mineru/parser/task_backend.py` → `api_server.ExecutionStore`
一族，6 个符号缺失：`ExecutionStore`、`_ExecutionRecord`、`_ExecutionRequest`、
`_StoredSource`、`_UrlSource`、`submit_execution`。这个状态由
`tests/unittest/test_tasks_kernel_seam.py` 钉住，补全后该测试自动转为要求 import 成功。

切片（同一分支内提交，整块作为一个 PR 发布；中间提交不可发布，因为会出现两个状态机）：

1. **内核落地**：从上游 `mineru/parser/api_server.py` 搬执行内核。规模已实测（AST 抽取 +
   pyflakes 静态检查，不是估的）：**682 行**、20 个顶层符号。
   - 可直接复用 fork 现有的 5 个：`_validate_source_policy`、`_page_range_from_result_pages`、
     `_ExtractedSource`、`_extract_bytes`、`_suffix_type` —— 搬过来只会造成重定义，必须复用。
   - 需要新搬入的 15 个：`_StoredSource`、`_UrlSource`、`_ExecutionRequest`、`_ExecutionSource`、
     `ExecutionStore`、`_ExecutionRecord`、`_discard_unfinished_output`、`_get_execution_store`、
     `_validate_execution_source_policy`、`_execution_can_default_to_flash`、
     `_execution_requires_flash`、`_PreparedInput`、`_validate_url_input`、
     `_prepare_execution_input`、`_run_execution`、`submit_execution`。
   - 待接符号只有 13 种（30 处），绝大多数是加 import：`raise_api_error` ← `mineru.tasks.errors`
     （fork 侧另有 `_raise_api_error` 包装，两者并存）、`TaskExecution`/`TaskInputMetadata`/
     `execution_timestamp`/`new_execution_id` ← `mineru.tasks.execution`、`TaskFileState`/
     `TaskOutputFormat` ← `mineru.task_types`、`MinerUMetadata` ← `mineru.integrations.docvortex`；
     真正要新写的是 `is_fatal_engine_error`（`mineru.model.vlm.errors` 目前没有）与
     `_MAX_URL_BYTES_DEFAULT`。
   - FileStore 是**第二个搬迁面**，比模块级符号扫描大：要补 13 个方法
     （`acquire_inputs`、`release_inputs`、`finalize_outputs`、`finalize_source_views`、
     `create_file_for_output_path`、`register_source_file`、`pin_output_file`、
     `pin_cached_blob`、`unpin_cached_blob`、`claim_directory`、`release_directory`、
     `collect_expired`、`_store_path`）加 5 个状态字段（`_lock`、`_owner_lock`、`_pins`、
     `_job_output_pins`、`retention_seconds`）。上游 FileStore 359 行 vs fork 381 行，
     fork 这边独有的是 upload 那一套（`create_upload`/`complete_upload`/`store_upload_data`）。
   - ID 预留必须用 **RLock**：`reserve_file_id` 持锁期间会调 `_allocate_file_id`，
     用普通 Lock 直接死锁（分支实验里实测挂死，faulthandler 抓到栈）。
   - `_run_execution` 里的 fork 差异要重接：translate 阶段、`collect_outputs`、页级进度回调。
     切片 3 前置已经把后两项搬出 api_server，所以这里只剩调用点，不是重写。
   完事后 `mineru/parser/task_backend.py` 可导入，`create_app` 挂 `TaskStore` +
   `build_task_router`，`/v1/tasks` 端到端可用。
1c. **写方向映射**（已实现，`mineru/parser/jobs_bridge.py`）：输出格式静态表 + 四种来源
    落地。**已接受**的可见变化：`inline` / `local` 来源在接单阶段固化成 blob 并注册输入
    文件视图，因此会像上传输入一样出现在 Files 里 —— 这是为了复用上游的内容去重
    （`find_upload` → `pin_cached_blob` 要求 Files 中存在记录），不给上游 contract 加
    fork 字段。代价换来的是零 contract 漂移，需要在 fork 用户文档里写明。

2. **jobs 只读投影**：`/v1/parse/jobs*`、`/v1/uploads*`、`/v1/files*` 改为 `TaskStore` 上的
   投影，字段映射照 P0 差异表；`DELETE` → cancel；`markdown→default` 映射；
   `access_level`/`queued_ahead`/`model_status` 由投影补；旧 `JobStore` 从 api-server 摘下
   （`mineru/queue` 继续留给 doclib，D1-b）。
3. **fork 扩展回到 Tasks**：translate、11 种输出格式（layout_quality / zip /
   markdown_source / layout_pdf_translated）、页级进度回调写进执行器、`--tier` 门控与
   `server_tiers` 对齐。前置**已完成**：translate 与产物写入已抽成 `jobs_translate` /
   `jobs_outputs` / `jobs_contracts` / `payload_bytes`，`api_server.py` 从 3247 行降到
   3057 行；monitor 早已按 D1-c 抽走。fork 独留在 api_server.py 里的只剩请求／响应模型与
   job 循环本身。
4. **收口**：删 conftest 里 D1 的 skip／ignore；加 jobs↔tasks 进度一致性测试；监控队列
   来切 `TaskStore`；`mineru-kit parse --remote-url` 复活；删
   `test_tasks_kernel_seam.py`。

### P2 客户端与 Router（约 1–2 天）

1. `mineru/parser/api_client.py` 以 Tasks 为主路径，并保留 jobs 轮询后端；选路由
   `/v1/health` 的显式能力声明决定（例如 `features.async_api: ["tasks", "jobs"]`），
   不允许靠 404 猜。这是 D1-a 把 jobs 定为长期表面的直接推论，不再是过渡垫片。D4 关闭。
2. Router 按 P0 契约清单接入 fork api-server：`setup.sh router` 能真实完成一次解析。
3. 删除 `test_router_*`（5）与 `test_v1_router` 的 ignore 条目。

### P3 tier 协商与启动校准 — ✅ 已完成（2026-07-29）

落地结果见 `docs/next/upstream-behavior-review.md` 的「P3 落地」一节。要点：

1. `create_app` 在 `tier` 与 `tiers` 都未声明时调 `resolve_server_tiers(None, vlm_config=…)`
   做本进程一次启动校准；显式上限／显式集合不跑校准。`hardware_advice.py` / `startup_probe.py`
   两边树里都不存在，确实是早先的推测。
2. **启动期 `--language` 保留接受、但不再进模型预热**（ADR-0022／0024 的复核结论）：
   `hybrid.py` 的表格模型缓存键写死 `lang="ch"`，拿启动语言预热只会暖到运行时不会要的
   变体。上限展开、精确集合、远程 VLM 不扩档位三条语义未动。
3. 依赖预检与预加载改按实际开放档位（`model_tier_for_server_tiers`，发布为 `state.model_tier`），
   并补上 `state.server_tiers`。
4. 条目删除情况：`test_task_tiers` / `test_vlm_remote` / `test_parser_api_status` /
   `test_tier_recommendation` / `test_native_server_contract` / `test_parser_api_ocr` 已解跳并
   实测全绿；`test_parser_model_preload` 等三个文件的文件内 D1 skip 标记已删。
   **仍延后的三个**（原因实测过，不要当接线补）：`test_hardware_info` 7 条是
   `hardware --help` 把 fastapi／mineru.parser 拖进来（入口惰性，属重依赖泄漏）；
   `test_hardware_recommendation` 1 条是 `standard` 上限含不含 `advanced`——fork 按 ADR-0024 含，
   上游不含，是立场差异；`test_server_tiers` 那么 65 条里 16 红且会挂在真实 ONNX 设备
   选型上，启用前得先给它隔离设备选型的 fixture。`test_api_model_ownership` 剩一条文件内
   skip，属 D2 的 native 会话归属。

### P4 收尾 — ✅ 已完成（2026-07-29）

- 更新 ADR-0039：D1／D4 标为已被 ADR-0041 关闭。D1 的保留立场不变但实现已换（只读投影）；
  D4 的缺口随 P2 关闭，且能力公告按实现写回 `features.parse_sources`，不是当时预想的
  `features.async_api`。
- 文档：双语 `usage/http_api.md` 补「异步表面：Tasks 与 jobs 对照」，内容全为实测（
  `job_id` 就是 `task_id`；列表只覆盖进行中记录；429／`queued_ahead`／跨重启记录只在
  jobs 面）。`LOCAL_START.md` 与 `docs/next/cli/mineru-kit.md` 的 router 段落 grep 过了：
  两边都**没有**「对接 fork api-server 不可用」这类断言（LOCAL_START 里的「不可用」说的是
  Windows 无 NVIDIA 时的 `vlm` 模式），因此无需改动。
- 版本号抬到当时上游基线并保留 `+narrative`（ADR-0040）。**已核**：上游 `master` 仍是
  `4.1.7`，基线无需抬；`mineru/version.py` 已是 `4.1.7+narrative`（`d7b0b41a`），包元数据、
  `mineru --version`、`/v1/health`、telemetry 与 `parser_version` 均从这一处取。
  本轮补上双语 changelog 的 `4.1.7+narrative` 条目——以前元数据里有号、发布历史里只有
  `## 4.1.7`，排查时说不清这版相对上游改了什么。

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

## P1 翻转结果（F1 已落地）

出口判据全部达成。落地时暴露的事必须记录，因为它们推翻了清单里的假设：

* **镜像写入时机**：``TaskStore`` 没有状态变更回调，journal 的镜像在「有人观察」时写入
  （jobs 详情、列表与监控页都是轮询入口，写入有界）。队列侧终态是粘性的，迟到的非终态写不会
  把状态往回带，重复写幂等。**准入上限与 ``queued_ahead`` 同源**（都读镜像的待排行），
  因此两者永不矛盾。
* **重复的模型类是真 bug**：fork 侧 ``api_server.ErrorDetail`` / ``FileParseInfo`` 与
  ``mineru.tasks.contracts`` 的同名模型是两个类。``GET /v1/tasks/{id}`` 在真实运行时直接 500
  （pydantic 要求 tasks 侧模型）。归一在唯一出口 ``ExecutionStore.snapshot()``：错误与 parse
  信息转成 tasks 模型，``tier`` 从执行请求补，jobs 投影再按词表裁掉。错误信封同样收敛到
  ``mineru/parser/api_errors.py`` 一个类——否则 jobs 路由抛出的类不会被异常处理器匹配。
* **文档型产物的代价**：上游结果包在多格式时是 zip，不能当 jobs 的槽位文件，因此文档槽位一律
  由 ``collect_outputs`` 生成——多格式时文档被渲染两次（一次进结果包）。D1 只要求唯一状态机，
  不要求字节只落一次；要省这次渲染得改上游产物模型，另开决策。
* **``page_range`` 不再是已知语义差**：条目直接取上游快照里「实际解析页范围」，多文件同样正确；
  只有排队中的条目回落到任务级声明。P0 差异表里那条作废。
* **``/v1/tasks*`` 成为 fork 服务的一部分**：契约快照的路径集合按四路径更新。
* **来源策略校验的 fork 签名**：``_validate_source_policy`` 要求三个策略参数都显式传入，
  内核路径原先只传 ``allow_http_source``，任何任务一提交就 ``task_submission_failed``。
* **真实 round trip**：13 页样例 ``status=completed``、``page_range=1-13``、
  ``parser_version=4.1.7+narrative``、markdown≈636219、middle_json≈96498，``/v1/tasks/{id}``
  与 ``/monitor/state`` 同时正常。同一构建两次运行 636219，另一轮 636210（与翻转前记录的 master
  值相同）——**引擎侧存在运行间抖动，不能对外承诺逐字节一致**，跨表面一致性只断言结构与计数。
* 退役：``JobStore`` / ``_JobRecord`` / ``_run_job`` 已从 ``api_server.py`` 删除（约 -700 行），
  api-server 侧 ``mineru.queue`` 只剩 ``TaskJournal`` 用到的 ``QueueStore``。

测试面：契约快照 + 投影 + 写方向 + 内核 + journal 五套全绿；7 个受影响测试文件已改写
（``_run_job`` 直调改走 HTTP；``JobStore`` 白盒断言改走 journal / ``_jobs_view`` /
``jobs_service.is_busy``）。分支全量 **4234 passed / 0 failed / 907 skipped**。

## P1 翻转的执行清单（F1，一个原子提交）

前置件全部就位且各自带测试：内核（`api_server.py` 内 `ExecutionStore`）、fork 执行期扩展、
只读投影 `jobs_projection.py`、写方向 `jobs_bridge.py`、三项保证 `tasks/journal.py`。
剩下的确实只是装配，但**必须一次做完**，所以这里把每一处落点写死。

装配形态（实测确认，避免下次重新摸索）：

* 调用链已经是一条：`TaskStore` → `ApiTaskBackend`（`task_backend.py`）→ `ExecutionStore`。
  因此翻转**不新增**状态机，只把 jobs 路由从 `JobStore` 挪到这条链上。
* 服务门面不需要新写：`ExecutionStore` 已经带 `runtime_owner`、`_record_usage`、`shutdown`、
  并发信号量（`api_server.py` 内 3393 行起）。`JobStore` 里那套 `runtime_owner` / `usage` /
  `is_idle` / `_closing` 是重复的一份，翻转时**删除**而不是搬运。

改动点：

1. `create_app`：构造 `TaskStore(retention)` + `TaskJournal(job_db_path, max_pending)` +
   `ExecutionStore`；`include_router(build_task_router(...))`；`runtime_owner` 与
   `_model_idle_reaper` 改用 `ExecutionStore` 那份；`job_store.resume_pending()` →
   `journal.recover()`（语义已定：恢复成中断记录，不续跑）。
2. 4 条 jobs 路由：`create` 走 `jobs_bridge`（先 `journal.reserve` 拿准入，超限 `QueueFullError`
   → `429 queue_full`；再 `TaskStore.create`；失败 `journal.release`）；`get` 先查 `TaskStore`
   未命中再查 journal（跨重启可查）；`list` 合并两者按 created_at 倒序；`cancel` 走
   `TaskStore.cancel` + `journal.update`，已终态 409，未知 404。
3. 投影出口：`jobs_projection.project_job*` 替换 `JobStore.build_response`；
   `queued_ahead` 由 `journal.queued_ahead` 提供（其余情况 null）。
4. 监控：`monitor_routes` 的队列计数读 `journal.counts()`，其余仍读共享 snapshot。
5. 删除 `JobStore` / `_JobRecord` / `_run_job`，`mineru.queue` 在 api-server 侧只剩
   `TaskJournal` 用到的 `QueueStore`（doclib 不受影响，ADR-0041 D1-b 不变）。

受影响测试（实测计数）：`tests/` 内 49 处引用，7 个文件 —
`test_api_server_queue.py`、`test_api_server_layout_pdf.py`、`test_api_server_translate.py`、
`test_api_server_monitor.py`、`test_model_lifecycle.py`、`test_flash_html.py`、
`test_layout_pdf_output.py`。用到的入口只有 `JobStore(...)`、`job_store.create`、
`job_store._jobs`、`job_store.build_response`、`api_server._run_job`：前者随门面消失，
`_run_job` 的直接调用要改成走 HTTP 路由（translate / layout_pdf 两个文件是主要改写点）。

出口判据：契约快照 + 投影 + bridge + kernel + journal 五套测试全绿；全量全绿；
`test_tasks_kernel_seam.py` 的缺符号集合为空；真实 round trip 与 master 字节一致。

## P2 复核：Tasks 面差异分桶

解开 7 个上游 Tasks 测试文件的跳过后实跑：**217 passed / 111 failed**。按失败原因聚美后，
111 条其实只归为两类，而且一类占绝对多数：

| _bucket_ | 条数 | 代表断言 | 定性 |
|---|---|---|---|
| **结果包 (zip)** | ≈76 | `'application/octet-stream' == 'application/zip'`、`quality_tier_unavailable: No worker supports requested task formats` | **还没做** |
| tier 协商 / 启动校准 | ≈8 | `api_server has no attribute '_tiers_for_server_tiers'`、档位列表顺序差 | **fork 立场**（不做硬件推断） |
| Files 词表 | 4 | `KeyError: 'file_name'`（fork 是 `filename`） | 真实漂移，小 |
| `features.sources` 词表 | 1 | `{'file_id','inline','url'} == {'upload','url'}` | 已由 `task_sources` 隔开门 | 
| 其余 | ≈20 | 流式读取守卫、OpenAPI `delete` 操作、计数 | 待细看 |

两个结论：

1. **zip 结果包是单项最大的缺口，也是前面那个 503 的同一条根。** fork 的 Tasks 面现在只能交
   单个文件，多个输出格式时上游交的是 zip 结果包。`mineru/utils/zip_utils.py:zip_directory` 已经
   在 jobs 路径用了，缺的是内核路径的结果包构造与 MIME。补上它预计能一次清掉三分之二的失败。
2. tier 协商那一桶不是「没做完」，而是 fork 有意不做启动校准与硬件推断。这部分应该写成明确
   立场（要么给出与上游同形的静态 `_tiers_for_server_tiers`，要么声明这些用例属于 fork 不采
   纳的范围），不应继纭挂在一条笼统的延后理由里。

### 1d 公共文件对象的名称键跟上游（已做）

jobs 面原本把文件对象的名称键叫 `filename`，上游叫 `file_name`。按「跟上游、别攒差异」的方向改名：
公共文件对象只有 `file_name` 一个名称键，不设别名。上传对象仍是 `filename`（上游也一样）。
内部 `_FileRecord.filename` 不改——那是实现细节，不是契约。

代价按位置结算，不铺开兼容层：契约快照的 `FILE_KEYS` 改名；`doclib.services.search_svc`
两处读取容错（已持久化的历史缓存里是 `filename`，新写入是 `file_name`，这里必须两头认）。
上游 Tasks 测试里 4 条 `KeyError: 'file_name'` 随之消失。

## 待决问题

### D1-d 翻转会让 jobs 丢掉三项 fork 现有保证（已定：选项 B，见 `mineru/tasks/journal.py`）

前置切片（内核落地、fork 执行期扩展、只读投影、写方向映射）都已进分支并全绿。真要把
api-server 翻到 Tasks 内核时，实测发现 fork 的 jobs 比上游 Tasks 多三项**对外可见**的保证，
上游都没有对应物。这三项都不是实现细节，静默丢掉等于改语义，必须先定。

| 保证 | fork 现状 | 上游 Tasks | 代码位置 |
| --- | --- | --- | --- |
| 记录跨重启可查 | 队列 DB 是唯一事实源；重启时 running → `failed(server_restarted)`，pending 等 `resume_pending` 重新入队，旧 job 仍然查得到 | 内存 `TaskStore` + 临时目录，重启后 task/job ID 直接 404 | `JobStore._recover_interrupted` / `resume_pending` |
| 排队准入 429 | `max_pending=100`，超了返回 `429 queue_full`（`rate_limit_error`） | 只有并发信号量，没有待排上限，也就没有这条错误路径 | `JobStore.__init__` / `create` |
| 排队可见性 | `queued_ahead`（queued 状态下为整数）+ 监控页的 `queue{pending,running}` | 无队列概念，`queued_ahead` 恒为 null | `JobStore.build_response` |

监控页的 `queue` 计数可以改读 `TaskStore`（仍然单一来源，ADR-0036 不变），这条不阻塞。
阻塞的是前两条：一个改「重启后还查不查得到」，一个改「过载时报不报错」。

三个选项：

- **A 接受上游语义**：jobs 变内存态，ID 不跨重启，没有 429，`queued_ahead` 恒 null。
  最贴近上游、冲突面最小，但要改 fork 的用户文档，且丢掉过载准入。
- **B 给 TaskStore 加只读 journal（推荐）**：新文件 `mineru/tasks/journal.py`，在
  create／取消／终态时镜像到同一份 SQLite，启动时把重启前 running 的记录标成
  `failed(server_restarted)` 供查询；准入上限也留在 journal 层。语义保住，代价是多一个
  fork 独有文件，以及 pending 重排（恢复即入队）不复现——恢复出来的是「已中断」的记录，
  不是续跑。因为它是**新文件而不是改上游文件**，同步冲突面仍然很小。
- **C 只做记录保留**：journal 只保留记录不做准入，429 与 `queued_ahead` 按 A 处理。

推荐 B：它把 fork 的两条保证留在一个上游没有的新文件里，既不改上游 contract，也不在
`api_server.py` 这种冲突热点里长驻留。C 是折中，A 只适合我们愿意正式宣布「解析作业不再
跨重启」。


### D1-d 实施校准（F1 之后）：启动扫的是**非终态行**，不只是 running

上面的选项 B 写「启动时把重启前 running 的记录标成 `failed(server_restarted)`」。落地后发现不够：
TaskStore 是内存态，重启前「已接单但未开始」的作业留下的 pending 镜像行同样没有执行体，而
非终态行不会被 retention 回收，又继续计入 `pending_count`——反复重启会把 429 准入吃死。
因此 `TaskJournal.recover()` 扫 `running` 与 `pending` 两类，都标 `failed(server_restarted)`（错码
相同，描述分开），仍不做 pending 重排续跑。选 B 时那句「恢复出来的是已中断的记录，不是
续跑」因此适用范围更大：待排的作业也一样。详见 `upstream-behavior-review.md` 的同名小节。

- 上游同步方向重新一致：Router、客户端、doclib 与 api-server 说同一种异步协议。
- jobs 表面长期保留（D1-a），但只是一个只读投影；进度只有 `TaskStore` 一个来源。
- `mineru/queue` 的职责收窄到 doclib 与批处理，D2 收口时再决定是否退役。（D-14 S2/S3 的结果：
  doclib 已退出，退役问题变成 jobs 侧要不要无队列模式——backlog D-18。）
