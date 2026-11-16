# MinerU 本地启动说明

## 本地脚本启动（非 Docker）

本文档用于快速在本地环境启动 MinerU（不使用容器），并用根目录的 `setup.sh` 统一管理
环境与服务。

## 0. 桌面应用（个人用户推荐）

`desktop/` 提供 **Windows / macOS / Linux 三平台统一**的 Tauri 桌面客户端
（`desktop/README.md`）。桌面端只通过 V1 HTTP API 对接解析服务，API 有两种
运行方式：

- **随桌面端启动（managed，默认）**：桌面端自动完成 uv/venv/模型准备，并监管
  启动 `mineru-kit api-server`（及独立 vlm-server）。
- **独立启动（external）**：用本文档的脚本 / CLI / Docker 自行启动 API，
  桌面端在「连接设置」中切换到外部 API 并填写地址（如 `http://127.0.0.1:8401`）。

下文为 API 独立启动（脚本 / CLI）方式。

## 1. 一条命令

```bash
./setup.sh              # 默认 api：VLM 服务 + V1 解析 API
```

首次运行会依次完成：创建 `.venv`（优先用 uv）→ 安装 `-e ".[all]"` → 启动服务；
之后再运行只会启动，不重复安装。全程只需要一个仓库和一条命令。

> 依赖 `docvortex` 通过 `git+https://github.com/narrativeos/DocVortex.git`（按 commit
> 固定）拉取，**不需要配置 GitHub SSH 权限**，其他用户可直接安装。

## 2. 模式与选项

模式（统一通过 `mineru-kit` 子命令启动，实现在 `mineru/kit/launch.py`）：

| 模式 | 说明 | 默认端口 |
|------|------|----------|
| `api`（默认） | VLM 服务 + `mineru-kit api-server` 自托管 V1 解析 API；api-server 通过 `--vlm-server-url` 使用本地 VLM 服务执行 Standard/Advanced 推理 | 8401（VLM 8402） |
| `webui` | 启动 `mineru-kit webui`，自动托管一个本地 V1 API server | 8400 |
| `vlm` | 启动 `mineru-kit vlm-server` OpenAI 兼容 VLM 服务 | 8402 |
| `router` | 启动 `mineru-kit router`，只暴露 V1 API 的多 worker 编排 | 8403 |
| `all` | 同时启动 VLM 服务和 webui；webui 自托管 V1 API server，并通过 `MINERU_MODEL_VLM_SERVER_URL` 使用本地 VLM 服务 | 8400 + 8402 |
| `status` | 探测各服务端口与 `/v1/health`，不启动进程（**不要求依赖已装好**） | — |
| `monitor` | 只读监控页：服务、GPU、任务队列（透传给 `mineru-kit monitor`） | — |
| `install` | 只建环境、装依赖并打印版本，不启动 | — |

选项（也可以用等价的 `MINERU_*` 环境变量）：

| 选项 | 说明 |
|------|------|
| `--gpu N\|0,1\|none` | 本次服务**独占**的 GPU，默认 `0`：通过 `CUDA_VISIBLE_DEVICES` 只暴露这张卡，另一张卡留给其他服务；`none` 表示沿用环境中的可见设备。不用启动脚本、直接跑 `mineru-kit vlm-server` / `mineru-kit router` / 内联 VLM 时也是同一默认（[ADR-0037](docs/next/decisions/0037-default-first-gpu.md)） |
| `--host` | 监听地址，默认 `0.0.0.0`（局域网可访问）；只要本机能用就填 `127.0.0.1` |
| `--port` | 用户直接访问的服务端口（`api` 模式即 API 端口，`all` 模式即 webui 端口） |
| `--vlm-engine auto\|vllm\|lmdeploy\|mlx\|inline` | VLM 引擎；`inline` 表示不拉独立 VLM 服务，由 api-server 内联跑 llama.cpp |
| `--vlm-memory` | VLM 的显存占用比例，默认 `0.4` |
| `--data-parallel` | VLM 数据并行副本数，默认 `1`（单卡请保持 1，否则 vLLM 会去用第二张卡） |
| `--tier flash\|basic\|standard` | api-server 的能力档位 |
| `--max-pages N` | webui 单次非 Flash 解析的最多页数 |
| `--port-scan-span` | 端口被占用时向后扫描的范围，默认 98 |
| `--extra …` | 透传给 `--port` 对应的 `mineru-kit` 子命令 |

端口被占用时会自动向后寻找可用端口，实际端口以启动日志的 `[start] ... on :<port>` 为准。

脚本级的环境变量：

