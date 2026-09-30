# MinerU 本地启动说明

## 本地脚本启动（非 Docker）

本文档用于快速在本地环境启动 MinerU（不使用容器），并使用一键脚本管理服务。

## 0. 桌面应用（个人用户推荐）

`desktop/` 提供 **Windows / macOS / Linux 三平台统一**的 Tauri 桌面客户端
（`desktop/README.md`）。桌面端只通过 V1 HTTP API 对接解析服务，API 有两种
运行方式：

- **随桌面端启动（managed，默认）**：桌面端自动完成 uv/venv/模型准备，并监管
  启动 `mineru-kit api-server`（及独立 vlm-server）。
- **独立启动（external）**：用本文档的脚本 / CLI / Docker 自行启动 API，
  桌面端在「连接设置」中切换到外部 API 并填写地址（如 `http://127.0.0.1:8401`）。

下文为 API 独立启动（脚本 / CLI）方式。

## 1. 前置条件

- 已在本机安装依赖（建议使用 uv 管理的 `.venv` 环境）
- 当前目录位于仓库根目录

建议安装方式：

```bash
uv venv .venv
source .venv/bin/activate
uv pip install -e ".[all]"
```

模型源：脚本默认使用 ModelScope（国内镜像）。如需改用其他源，在运行脚本前
预先设置 `MINERU_MODEL_SOURCE`（可选值：`auto` / `huggingface` / `modelscope` / `local`）：

```bash
export MINERU_MODEL_SOURCE=huggingface   # 例如改用 Hugging Face
```

## 2. 一键启动脚本

已提供脚本：`scripts/start_mineru_local.sh`（macOS / Linux）

查看帮助：

```bash
bash scripts/start_mineru_local.sh --help
```

### Windows

Windows 个人用户推荐直接使用桌面应用（见上文「桌面应用」）。API 独立启动
使用 PowerShell 移植版脚本 `scripts/start_mineru_local.ps1`，模式与
环境变量一致，并内置 Windows 引擎映射（NVIDIA → lmdeploy；无 NVIDIA →
llama.cpp 内联，`openai` 模式不可用）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_mineru_local.ps1 gradio
```

完整说明见 [Windows 部署指南](docs/zh/usage/windows_setup.md)。

支持模式（4.0 起统一通过 `mineru-kit` 子命令启动）：

- `gradio`：启动 `mineru-kit webui`（默认 8400），自动托管一个本地 V1 API server
- `api`：同时启动 VLM 服务和 `mineru-kit api-server` 自托管 V1 解析 API（默认 8401）；api-server 通过 `--vlm-server-url` 使用本地 VLM 服务执行 Standard/Advanced 推理
- `openai`：启动 `mineru-kit vlm-server` OpenAI 兼容 VLM 服务（默认 8402）
- `all`：同时启动 VLM 服务和 webui；webui 自托管 V1 API server，并通过
  `MINERU_MODEL_VLM_SERVER_URL` 使用本地 VLM 服务执行 Standard/Advanced 推理

脚本会优先使用上述端口；如果端口被占用，会在后续端口中自动寻找可用端口（默认最多向后扫描 98 个端口）。

首次运行 Standard/Advanced 相关服务时会按当前模型源自动下载所需模型（VLM 权重约 2.15 GB），也可提前执行 `mineru-kit models download --tier standard` 完成下载。

### macOS 上的 VLM 引擎（mlx）

在 Apple Silicon 上，脚本默认以 `--engine mlx` 启动 `vlm-server`（可用 `MINERU_VLM_ENGINE` 覆盖）。原因：

- `api` / `all` / `openai` 模式依赖**独立 VLM 服务**（OpenAI 兼容端点）。`vlm-server` 只支持 `vllm` / `lmdeploy` / `mlx`，**没有 llama.cpp 独立服务**。
- macOS 上 `vllm-metal` 无 Qwen2-VL 多模态支持，`lmdeploy` 非 macOS 目标路径，因此 **mlx 是该形态下唯一可用的引擎**（全精度权重，需 `mlx-vlm>=0.7.0,<0.8.0`，脚本自动安装）。
- `llama.cpp`（Q8_0 量化）是 upstream 的 macOS 默认，但只能**内联**运行（`api-server` 不传 `--vlm-server-url` 时），无法提供独立服务，故不用于 `api` 模式。

选型对比与决策背景见 [ADR-0035](docs/next/decisions/0035-macos-vlm-engine-mlx.md)。

## 3. 常用启动命令

只启动 Gradio：

```bash
bash scripts/start_mineru_local.sh gradio
```

只启动 API：

```bash
bash scripts/start_mineru_local.sh api
```

同时启动全部服务：

```bash
bash scripts/start_mineru_local.sh all
```

如果显存紧张或端口冲突频繁，可在启动前设置环境变量：

```bash
export MINERU_GPU_MEMORY_UTILIZATION=0.35
export MINERU_DATA_PARALLEL_SIZE=1
export MINERU_MAX_PAGES=200
export MINERU_GRADIO_PORT=8403
export MINERU_API_PORT=8404
export MINERU_OPENAI_PORT=8405
export MINERU_PORT_SCAN_SPAN=50
bash scripts/start_mineru_local.sh gradio
```

说明：

- `MINERU_GPU_MEMORY_UTILIZATION` / `MINERU_DATA_PARALLEL_SIZE` 只作用于 `vlm-server`（透传给 vLLM）。
- `MINERU_MAX_PAGES` 可选，限制 webui 单次非 Flash PDF 解析的最多页数（对应 `mineru-kit webui --max-pages`），不设置则不限制。
- 模型源、小模型后端与 VLM 引擎等配置见 `config.yaml`（默认 `~/.mineru/config.yaml`）或 `MINERU_MODEL_*` 环境变量，详见文档《模型下载与配置》。

## 4. 停止方式

- 单服务模式（`gradio/openai`）：终端按 `Ctrl+C` 即可停止。
- `api` 模式：终端按 `Ctrl+C` 会同时停止 VLM 服务与 api-server。
- `all` 模式：终端按 `Ctrl+C` 会同时停止 VLM 服务与 webui（含 webui 托管的 V1 API server）。

## 5. 访问地址

- Web UI（Gradio）: `http://127.0.0.1:<gradio_port>`
- V1 解析 API health: `http://127.0.0.1:<api_port>/v1/health`
- V1 解析 API 能力发现: `http://127.0.0.1:<api_port>/v1/tiers`
- OpenAI 兼容 VLM 服务（示例）: `http://127.0.0.1:<openai_port>/v1/models`

说明：

- 实际端口以启动日志中的 `[start] ... on :<port>` 为准。
- `gradio` / `all` 模式下 webui 托管的 V1 API server 使用自动选择的 loopback 端口，以 webui 启动日志为准，不与 `MINERU_API_PORT` 混用。

## 6. 说明

脚本内部使用 `mineru-kit` 子命令（`webui` / `api-server` / `vlm-server`）启动，因此要求项目已安装到当前环境（脚本会自动检测并安装缺失依赖）。

## 7. 模型更新时刷新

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

# 刷新后前台重启 VLM server
bash scripts/refresh_vlm_model.sh --restart

# 刷新其他仓库（如小模型）
bash scripts/refresh_vlm_model.sh MinerU-4_models_torch
```

说明：

- 模型源沿用 `MINERU_MODEL_SOURCE`（默认 `modelscope`），与启动脚本一致。
- 脚本通过 registry 解析模型目录，不硬编码路径；`--no-stop` 可跳过停止 VLM server。
- 刷新完成后，MLX 的 config 补丁会在下次 `vlm-server` 启动时自动重新应用。