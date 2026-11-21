# ADR-0045: 独立 VLM 服务的空闲显存归还

- 状态: Accepted（vLLM 部分已落地；LMDeploy／MLX 仍按现状，保留重开条件）
- 日期: 2026-11-21（裁决与实现同日）
- 关联: [ADR-0017](./0017-mineru-kit-api-server-command.md)、[ADR-0018](./0018-mineru-kit-vlm-server-command.md)、[ADR-0036](./0036-monitor-shared-snapshot.md)、[config](../config.md)、[cli/mineru-kit-api-server](../cli/mineru-kit-api-server.md)、[cli/mineru-kit-vlm-server](../cli/mineru-kit-vlm-server.md)、[backlog D-34](../backlog.md)

## 背景

`model.idle_ttl_s`（默认 300s）的空闲收割器只作用于**它自己所在的进程**：api-server 队列空闲满 TTL
后调用 `mineru.model.runtime.lifecycle.unload_idle_models()`，卸载本进程缓存的 VLM 运行时与本地
Hybrid 模型，再回收框架缓存，下一个请求经惰性构造路径重新加载。

默认部署（`./setup.sh` 的 `api` 模式、`mineru/kit/launch.py`）把 VLM 权重放在**独立的
`mineru-kit vlm-server` 进程**里，api-server 以 http-client 通过 `--vlm-server-url` 访问它。这条链路
上 api-server 进程内没有 VLM 权重可卸载，vLLM 预分配的显存也没有任何回收路径。现有文档承认了这个
边界但没有给出绕过它的方法（`docs/next/cli/mineru-kit-api-server.md`：「独立 `vlm-server` 进程
（vLLM / LMDeploy / MLX）的显存不由此回收」）。

本 ADR 回答：**这份显存要不要归还、由谁归还、代价是什么**。

## 事实（2026-11-21 本机实测，两张 RTX 3090）

线上服务已空闲约 19 小时（队列最后一条 job 是 11-20）：

| 进程 | 形态 | 显存 |
|---|---|---|
| `mineru-kit api-server`（pid 1921205） | http-client + 本地 Hybrid | 366 MiB（CUDA context，进程不死取不回来） |
| `VLLM::EngineCore`（pid 1921384，vlm-server 的子进程） | `--gpu-memory-utilization 0.4` | **9310 MiB** |

同一时刻 `GET :8401/monitor/state` 同时给出 `model_status: "unloaded"`、`model_idle_ttl_s: 300` 与
`gpu.devices[0].memory_used_mib: 10085`；收割器日志（`/tmp/mineru-restart.log:2526`）是

```
Idle model unload complete: vlm=0 local=5
```

**本进程的卸载链路是通的**（5 个本地模型被卸载，api-server 只剩 CUDA context），缺的是 VLM 服务那
一份。监控页因此自相矛盾：它说已卸载，显存一条没降。

### 顺带修掉的第二个缺口（本轮已落地）

`mineru/model/runtime/memory.py:clean_memory()` 原先 `empty_cache()` 之后才 `gc.collect()`。显存块要
先经 Python 回收才会进入框架的缓存分配器，`empty_cache()` 才可能把它交还驱动；顺序反过来，靠循环
引用收尾的模型（完整 `HybridLocalModelContext`）会把已经无人引用的缓存永久留在进程里。空闲卡上走
真实路径（`HybridLocalModelContextSingleton` + `unload_idle_models()`）实测：

| 阶段 | allocated | reserved |
|---|---|---|
| 加载后 | 217 MiB | 296 MiB |
| 修之前：卸载之后 | 0 MiB | **296 MiB** |
| 修之后：卸载之后 | 0 MiB | **0 MiB** |

### vLLM sleep 语义实测

第二张卡上按 fork 的 `mineru-kit vlm-server` 起 vLLM 0.28（MinerU2.5-Pro-2605-1.2B，
`--gpu-memory-utilization 0.2 --enable-sleep-mode`）：