| 变量 | 说明 |
|------|------|
| `MINERU_VENV` | 虚拟环境目录，默认 `.venv` |
| `MINERU_EXTRAS` | 安装 extras，默认 `[all]`（含 vllm/torch）；设 `[]` 只装基础依赖 |
| `MINERU_SKIP_INSTALL=1` | 跳过依赖检查与安装 |
| `MINERU_MODEL_SOURCE` | 模型源：`auto` / `huggingface` / `modelscope`（默认） / `local` |
| `MINERU_GPU` | 等价于 `--gpu` |
| `MINERU_VLM_ENGINE` | 等价于 `--vlm-engine` |
| `MINERU_GRADIO_PORT` / `MINERU_API_PORT` / `MINERU_OPENAI_PORT` / `MINERU_ROUTER_PORT` | 各服务首选端口 |

首次运行 Standard/Advanced 相关服务时会按当前模型源自动下载所需模型（VLM 权重约
2.15 GB），也可提前执行 `mineru-kit models download --tier standard`。

### Windows

Windows 个人用户推荐直接使用桌面应用（见上文「桌面应用」）。API 独立启动用
`setup.ps1`，模式与选项和 `setup.sh` 完全一致（同一个 `mineru/kit/launch.py`）：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1 api
$env:MINERU_GPU = "1"; powershell -ExecutionPolicy Bypass -File .\setup.ps1 all
```

引擎映射是静态的：检测到 `nvidia-smi` → `auto`（`mineru[full]` 装的是 lmdeploy）；
无 NVIDIA → `inline`，即 api-server 进程内跑 llama.cpp（Vulkan/CPU），此时 `vlm`
模式不可用。完整说明见 [Windows 部署指南](docs/zh/usage/windows_setup.md)。

### macOS 上的 VLM 引擎（mlx）

在 Apple Silicon 上，默认以 `--engine mlx` 启动 `vlm-server`（可用 `MINERU_VLM_ENGINE`
或 `--vlm-engine` 覆盖）。原因：

- `api` / `all` / `vlm` 模式依赖**独立 VLM 服务**（OpenAI 兼容端点）。`vlm-server` 只支持
  `vllm` / `lmdeploy` / `mlx`，**没有 llama.cpp 独立服务**。
- macOS 上 `vllm-metal` 无 Qwen2-VL 多模态支持，`lmdeploy` 非 macOS 目标路径，因此 **mlx 是
  该形态下唯一可用的引擎**（全精度权重，需 `mlx-vlm>=0.7.0,<0.8.0`，由 `mineru[full]` 安装）。
- `llama.cpp`（Q8_0 量化）是 upstream 的 macOS 默认，但只能**内联**运行（不传
  `--vlm-server-url` 时），无法提供独立服务，对应本脚本的 `--vlm-engine inline`。

选型对比与决策背景见 [ADR-0038](docs/next/decisions/0038-macos-vlm-engine-mlx.md)。

## 3. 常用启动命令

```bash
./setup.sh webui        # 只启动 Web UI
./setup.sh api          # 只启动 V1 解析 API（+ VLM 服务）
./setup.sh vlm          # 只启动 OpenAI 兼容 VLM 服务
./setup.sh all          # VLM 服务 + Web UI
./setup.sh install      # 只装环境，不启动
./setup.sh stop         # 停掉本 checkout 拉起的服务（等价于 ./stop.sh）
./setup.sh restart      # 先停后启，目标 mode 按在跑的服务反推（更新代码或依赖后用）
./setup.sh modes        # 列出本 checkout 在跑的服务对应的 mode（只读）
./update.sh             # 拉取更新 + 更新依赖 + 按原样重启服务（见 §3.2）
```

## 3.1 停止服务

后台启动的服务、或者忘了开在哪个终端的，用根目录的停止入口：

```bash
./stop.sh               # Linux / macOS
.\stop.ps1             # Windows
```

- **只停本 checkout**：进程必须同时带 `-m mineru.kit.main` 和本仓库路径两个特征，
  同一台机器上另一个 checkout 的服务不会被牵连。
- **不需要 `.venv`**：launcher 只用标准库，环境装坏了也能停。
- 没有在跑的东西时正常退出 0；先 `TERM`，15 秒没退再 `KILL`。
- 本 checkout **已有服务在跑时会先提醒**（列出冲突进程 pid），不会静默再起一组；
  提醒不拦截启动，端口被占时仍按 `--port-scan-span` 换端口。想用更新后的代码与
  依赖，用 §3.2 的 `update.sh`，或 `./setup.sh restart`。
- 前台 `./setup.sh` 用 `Ctrl+C` 停就够了，这个入口是为后台准备的。

进程归属判定只有一份实现，在 `mineru/kit/launch.py`；shell 脚本不写任何服务逻辑。

## 3.2 更新并重启

```bash
./update.sh             # Linux / macOS
.\update.ps1           # Windows
```

一条命令完成拉取 → 装依赖 → 重启：

1. 先问 `launch.py modes` 确认本 checkout 有没有服务在跑（这一步在 git merge 之前：
   旧服务还活着时重装 editable 包，import 会落在半新半旧的树上）。
2. `git fetch` + `git merge --ff-only` 当前分支的默认远端。工作区有未提交改动时报错退出，
   不把无人审阅的改动烘进本次更新；分支已分叉也报错，需要手动 rebase/merge。
3. **在跑** → `setup.sh restart`：停掉旧服务，重装依赖，按在跑的 mode 重启（`vlm + webui`
   是 `all`，`vlm + api` 是 `api`）。**没在跑** → 只更新代码与依赖，不擅自启动。

想看清楚而不想动手：`./setup.sh modes`（退出码 0 有 / 1 没有 / 2 读不到进程表）。
`./update.sh install` 只更新不重启；`./update.sh webui` 更新后按指定 mode 启动。

upstream（`opendatalab/MinerU`）是只读远端，同步上游请按 [fork-remote.md](fork-remote.md)
手动 merge，`update.sh` 只拉本仓库当前分支的远端。

双卡机器上只占用一张卡（默认 GPU 0，另一张留给其他服务）：

```bash
./setup.sh api                      # GPU 0
./setup.sh api --gpu 1              # 改用 GPU 1
CUDA_VISIBLE_DEVICES=1 ./setup.sh api   # 已设置可见设备时脚本不再覆盖
```

显存紧张或端口冲突频繁时：

```bash
./setup.sh api --vlm-memory 0.35 --port 8404
MINERU_MODEL_SOURCE=huggingface MINERU_PORT_SCAN_SPAN=50 ./setup.sh webui
./setup.sh api --extra --model-idle-ttl 60     # 空闲 1 分钟就卸载模型归还显存
```

api-server 缺省在队列空闲 5 分钟后卸载本进程缓存的模型；该时长就是配置字段
`model.idle_ttl_s`（默认 300 秒），可在 `~/.mineru/config.yaml` 里改，常驻则填 `0`
（详见 [`mineru-kit api-server`](docs/next/cli/mineru-kit-api-server.md) 的 `--model-idle-ttl`）。

模型源、小模型后端等配置见 `config.yaml`（默认 `~/.mineru/config.yaml`）或
`MINERU_MODEL_*` 环境变量，详见文档《模型下载与配置》。

## 4. 查看状态与停止

```bash
./setup.sh status           # 各服务端口与 /v1/health 探测结果
./setup.sh status --json    # 机器可读输出
./setup.sh monitor          # 监控页：服务 + GPU + 任务队列（见 §5）
```

输出示例：

```
[status] GPU 0（已固定可见设备）
  up   api     http://127.0.0.1:8401  HTTP 200
  up   vlm     http://127.0.0.1:8402  HTTP 200
  down webui   http://127.0.0.1:8400  无监听（ConnectionRefusedError）
