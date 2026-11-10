# 共享任务队列

状态: Draft
读者: 解析内核开发者、服务部署者、批处理开发者
范围: `mineru.queue` 的架构、任务模型、类型隔离、生命周期、迁移与运维
非目标: 重新定义解析 tier；REST API 字段级规格（见 [api/](api/)）
来源: P0–P4 队列实现

## 1. 定位

`mineru.queue` 是 **fork 独有模块**（上游 MinerU 4.1.7 树里没有 `mineru/queue`；引入提交 `fbcc5257`）：
一个**进程无关的持久任务队列**，任意数量的进程（Tasks 日志、独立 worker、CLI）可以提交、领取、
观察同一个队列数据库。对接入它的消费方来说，它是任务生命周期的**唯一事实来源**——生命周期由
队列承载，而不是各消费方各自的表。

例外是 doclib：它用 `parses` 表自己排队，不接入本队列（§5）——这一点与上游一致，上游 doclib
也是 `ParseQueueService` + `ParseExecutionService` 直接对 `parses` 表排队。doclib 的代码不导入本
模块，因此队列后端开不开、文件在不在，都不影响 doclib 工作。

引用面是收在一起的（D-14 S3）：除本包以外只有三个模块可以导入 `mineru.queue` ——
`mineru/tasks/journal.py`（jobs 的镜像存储与准入）、`mineru/kit/commands/queue.py`（运维 CLI）、
`mineru/monitor/snapshot.py`（CLI 本机快照的只读回退）。`api_server` 以前直接从这里面取
`QueueFullError` 和默认库路径，现在两者都从 `mineru.tasks.journal` 拿（`default_job_db_path()`），
所以整个服务侧只有 journal 一个模块引用队列——换后端或抬成可选后端只需改那一个文件。
`tests/unittest/test_tasks_architecture.py` 按这份清单做静态门禁，防上游同步把
`from ..queue import …` 重新带回 api-server，也防新代码把共享队列当第二个状态机接上。

队列本身只负责**存储、排序、领取、终结**；`payload` 是提交方拥有的不透明 JSON 对象，队列不理解其内容。

```
                                       ┌──────────────────────────────┐
  ┌──────────────┐  submit parse_job   │        ~/.mineru/queue.db    │
  │ Tasks 日志    │──────────────────▶│   (SQLite, 单文件, WAL)      │
  │tasks/journal │  仅 parse_job       │    parse_job ──▶ claim       │
  └──────────────┘                     └──────────────┬───────────────┘
                                                      ▼
                                       api_server 的 worker 池 / 独立 worker / CLI

 doclib server ── 不参与本图：它的队列就是自己的 parses 表（见 §5）
```

> 两条说明：① doclib 曾经是第二个提交方（把 `parses` 行镜像成 `parse` 任务），D-14 关掉了
> 这条路，旧的镜像实现已删除；② 提交方是 `mineru/tasks/journal.py` 的 `TaskJournal`，不是
> 已经退役的 `JobStore`（ADR-0041 F1；准入与跨重启记录都在日志里）。

## 2. 存储

- 单文件 SQLite，默认路径 `${MINERU_HOME:-~/.mineru}/queue.db`（`default_queue_db_path()`）。
- 单表 `tasks`，每操作一个短事务；`claim` 用 `UPDATE … WHERE status='pending' RETURNING id` 原子领取，多进程并发下每个任务恰好被一个 owner 赢得。
- 时间戳为 epoch 毫秒（`created_at` / `started_at` / `done_at` / `locked_at`）。
- 队列不是独立服务：没有进程、端口或 compose 文件。"重启"只是重新打开同一个文件。因此**不存在 `docker/compose.queue.yml`**——早期方案中"独立 queue 服务 + Redis"的设想已被本设计取代。

## 3. 任务模型

`QueueTask` 字段：

