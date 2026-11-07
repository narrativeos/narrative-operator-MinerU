# 共享任务队列

状态: Draft
读者: 解析内核开发者、服务部署者、批处理开发者
范围: `mineru.queue` 的架构、任务模型、类型隔离、生命周期、迁移与运维
非目标: 重新定义解析 tier；REST API 字段级规格（见 [api/](api/)）
来源: P0–P4 队列实现

## 1. 定位

`mineru.queue` 是 MinerU 的**进程无关持久任务队列**：任意数量的进程（V1 API server、doclib server、独立 worker、CLI）可以提交、领取、观察同一个队列数据库。它是排队工作的**唯一事实来源**（single source of truth）——任务的生命周期（等待、领取、运行、终结）由队列承载，而不是各消费方各自的表。

队列本身只负责**存储、排序、领取、终结**；`payload` 是提交方拥有的不透明 JSON 对象，队列不理解其内容。

```
┌────────────┐  submit   ┌──────────────────────────────┐
│ V1 JobStore │──────────▶│                              │
└────────────┘  parse_job │        ~/.mineru/queue.db    │
┌────────────┐  submit    │   (SQLite, 单文件, WAL)      │
│ doclib     │──────────▶│                              │
│ ParseService│           │  parse ─┐  parse_job ─┐    │
└────────────┘            │          │ claim 隔离    │    │
      ▲                   └──────────┼──────────────┘    │
      │ claim/complete/fail          ▼                   │
      └──────────────────  WorkerPool / 各消费者          │
```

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
- `reclaim_stale()` 把锁超时的 `running` 任务退回 `pending`（V1 与 doclib 在启动/领取前调用）。

## 4. 任务类型与隔离

共享队列按 `type` 隔离消费：

| type | 提交方 | 消费者 | payload 约定 |
|------|--------|--------|--------------|
| `parse_job` | V1 `JobStore.create` | V1 API server 的 worker 池 | `{v:1, job_id, files, tier, output_formats, …}`（原始 API 请求，重启后可重新执行） |
| `parse` | doclib `ParseService`（`request_parse` / 入库） | doclib server 的 parse worker | `{v:1, parse_id, sha256, tier, page_range, privacy}` |

隔离规则：

- `claim(owner, task_type)`：消费者只领取自己的类型，不会偷走对方的任务。
- `list(task_type=…)`：观察端按类型过滤（V1 的列表/usage/重启恢复只处理 `parse_job`）。
- `queued_ahead(id)`：只统计**同类型**的前序 pending 任务，排队位置不受其他类型影响。
- 不加过滤的 `list()` / `counts()` 是全队列视图，供 `mineru-kit queue status` 使用。

## 5. 消费方集成

### V1 API server（`mineru/parser/api_server.py`）

- `JobStore.create` → `queue.submit("parse_job", payload)`；pending 达到 `max_pending` 时返回 429 `queue_full`。
- worker 池用 `WorkerPool` + `claim` 领取任务并执行 `parse_async`。
- 重启恢复：启动时 `reclaim_stale()` + 将重启前 `running` 的 `parse_job` 标记 `failed`（无法安全续跑）；`pending` 任务由 `resume_pending()` 重新入队（payload 保留原始请求）。
- 所有恢复/列表/usage 路径都带 `task_type="parse_job"` 过滤，**不触碰 doclib 的 `parse` 任务**。

### doclib（`mineru/doclib/services/parse_svc.py`）

> **D-14 S1 之后的现状**：doclib server 已经不再向共享队列提交或领取 `parse` 任务。服务入口
> 组装的是平级的 `ParseQueueService` + `ParseExecutionService`，**`parses` 表就是队列**
> （`acquire_task` 直接对它做优先级抢占与锁超时重取）。下面这组队列镜像行为属于 legacy
> `ParseService`：它仍在树里、仍被 `tests/unittest/test_doclib_queue_integration.py` 覆盖，但已不被
> 生产代码引用。已入队的历史 `parse` 任务不会被任何 doclib 消费者领取；是否退役 legacy
> `ParseService` 与把 `mineru/queue` 抬为可选后端，分别是 D-14 的 S2 / S3（见
> [upstream-behavior-review](upstream-behavior-review.md) 的 D-14 一节）。

- `parses` 表保留领域列（sha256/tier/page_range/privacy/via/…），**生命周期完全委托队列**；两表通过派生任务 id `parse_<parses.id>` 1:1 镜像，不新增 join 表，也不新增 `parses` 列。
- `request_parse` / 入库 → `queue.submit("parse", …, task_id="parse_<id>")`；队列满时行标 `failed(queue_full)`。
- `acquire_task` = `reclaim_stale()` + `claim(owner, "parse")` + 镜像 UPDATE。
- 成功 → `queue.complete`；失败 → `queue.fail`（worker 异常路径走 `ParseService.fail_task`）。
- 启动恢复：`backfill_queue()` 一次性幂等迁移旧库遗留的 `pending` 行；重启前 `running` 的 parse 任务标 `failed(server_restarted)` 并镜像行。

### 独立 worker

`WorkerPool` 提供通用的"领取-执行-终结"循环（`TaskHandler` 回调），可被任何进程用于消费指定类型的任务。

## 6. 迁移

- **V1 接入（P2）**：`jobs` 表整体替换为 `parse_job` 队列任务；旧 `pending` 行由 `resume_pending` 重新入队。
- **doclib 接入（P3）**：无 schema 迁移（派生 id 设计不需要新列）；`backfill_queue()` 在服务启动时把遗留 `pending` 行提交一次（已存在则跳过，幂等）。
- 队列文件是向前兼容的：旧版本进程打开新文件只会看到不认识的 `type`，而类型隔离保证它们不会领取或误改这些任务。

## 7. 运维

`mineru-kit queue` 提供只读观察与取消（见 [mineru-kit queue](cli/mineru-kit-queue.md)）：

```bash
mineru-kit queue status              # 深度、按状态统计、pending/running 明细
mineru-kit queue status --json      # 机器可读
mineru-kit queue status --type parse  # 只看 doclib 的存量解析任务（D-14 S1 后不再新增）
mineru-kit queue cancel <task-id>   # 取消 pending/running 任务
```

队列文件损坏或需要重置时直接删除 `queue.db`（未终结任务丢失，与删除任何本地数据库等价）。

## 8. 不变量

1. 每个任务在任意时刻至多有一个 `lock_owner`；领取是原子的。
2. 消费者只领取/终结自己类型的任务；跨类型操作只出现在无过滤的全局视图中。
3. `payload` / `result` 对队列不透明；队列代码不解析、不校验其内容。
4. 队列没有后台进程：没有"队列服务宕机"这种故障模式，只有文件。
5. 终结（`done`/`failed`/`canceled`）不可逆；重做工作 = 提交新任务。