```

所有模式都是**前台运行**：终端按 `Ctrl+C` 停止本次拉起的全部进程（`api` / `all`
会同时停止 VLM 服务与 api-server / webui）。任一子进程退出时，其余进程也会被
停止，避免留下半套服务；退出码沿用退出的那个子进程。

## 5. 监控页

```bash
./setup.sh monitor                      # overview：服务 + 模型状态 + 队列 + GPU
./setup.sh monitor --once --view models # 模型加载/卸载状态来自哪里
./setup.sh monitor --once --view jobs   # 只看任务队列最近几条
./setup.sh monitor --once --view gpu    # 只看每张卡的显存与利用率
./setup.sh monitor --watch              # 在终端里每 2s 重绘（需 TTY）
./setup.sh monitor --once --json        # 机器可读，带 schema_version
```

监控页完全只读（不启动、不修改、不写队列库），数据源：`/v1/health`、`/v1/tiers`
与 `/v1/models`、服务端的 `/monitor/state`（模型状态）、任务队列 SQLite
（`~/.mineru/queue.db`）、`nvidia-smi`。任一项缺失只在页尾给一条 `warn:`，不会让整页
失败。视图：`overview` / `services` / `models` / `jobs` / `gpu`；退出码：0 有服务可达、
1 全部不可达、2 参数错误、130 被 Ctrl+C 打断。

实现分两层：采集与判定在共享层 `mineru/monitor/`（`collect_snapshot` / `render_view` /
`server_state`），`mineru/kit/monitor.py` 只负责参数、输出方式与退出码。因此本 CLI 监控页
与 api-server 内置的 `http://<api>:8401/monitor` 页面读的是**同一份快照**：服务可达性、队列
积压、GPU、模型状态只有一套判定（详见 ADR-0036）。文本渲染只用标准库，所以
`--once` / `--json` 在 CI、管道、Windows 上行为一致；实时刷新只做「清屏 + 重渲染」，
不引入 TUI 依赖。

## 6. 访问地址