| 动作 | 结果 | 耗时 |
|---|---|---|
| 常驻 | EngineCore 4472 MiB | — |
| `sleep(level=1)` | **842 MiB**（vLLM 自报 `freed 3.54 GiB, 0.85 GiB still in use`） | 1.59s |
| 睡眠中的 `GET /v1/models` | 200（**健康探测区分不出睡着**） | — |
| 睡眠中的 `POST /v1/chat/completions`（不加干预） | **一直挂着**，15s 无响应 | — |
| `wake_up()` | 3942 MiB | 0.83s |

另外三条对方案有决定性的事实：

1. vLLM 的 HTTP `/sleep`、`/wake_up`、`/is_sleeping` **只在 `VLLM_SERVER_DEV_MODE=1` 下存在**
   （`vllm/entrypoints/openai/api_server.py:225` → `register_vllm_dev_api_routers`）。不加该变量时
   三条路由一律 404；加了会一并暴露 `/rpc`、`/cache/*`、`/server_info`，并打印
   `SECURITY WARNING: Development endpoints are enabled! This should NOT be used in production!`。
   我们的 `vlm-server` 默认 `--host 0.0.0.0`。
2. **睡眠中的引擎不会自己醒来**：请求不会触发唤醒，只会排队。唤醒必须发生在推理之前。
3. `sleep` 的 `mode` 默认 `abort`，会把在飞请求整批 abort（`vllm/v1/engine/core.py:829`：`wait`
   才允许在飞请求收尾）。

LMDeploy 与 MLX 没有等价语义（没有 sleep/wake，`--cache-max-entry-count` 只在启动时生效）。

### sleep level 1 与 level 2 的代价（fresh 进程分开测）

文档把 level 2 描成「丢弃权重、唤醒时重载」，实测在 vLLM 0.28 上看不到这个差别，因此不能拿它当「省
内存的开关」：

| 度量 | 常驻 | sleep level=1 | sleep level=2 |
|---|---|---|---|
| EngineCore 显存 | 3946 MiB | 842 MiB | 842 MiB |
| EngineCore RSS | 2.51 GiB | **5.91 GiB**（+3.4 GiB） | 2.51 GiB（不变） |
| `wake_up` 耗时 | — | 0.77s | **0.03s** |

显存收益两个 level 相同。level 1 的代价是睡眠期间多占约 **3.4 GiB 宿主内存**（本模型 1.2B）；
level 2 不额外占，但它的 wake 只花 0.03s——把 2.4 GiB 权重重新装回显存的物理下限就远高于此（PCIe
4.0 x16 理论上限约 32 GB/s，即至少 0.1s；vLLM 冷启动加载这份权重是秒级），说明这条路径**没做我们
以为的重载**。日志也只给出 `wake up tags {'weights', 'kv_cache'}` 在 0.02s 完成。**因此不推荐把
level 2 做成产品开关**：它省下的内存不明来源，唤醒后的权重正确性未验证（本轮用纯文本提示试做对照，
但该模型在无图提示下本身输出退化，不能当证据）。要用 level 2 必须先拿真实页面解析的产物 diff 验证
正确性。

## 需要裁决的四件事与当前结论

1. **唤醒延迟预算**：第一份任务多等约 1s。→ **已接受**（2026-11-21，实测 0.77–0.90s）。
2. **谁发 sleep / 谁发 wake**：由 vlm-server 自己拥有（middleware），见下一节。→ 本 ADR 推荐。
3. **权重是否常驻宿主内存**：level 1 多占约 3.4 GiB；level 2 不占但唤醒语义存疑。→ 本 ADR 推荐
   只用 level 1 且不做出开关（见实测表）。
4. **跨引擎统一性**：vLLM 才有的 sleep 是否值得单独一条路径，还是统一走 supervisor 停/起进程。→
   **仍待定**；不阻塞 vLLM 这条先行。

## 建议方案：VLM 服务自己拥有显存，vLLM 用 ASGI middleware 落地

vLLM 的 `serve` 支持 `--middleware <module.Class>`，会把我们的类装进它自己的 app
（`vllm/entrypoints/openai/api_server.py:314-320`，类走 `app.add_middleware()`）。由 fork 提供这个
类，显存的归属就回到真正握着它的那个进程，**api-server 一行都不用改**。

