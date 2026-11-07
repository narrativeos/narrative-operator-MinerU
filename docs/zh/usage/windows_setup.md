# Windows 部署指南

> 本指南面向 Windows 个人用户（MinerU 4.0）。Docker 部署不适用于 Windows 本地场景，请使用本指南的脚本或桌面应用。

## 系统要求

- **操作系统**：Windows 10 / 11（x64）
- **内存**：最低 16GB，推荐 32GB 以上
- **磁盘空间**：20GB 以上（依赖 + 模型，推荐使用 SSD）
- **GPU（可选）**：NVIDIA GPU 可获得最佳 VLM 推理性能；无 NVIDIA GPU 时
  VLM 通过 llama.cpp（Vulkan/CPU）内联运行
- **Python**：无需手动安装，脚本通过 uv 自动管理

## 4.0 架构概览

MinerU 4.0 在 Windows 上的推理路径：

1. **小模型**：ONNX CPU 推理（基础包默认）。
2. **VLM**：
   - 有 NVIDIA GPU：`lmdeploy`（由 `mineru[full]` 提供，脚本自动安装）。
   - 无 NVIDIA GPU：`llama.cpp`（Vulkan 模式，CPU 可回退），**内联**运行在
     api-server / webui 进程内。
3. **远程 VLM 服务（可选）**：用 LM Studio 等 OpenAI 兼容服务承载 VLM 推理，
   通过 `model.vlm.server_url` 配置。

解析档位（tier）：`flash`（纯文本提取，无模型）、`basic`（小模型）、
`standard` / `advanced`（小模型 + VLM）。

## 桌面应用（推荐）

`desktop/` 提供 Windows / macOS / Linux 三平台统一的 Tauri 桌面客户端，
全部通过 V1 HTTP API 对接解析服务。API 可随桌面端一起启动（默认，桌面端
自动完成 uv/venv/模型准备并监管 api-server），也可独立启动后在桌面端
「连接设置」中切换为外部 API。构建与使用说明见 `desktop/README.md`。

以下为 API 独立启动（脚本）方式。

## 第一步：安装 uv

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

安装完成后重开终端，确认 `uv --version` 可用。

## 第二步：配置模型源（可选，国内推荐）

```powershell
$env:MINERU_MODEL_SOURCE = "modelscope"
```

模型下载、检查与离线使用见[模型下载与配置](./model_source.md)。

## 第三步：一键启动脚本

已提供脚本：仓库根目录的 `setup.ps1`（与 Linux / macOS 的 `setup.sh` 同一个实现）。

查看帮助：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1 --help
```

支持模式（统一通过 `mineru-kit` 子命令启动）：

| 命令 | 说明 |
|------|------|
| `.\setup.ps1 webui` | 启动 Web UI（`mineru-kit webui`，默认 8400，自动托管 V1 API server） |
| `.\setup.ps1 api` | 启动 V1 解析 API（默认 8401）；NVIDIA 时同时启动 lmdeploy VLM 服务，CPU 时 VLM 内联 llama.cpp |
| `.\setup.ps1 vlm` | 启动 OpenAI 兼容 VLM 服务（默认 8402，**需要 NVIDIA/lmdeploy**） |
| `.\setup.ps1 all` | NVIDIA：VLM 服务 + Web UI；CPU：仅 Web UI（VLM 内联） |
| `.\stop.ps1` | 停掉**本 checkout** 拉起的服务；不需要 .venv，别的 checkout 不受影响 |
| `.\setup.ps1 status` | 探测各服务端口与 `/v1/health`，不启动进程 |
| `.\setup.ps1 install` | 只建环境、装依赖并打印版本 |

不写模式时默认 `api`。其他选项（`--gpu`、`--host`、`--port`、`--vlm-engine` 等）
与 `setup.sh` 完全一致，见根目录 `LOCAL_START.md`。

脚本行为：

- 首次运行自动创建仓库根目录的 uv 环境 `.venv`，并执行 `uv pip install -e ".[all]"`；
  之后运行只启动。
- 默认只独占一张 GPU（`CUDA_VISIBLE_DEVICES=0`，可用 `--gpu` / `MINERU_GPU` 指定），
  另一张卡留给其他服务；数据并行默认 1。
- 端口被占用时自动向后寻找可用端口（默认最多向后扫描 98 个端口）。
- 首次运行 Standard/Advanced 相关服务时会按当前模型源自动下载所需模型
  （VLM 权重约 2.15 GB），也可提前执行 `mineru-kit models download --tier standard`。

### Windows 上的 VLM 引擎

| 硬件 | 引擎 | 说明 |
|------|------|------|
| NVIDIA GPU | `lmdeploy` | 独立 `vlm-server` 进程；`mineru[full]` 提供（win32 标记） |
| 无 NVIDIA | `llama.cpp`（内联） | Vulkan 加速，CPU 回退；无独立 VLM 服务，`vlm` 模式不可用 |

Windows 上没有 vllm 与 mlx 的可用构建，因此 `MINERU_VLM_ENGINE` 在 Windows 上
只应取 `lmdeploy` 或 `inline`（默认自动选择）。

## 第四步：解析文档

```powershell
# 标准档位（小模型 + VLM，推荐）
mineru-kit parse <input_path> -o <output_path> --tier standard