| 字段 | 说明 |
|------|------|
| `id` | 任务 id；提交方可显式指定（`task_id`），否则随机生成 |
| `type` | 任务类型（见 §4），领取与统计的隔离维度 |
| `status` | `pending` / `running` / `done` / `failed` / `canceled` |
| `priority` | 整数，越大越先被领取 |
| `payload` | 提交方不透明 JSON 对象 |
| `result` | 终结时的 JSON 结果（`complete` 写入） |
| `error_code` / `error_msg` | 失败原因（`fail` 写入） |
| `lock_owner` / `locked_at` | 当前持有者与其领取时间 |

状态机：

```
              submit
                │
                ▼
            pending ──────────────▶ canceled
                │  claim(owner,type)        ▲
                ▼                           │ cancel
            running ──complete──▶ done    │
                │                         │
                └─────fail─────▶ failed ──┘
```

- `complete` / `fail` 只作用于 `running` 任务（`WHERE id=? AND status='running'`），对已取消任务是 no-op。
- `cancel` 可作用于 `pending` 或 `running` 任务。
- `reclaim_stale()` 把锁超时的 `running` 任务退回 `pending`（由 `queue/worker.py` 的 worker 池在领取前
  调用；doclib 不经过这里）。

## 4. 任务类型与隔离

共享队列按 `type` 隔离消费：

| type | 提交方 | 消费者 | payload 约定 |
|------|--------|--------|--------------|
| `parse_job` | `mineru/tasks/journal.py` 的 `TaskJournal`（生产路径走 `update()` → `update_payload(task_type="parse_job")`；`reserve()` 只在测试与 `mineru-kit queue` 里用） | （无）——执行在 Tasks 内核，worker 池不领取它 | `{v:1, job_id, status, tier, output_formats, file_names, …}`（只固化接单当时能确定的字段，**不足以重放请求**，所以不续跑） |
| `parse` | （无）——曾经的 doclib 复合服务已删除 | （无）——存量任务无人领取 | `{v:1, parse_id, sha256, tier, page_range, privacy}` |

隔离规则：

- `claim(owner, task_type)`：消费者只领取自己的类型，不会偷走对方的任务。
- `list(task_type=…)`：观察端按类型过滤（V1 的列表/usage/重启恢复只处理 `parse_job`）。
- `queued_ahead(id)`：只统计**同类型**的前序 pending 任务，排队位置不受其他类型影响。
- 不加过滤的 `list()` / `counts()` 是全队列视图，供 `mineru-kit queue status` 使用。

## 5. 消费方集成

### V1 API server（`mineru/parser/api_server.py`）

- 准入与记录由 `mineru/tasks/journal.py` 的 `TaskJournal` 承担：接单走 Tasks 的 `TaskStore`，镜像由
  `journal.update()` → `queue.update_payload(..., task_type="parse_job")` 落盘；pending 达到
  `max_pending`（100）时抛 `QueueFullError`，路由侧转成 429 `queue_full`；`api_server` 不再自己持有
  jobs 存储（ADR-0041 F1）。行类型必须由写入方显式传入：旧 `update_payload` 把 `type` 写死成队列
  默认的 `record`，而 journal 按 `parse_job` 过滤，准入、恢复、回收与列表会一起失效（见
  `upstream-behavior-review.md`）；迁移 2 把带 `payload.job_id` 的历史行补成 `parse_job`。
- worker 池用 `WorkerPool` + `claim` 领取任务并执行 `parse_async`。
- 重启恢复：`api_server` 启动时走 `jobs_service.recover()` → `TaskJournal.recover()`，把重启前**非终态**的
  镜像记录（`running` 与尚未开始的 `pending`）都标成 `failed(server_restarted)` 供查询、**不**续跑；该原因通过镜像详情合成的 `files[].error` 下发到 HTTP（D-19），客户端不必读镜像载荷；
  锁超时的 `running` 任务则由 worker 池领取前的 `reclaim_stale()` 退回 pending（ADR-0041 F1：状态机在
  TaskStore，日志只负责准入与跨重启记录）。pending 镜像行必须一起扫：否则它既不会被执行，也不会
  被 retention 回收，还会一直占 `max_pending` 的准入名额。