1. `mineru/kit/vlm_server/vllm_server.py`：vLLM 引擎默认追加 `--enable-sleep-mode` 与
   `--middleware mineru.model.vlm.idle_sleep.VlmIdleSleepMiddleware`，并提供显式关闭入口
   （第三方端点、不想改变分配器的场景）。不开 `VLLM_SERVER_DEV_MODE`，不暴露 dev 路由。
2. 新模块 `mineru/model/vlm/idle_sleep.py`：纯 ASGI middleware，两件事——
   - 请求进来时，若 `app.state.engine_client.is_sleeping()` 为真先 `wake_up()` 再交给 vLLM；
   - 后台任务发现「VLM 活动」停止满 TTL 后 `sleep(level=1, mode="wait")`。
   TTL 由 `MINERU_MODEL_IDLE_TTL_S` 提供（`add_middleware()` 不接受额外 kwargs，只能走环境；launcher
   已经会把它传进子进程），level 与 mode 写死 `1` / `wait`。
3. **活动口径只数真正用到 VLM 的请求**：`/v1/chat/completions` 等活动路径算活动，`/v1/models`、
   `/health`、`/metrics` 不算。这条不是可选优化——监控页每 2s 轮询一次 `GET :8402/v1/models`
   （`mineru/monitor/snapshot.py` 的服务探测），按「任何 HTTP 活动」计时的实现永远不会睡。
4. api-server 的空闲收割器保持现状：只管本进程的模型。两个进程各自归还自己那份显存，不去做跨进程
   的「谁通知谁」。
5. 监控面补齐：`/monitor/state` 的 `models.status` 需要能表达远端 VLM 的 `resident` / `sleeping`。
   远端 http-client **没有**引擎健康探测（`mineru_vl_utils` 的 http client 不提供 `probe_health`，
   走的是基类 `UnsupportedError`），当前唯一的远端信号就是监控页那个 `/v1/models` 200——它区分不了
   睡着，所以要单独取。

### 该方案的实测验证

用一份等价探针（一次性脚本，不入仓；非 ASGI 分支直接下传，`http` 分支先 `is_sleeping()` 为真则
`wake_up()`，另起一个后台任务在静默满 20s 后 `sleep(1, "wait")`）跑通整条链路，启动参数只多了
`--enable-sleep-mode --middleware <探针模块>.IdleSleep`，全程 `VLLM_SERVER_DEV_MODE` 未设置：

| 观察 | 实测 |
|---|---|
| 空闲窗口结束后自动 sleep | 日志 `[probe] slept after idle window`，显存 4472 → **842 MiB** |
| 睡眠中直接打一发 chat completions | `HTTP 200`，总耗时 **0.90s**（其中唤醒 0.84s），无需客户端配合 |
| 唤醒后的常规请求 | 0.031s / 0.032s / 0.030s，**middleware 无可见开销** |
| 安全性 | 服务日志中 dev 端点告警出现 0 次 |

### 替代方案

- **A. 什么都不做**（现状）：语义诚实，代价是 GPU 在 19 小时空闲里被 9.3 GiB 占着，
  `model.idle_ttl_s` 的承诺只兑现了一半。
- **A′. dev 路由 + 客户端唤醒**：api-server 执行前调 `/wake_up`、reaper 调 `/sleep`。实测数据相同，
  但必须打开 `VLLM_SERVER_DEV_MODE=1`（暴露 `/rpc`、`/cache/*`，只能绑回环），并给 api-server 增加
  执行前钩子与一条跨进程控制语义。多付安全与复杂度，换不到额外能力。
- **B. 由 api-server 计时发 sleep**：空闲信号在 api-server，但唤醒仍需另一个入口，两处计时互不知情；
  且 router 形态下多个 api-server worker 共用一个 vlm-server 时会互相打断。
- **C. supervisor（`launch.py`／desktop／router）停起进程**：显存归还最彻底（连 CUDA context 一起），
  且 vLLM／LMDeploy／MLX 统一；代价是冷启动 30–60s，并且 api-server 没有进程管理能力，唤醒需要新增
  一条 supervisor ← 服务的反向控制通道。它是 LMDeploy/MLX 目前唯一可行路径，作为通用方案架构成本明显
  高于 middleware 方案。