# 基础档位（仅小模型，CPU 可运行）
mineru-kit parse <input_path> -o <output_path> --tier basic

# 快速文本提取（无模型）
mineru-kit parse <input_path> -o <output_path> --tier flash
```

## 档位选择指南

| 档位 | 模型依赖 | 适用场景 |
|------|----------|----------|
| `flash` | 无 | 纯文本提取，快速预览 |
| `basic` | 小模型包 | CPU 可运行，日常文档 |
| `standard` / `advanced` | 小模型包 + VLM 模型（或远程 VLM 服务） | 复杂版面、公式、表格，最佳精度 |

## 环境变量配置

```powershell
# 模型源配置（国内推荐）
$env:MINERU_MODEL_SOURCE = "modelscope"

# 远程 VLM 服务（可选，如 LM Studio）
$env:MINERU_MODEL_VLM_SERVER_URL = "http://127.0.0.1:1234/v1"

# 显式指定 VLM 引擎（可选：lmdeploy / inline）
$env:MINERU_VLM_ENGINE = "lmdeploy"

# 端口与扫描范围
$env:MINERU_GRADIO_PORT = "8400"
$env:MINERU_API_PORT = "8401"
$env:MINERU_OPENAI_PORT = "8402"
$env:MINERU_PORT_SCAN_SPAN = "98"

# 显存占用（仅作用于 vlm-server / lmdeploy）
$env:MINERU_GPU_MEMORY_UTILIZATION = "0.4"
$env:MINERU_DATA_PARALLEL_SIZE = "1"

# 限制 webui 单次非 Flash PDF 解析的最多页数
$env:MINERU_MAX_PAGES = "200"
```

## 访问地址

- Web UI（Gradio）: `http://127.0.0.1:<webui_port>`
- V1 解析 API health: `http://127.0.0.1:<api_port>/v1/health`
- V1 解析 API 能力发现: `http://127.0.0.1:<api_port>/v1/tiers`
- OpenAI 兼容 VLM 服务（示例）: `http://127.0.0.1:<vlm_port>/v1/models`

实际端口以启动日志中的 `[start] ... on :<port>` 为准；`./setup.sh status` 可直接查看，
`./setup.sh monitor` 打开只读监控页（服务 + 模型状态 + GPU + 任务队列）。

## 停止方式

- 单服务模式（`webui` / `vlm`）与 CPU 下的 `api`：终端按 `Ctrl+C` 即可停止。
- NVIDIA 下的 `api` / `all`：终端按 `Ctrl+C` 会同时停止 VLM 服务与 API/Web UI。

## 常见问题

### Q1: 提示 "uv not found"

安装 uv（见第一步），或确认安装后重开了终端。

### Q2: 解析速度慢（无 NVIDIA GPU）

1. 确认显卡驱动支持 Vulkan（llama.cpp 会优先使用 Vulkan）。
2. 改用 `basic` 档位（不加载 VLM）。
3. 使用 LM Studio 远程 VLM 服务承载 VLM 推理（见"远程 VLM 服务"）。

### Q3: 内存不足

1. 关闭其他占用内存的应用。
2. 改用 `basic` 档位（不加载 VLM）。
3. 使用 LM Studio 远程 VLM 服务，降低本地内存占用。

### Q4: 无法访问 ModelScope

```powershell
$env:MINERU_MODEL_SOURCE = "huggingface"
# 或离线使用已下载模型
$env:MINERU_MODEL_SOURCE = "local"
```

### Q5: 执行策略报错（ExecutionPolicy）

始终使用 `powershell -ExecutionPolicy Bypass -File ...` 方式运行脚本，
或临时调整：`Set-ExecutionPolicy -Scope Process Bypass`。

### Q6: 杀毒软件 / SmartScreen 提示

MinerU 依赖均为开源 PyPI 包；如被误报，添加信任后重新运行
`uv pip install -e .`。

## 相关文档

- [macOS 部署指南](./macos_setup.md)
- [快速入门](../quick_start/index.md)
- [命令行工具](./cli_tools.md)
- [FAQ](../faq/index.md)