- 所有恢复/列表/usage 路径都带 `task_type="parse_job"` 过滤，**不触碰存量的 `parse` 任务**。

### doclib（队列就是自己的 `parses` 表）

> **D-14 收口后的现状**：doclib server **完全不参与共享队列**。入口组装平级的 `IngestService` +
> `ParseQueueService` + `ParseExecutionService`，**`parses` 表就是队列**：`request_parse` 写 pending
> 行，`acquire_task` 直接对它做原子抢占（优先级 + 过期锁重取），执行器只消费已抢占的行。
> `tests/unittest/test_doclib_architecture.py` 里有一条静态门禁拦住 `mineru/doclib` 下的任何模块
> 导入 `mineru.queue`，防止旧的镜像实现以另一种形式回来。

- 队列表与领域表是**同一张表**，不存在双写，也不存在 `parse_<id>` 这类跨存储派生 id。
- 提交点没有待排上限：原复合服务经共享队列的 `max_pending=100` 产生的 `queue_full` 错误已随之
  消失（上收与否属于产品决定，已记在 backlog）。
- 启动恢复：`parsing` 行就地 `failed(server_restarted)` 并解除锁；`pending` 行保持 pending，
  不自动续跑。不再有 `backfill_queue()` 这一步——pending 行本来就是排队中的任务。
- 存量 `parse` 任务：升级到本轮后不会再被领取，也不会影响 `parse_job`；需要清理时用
  `mineru-kit queue cancel <task-id>`（见 §7）。

### 独立 worker

`WorkerPool` 提供通用的"领取-执行-终结"循环（`TaskHandler` 回调），可被任何进程用于消费指定类型的任务。

> 现状（D-14 S3 核实）：`claim` / `reclaim_stale` / `WorkerPool` 目前**没有生产调用方**——
> api-server 的执行已走 `TaskStore`（ADR-0041 F1），doclib 走 `parses` 表。它们作为批处理接入点
> 保留（有 `test_queue_worker.py` 看着），但不属于任何服务启动路径；不要把它当作现役队列证据。

## 6. 迁移

- **V1 接入（P2）**：`jobs` 表整体替换为 `parse_job` 队列任务；旧 `pending` 行由 `resume_pending` 重新入队。
- **doclib 接入（P3）已被 D-14 收回**：镜像方案没有保留 schema 变更，因此收回也不需要迁移；
  存量 `parse` 任务原地保留，不再有消费者。
- 队列文件是向前兼容的：旧版本进程打开新文件只会看到不认识的 `type`，而类型隔离保证它们不会领取或误改这些任务。

## 7. 运维

`mineru-kit queue` 提供只读观察与取消（见 [mineru-kit queue](cli/mineru-kit-queue.md)）：

```bash
mineru-kit queue status              # 深度、按状态统计、pending/running 明细
mineru-kit queue status --json      # 机器可读
mineru-kit queue status --type parse  # 只看存量的 doclib 解析任务（D-14 之后不再新增）
mineru-kit queue cancel <task-id>   # 取消 pending/running 任务
```

队列文件损坏或需要重置时直接删除 `queue.db`（未终结任务丢失，与删除任何本地数据库等价）。

## 8. 不变量

1. 每个任务在任意时刻至多有一个 `lock_owner`；领取是原子的。
2. 消费者只领取/终结自己类型的任务；跨类型操作只出现在无过滤的全局视图中。
3. `payload` / `result` 对队列不透明；队列代码不解析、不校验其内容。
4. 队列没有后台进程：没有"队列服务宕机"这种故障模式，只有文件。
5. 终结（`done`/`failed`/`canceled`）不可逆；重做工作 = 提交新任务。