- Web UI（Gradio）: `http://127.0.0.1:<webui_port>`
- V1 解析 API health: `http://127.0.0.1:<api_port>/v1/health`
- V1 解析 API 能力发现: `http://127.0.0.1:<api_port>/v1/tiers`
- Router 服务: `http://127.0.0.1:<router_port>/v1/health`
- OpenAI 兼容 VLM 服务（示例）: `http://127.0.0.1:<vlm_port>/v1/models`

说明：实际端口以启动日志中的 `[start] ... on :<port>` 为准；`webui` / `all` 模式下
由 webui 托管的 V1 API server 使用自动选择的 loopback 端口，不与 `MINERU_API_PORT`
混用。

## 7. 说明

脚本内部使用 `mineru-kit` 子命令（`webui` / `api-server` / `vlm-server` / `router`）
启动；需要更细的参数（并发、上传目录、API key 等）时直接调用
`.venv/bin/mineru-kit <子命令> --help`。服务编排与环境引导分开：环境在 `setup.sh` /
`setup.ps1`，编排在 `mineru/kit/launch.py`（单一实现）。

选卡规则与入口无关：未设置 `CUDA_VISIBLE_DEVICES` 时，推理只占第一张卡；已设置时（包括
启动脚本的 `--gpu`）一律以用户给的为准。因此 `mineru-kit router --local-gpus auto` 默认也
只在一个 worker 上跑；要多卡并发请显式写 `--local-gpus 0,1` 或 `CUDA_VISIBLE_DEVICES=0,1`。

## 8. 模型更新时刷新

当上游模型（如 `MinerU2.5-Pro-2605-1.2B`）更新后，本地缓存**不会自动重新下载**：
`vlm-server` 启动时若检测到 `.mineru_complete` 标记会跳过下载。此外，MLX 引擎首次
加载会把模型**就地转换**，留下冗余的 `model.safetensors.orig` 备份。因此刷新模型时
建议先删除整个模型目录再重新下载，避免旧的转换产物干扰。

已提供脚本：`scripts/refresh_vlm_model.sh`

```bash
# 预览将执行的操作（不改任何东西）
bash scripts/refresh_vlm_model.sh --dry-run

# 刷新默认 VLM：停 VLM server → 删模型目录（含 .orig）→ 重新下载
bash scripts/refresh_vlm_model.sh

# 刷新后前台重启 VLM server（等价于 ./setup.sh vlm）
bash scripts/refresh_vlm_model.sh --restart

# 刷新其他仓库（如小模型）
bash scripts/refresh_vlm_model.sh MinerU-4_models_torch
```

说明：

- 模型源沿用 `MINERU_MODEL_SOURCE`（默认 `modelscope`），与启动脚本一致。
- 脚本通过 registry 解析模型目录，不硬编码路径；`--no-stop` 可跳过停止 VLM server。
- 刷新完成后，MLX 的 config 补丁会在下次 `vlm-server` 启动时自动重新应用。

## 9. 附录：端口、显存与 vLLM 的 JIT

- 默认端口：8400 webui、8401 V1 API、8402 VLM 服务、8403 router。
- 默认只占用 GPU 0；用 `--gpu` 换卡，用 `--gpus` 给 router 列出工作节点。
- 空闲显存回收：api-server（包括 webui / router 托管的 api-server 子进程）队列空闲满
  `model.idle_ttl_s`（默认 300 秒，`~/.mineru/config.yaml`）后卸载本进程缓存的模型，下一个请求
  按需重新加载；`--model-idle-ttl` 与 `MINERU_MODEL_IDLE_TTL_S` 依次覆盖该字段，取值 `0` 为常驻。
  独立 vlm-server 进程（vllm / lmdeploy / mlx）持有的显存不受影响，只能 `./setup.sh stop`
  或停掉 vlm 服务归还。
- `mineru-kit vlm-server --engine vllm`（以及 `auto` 选到 vllm）在启动引擎前做两件事：
  把 `CUDA_HOME` 指向随 wheel 装进 `site-packages` 的 CUDA toolkit（用户已显式设置
  `CUDA_HOME` / `CUDA_PATH` 时不覆盖），并把 `VLLM_USE_FLASHINFER_SAMPLER` 默认设为 `0`。
  原因是 flashinfer 的 sampling 内核要运行时 JIT，而 CCCL 要求编译器与 CUDART 头的
  major.minor 完全相等；torch(cu13) + flashinfer(自带 CUDA 12 代 CCCL) + 系统 nvcc 12.0
  这类组合永远不相等，JIT 必败且 vllm 不做回退，引擎会直接起不来。sampler 不在解析
  热路径上；确认本地工具链能编过 flashinfer 时，显式导出 `VLLM_USE_FLASHINFER_SAMPLER=1`
  即可回到 vllm 默认行为。定位逻辑在 `mineru/model/runtime/cuda_toolkit.py`。