- **D. 改用 `--vlm-engine inline`**：权重回到 api-server 进程，现有收割器就能释放，代价是放弃 vLLM
  吞吐，不适合当默认。

## 影响

- 代码面：`mineru/kit/vlm_server/vllm_server.py`（追加两个参数与关闭入口）、
  `mineru/model/vlm/idle_sleep.py`（新 leaf）、`mineru/monitor/`（状态选形）、
  `docs/next/config.md` 与两份 CLI 文档。api-server 执行路径**不改**。
- 用户体验：空闲后的第一份 standard/advanced 任务多约 **1s**（**已接受**，2026-11-21），且不再加
  逐请求的开关或预计费；写入任务阶段计时以便归因。宿主内存代价按实测：**睡眠期间多约 3.4 GiB**
  （level 1，1.2B 模型），唤醒后不释放回宿主（实测 RSS 从 2.51 → 5.91 GiB 后不再回落）。
- 兼容性：第三方 VLM 端点走不到这条路径（我们没有对非 fork 启动的 vLLM 注入参数的义务），行为不变；
  flash/basic 档不受影响；`--data-parallel-size > 1` 时每个 API server 进程各有一份 middleware，
  sleep/wake 幂等但**未实测**。
- 待验证的未知：`mode="wait"` 在有在飞请求时的实际收尾行为（本轮只做了静态确认）；多副本；监控页
  轮询与活动口径的组合。

## 后续动作

- 已落地：`clean_memory` 回收顺序修复 + 顺序回归测试（`tests/unittest/test_runtime_device.py`，
  commit `a2683675`）。已重启验证：basic 任务后 api-server 从 640 MiB 降到 **346 MiB**，日志
  `Idle model unload complete: vlm=0 local=3`。
- **已裁决（2026-11-21）**：接受唤醒延迟约 1s（实测 0.77–0.90s），不逐任务加开关；level 固定 1，
  不做 level 2 开关。跨引擎统一性按方案 A：vLLM 先落地，LMDeploy／MLX 维持现状并在 CLI 文档写明。
- 已落地（本 ADR 的 1–5）：
  - `mineru/model/vlm/idle_sleep.py`：休眠循环在 vLLM 的 `lifespan.startup.complete` 处装配——拿
    首个请求当触发条件恰好会让空转的服务永不休眠；活动口径排除健康与状态路径；在飞计数加
    `mode=wait` 双重保护；唤醒失败返回 503 且不转发；没有 sleep 协议时完全直通；连错三次即停。
  - `mineru/kit/vlm_server/vllm_server.py`：默认追加 `--enable-sleep-mode` 与自有 `--middleware`；
    调用方显式给了就不重复追加；`MINERU_VLM_IDLE_SLEEP=0`、macOS CPU 模式、`MINERU_VLLM_DEVICE`
    三种情形不接管。不开 `VLLM_SERVER_DEV_MODE`，不暴露 dev 管理路由。
  - 监控面：middleware 自带只读 `GET /v1/idle_status`，api-server 快照透传成 `vlm` 字段
    （`resident` / `sleeping` / `unknown`），探不到就不写键，不拿默认值冒充。
  - 文档：`mineru-kit-vlm-server.md` §空闲休眠与显存归还、`mineru-kit-api-server.md` 的空闲卸载段、
    `config.md` 的 `model.idle_ttl_s`。
  - 测试：`tests/unittest/test_vlm_idle_sleep.py`（在飞保护、健康轮询不算活动、唤醒失败不转发、
    不支持时直通、参数不重复追加、TTL 只有一个来源）。
- 仍待定（不阻塞）：LMDeploy／MLX 的停进程路径。重开条件：这两种引擎成为常见部署，或空闲不回收
  成为实际运维痛点；先写 ADR 再动 supervisor 控制面。
- level 2 若要启用，先补「唤醒后用真实页面解析做产物 diff」的正确性用例。
