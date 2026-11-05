# ADR-0036: 监控页共享同一份快照

- 状态：已接受
- 日期：2026-11-05
- 相关：ADR-0038（macOS VLM 引擎 mlx）、`docs/next/cli/mineru-kit-api-server.md`、`LOCAL_START.md`

## 背景

仓库里出现了两个监控页，是两条并行工作合流时撞上的：

| | 来源 | 形态 | 数据 |
|---|---|---|---|
| `GET /monitor` | `34fdb930`（api-server 内置页） | 浏览器内联 HTML，2s 轮询 | 模型状态、队列、用量、任务详情、GPU |
| `mineru-kit monitor` | `9086a340`（CLI） | 终端文本，`--once` / `--watch` / `--json` | 服务健康、tier/features、队列、GPU |

代码不冲突（`mineru/parser/monitor_page.py` 与 `mineru/kit/monitor.py` 各自独立），但两套各自
采集同一批事实：队列计数一边读 SQLite、一边调 `JobStore.monitor_counts()`，服务可达性一边探测
端口、一边不问，模型状态只有服务端知道。这类重复判定的典型结局是两边的数字在不同时间点给出不
同答案，而用户不知道以谁为准。

## 决策

采集与判定收敛到共享层 `mineru/monitor/`，两个面都只消费它产出的快照。

```
mineru/monitor/services.py   SERVICE_PORTS / HEALTH_PATHS / probe()      ← 可达性判定只有一处
mineru/monitor/snapshot.py   collect_snapshot() / server_state()          ← 快照 schema + 判定
mineru/monitor/render.py     render_view() 无颜色文本渲染
mineru/kit/monitor.py        CLI 参数、输出方式、退出码                    ← 只这一层
mineru/parser/api_server.py  /monitor/state = server_state(collect_snapshot(进程内源))
```

- **同一 schema，不同数据源**。`SnapshotSources` 是注入点：CLI 用 `local_sources()`（端口探测 +
  队列 SQLite + `nvidia-smi` + 服务端 `/monitor/state`）；api-server 注入**进程内**的源
  （`JobStore.monitor_counts()`、`models_warm()`），因为模型与队列的权威答案在那个进程里。
- **判定只有函数定义处一份**：`normalize_queue_counts()` 统一状态词表与 `total`，
  `model_status(running, warm)` 统一 `loading` / `loaded` / `unloaded`，`probe()` 统一可达性。
- **HTTP 契约不动**：`server_state()` 把快照折算成既有的 `version` / `model_status` /
  `queue{pending,running}` / `limits` / `model_idle_ttl_s` / `tiers`，并额外附上
  `services` / `gpu` / `api` / `generated_at` / `ok` 供页面渲染。内置页因此多了服务与 GPU 信息，
  但字段是纯增，旧前端与旧测试不受影响。
- **模型状态不由 CLI 判定**。CLI 读 `/monitor/state` 转述服务端的答案 —— 是否暖机是进程内的事，
  外部猜不出来。旧版服务端不返回该字段时记 warning，不报错。

## 后果

- 队列计数只可能有一个答案：CLI 读 SQLite、服务端读 JobStore，都是同一张 `tasks` 表；
  词表由 `normalize_queue_counts()` 补齐，`total` 允许服务端显式覆盖（服务端只统计
  `parse_job` 类型）。
- `/monitor/state` 被前端每 2s 轮询，采集包一层 1s TTL 的 `SnapshotCache`，并在
  `POST /monitor/unload` 后立即失效；探测其他服务用 0.4s 短超时，不拖住轮询。
- 快照 `schema_version` 升到 2（新增 `models` 段落与 `queue.source`）。兼容需求仍限定在 Doclib
  的缓存读取边界，监控快照是实时数据，不做历史版本兼容。

## 例外：启动器保留一份 stdlib-only 的同形表

`mineru/kit/launch.py` 需要能在依赖尚未安装时被 `setup.sh` 按文件路径直接执行（`status` 也走这
条路），因此不能 `import mineru.monitor.services`。它保留一份与共享层逐键相同的端口表与健康路径
常量；`tests/unittest/test_monitor_snapshot.py::test_launcher_and_monitor_share_the_same_facts`
断言两边完全相等，漂移会立刻失败。这是数据表的重复，判定逻辑（`probe`）仍只有一份。

## 被否决的替代方案

- **只在文档里写清两个页面的分工**：回避了问题，判定仍然两套。
- **内置页只渲染 CLI 快照的 HTML 版**：会丢掉任务详情、逐文件进度与 Unload 按钮 —— 那是
  api-server 独有的进程内信息，不该为了统一而退化。
- **`mineru/parser/monitor_page.py` 依赖 `mineru/kit/monitor.py`**：parser 反向依赖 CLI 层。
- **由 CLI 自己判定模型状态**：CLI 进程里没有模型运行时，任何猜测都会与服务端答案冲突。

## 参考实现

- `mineru/monitor/snapshot.py` —— `SnapshotSources`、`collect_snapshot`、`server_state`、`SnapshotCache`
- `mineru/parser/api_server.py` —— `/monitor/state` 与 `/monitor/unload`
- `mineru/kit/monitor.py` —— CLI 参数与退出码
- `tests/unittest/test_monitor_snapshot.py`、`tests/unittest/test_api_server_monitor.py`
