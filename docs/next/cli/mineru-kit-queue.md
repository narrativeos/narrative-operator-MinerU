# mineru-kit queue

状态: Draft
读者: 服务部署者、批处理开发者、解析内核开发者
范围: `mineru-kit queue` 的共享任务队列查看与取消
非目标: 提交新任务（提交由 V1 API 与 doclib 服务完成）；payload 编辑
来源: [共享任务队列设计](../queue.md)

## 1. 定位

`mineru-kit queue` 是共享任务队列（`${MINERU_HOME:-~/.mineru}/queue.db`）的运维入口。队列同时承载 V1 解析任务（`parse_job`）与 doclib 解析任务（`parse`），本命令提供跨类型的只读观察与取消能力。

## 2. 子命令

### `mineru-kit queue status`

显示队列深度、按状态统计与 pending/running 任务明细。

```
mineru-kit queue status
mineru-kit queue status --json
mineru-kit queue status --type parse
```

- 队列文件尚未创建时输出提示并以 0 退出（空队列不是错误）。
- 文本输出包含：队列路径、`Total` 与各状态计数、`Pending` 表（ID / TYPE / PRIORITY / CREATED）、`Running` 表（ID / TYPE / OWNER / LOCKED）。
- `--type` 只统计与列出指定类型的任务（如 `parse`、`parse_job`）。
- `--json` 输出：

```json
{
  "path": "~/.mineru/queue.db",
  "created": true,
  "total": 2,
  "by_status": {"pending": 1, "running": 1, "done": 0, "failed": 0, "canceled": 0},
  "pending": [{"id": "job_1", "type": "parse_job", "status": "pending", "priority": 5, "lock_owner": null, "error_code": null, "created_at": 1791550805995, "locked_at": null, "done_at": null}],
  "running": [{"id": "parse_9", "type": "parse", "status": "running", "priority": 0, "lock_owner": "worker-a", "error_code": null, "created_at": 1791550805984, "locked_at": 1791550805998, "done_at": null}]
}
```

时间戳为 epoch 毫秒。`payload` 与 `result` 不出现在输出中（提交方不透明数据）。

### `mineru-kit queue cancel <task-id>`

取消 `pending` 或 `running` 任务（置为 `canceled`）。

- 任务不存在：退出码 1，`Task not found: <id>`。
- 任务已终结（`done` / `failed` / `canceled`）：退出码 1，提示当前状态。
- 队列文件尚未创建：退出码 1。
- 取消 `running` 任务只改队列状态；持有者进程若稍后尝试 `complete` / `fail`，队列会因状态守卫而 no-op。

## 3. 边界

- 本命令不提交任务、不修改 `payload`、不调整 `priority`（提交流程归 V1 API 与 doclib 服务）。
- 队列文件路径跟随 `MINERU_HOME`；多服务共享同一文件时，本命令看到的是全局视图。
- 设计细节与不变量见 [共享任务队列](../queue.md)。