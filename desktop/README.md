# MinerU Desktop

面向个人用户的 MinerU 本地文档解析桌面应用（Tauri 2 + React/TypeScript），
**Windows / macOS / Linux 三平台统一客户端**，全部通过 V1 HTTP API 对接解析服务。

## 架构

```
┌────────────────────────────────────────────────────────┐
│  React 前端（Vite）                                     │
│  拖放 → 解析表单 → 任务列表 → Markdown 预览 → 保存产物    │
│  只通过 V1 HTTP API 与 Python 侧交互                      │
└──────────────┬─────────────────────────────────────────┘
               │ fetch http://127.0.0.1:<port>/v1/*
┌──────────────▼─────────────────────────────────────────┐
│  Rust 后端（Tauri）                                     │
│  runtime.rs   uv → venv → mineru → 模型（首次启动向导）   │
│  services.rs  api-server / vlm-server 进程监管 + 健康检查 │
│  platform.rs  平台 → VLM 引擎显式映射                     │
│  commands.rs  Tauri 命令（对话框、保存、托盘）             │
└──────────────┬─────────────────────────────────────────┘
               │ mineru-kit CLI（公开接口）
┌──────────────▼─────────────────────────────────────────┐
│  Python 运行时（%LOCALAPPDATA%\MinerU\runtime\venv）     │
│  mineru-kit api-server / vlm-server                     │
└────────────────────────────────────────────────────────┘
```

边界约定：桌面应用**不导入任何 Python 私有模块**，只使用 `mineru-kit` 公开
CLI 与 V1 HTTP API 契约。

## 平台策略

三个平台统一使用本桌面应用，全部对接 V1 HTTP API：

| 平台 | 安装包 | 说明 |
|------|--------|------|
| Windows | NSIS 安装包 | 个人用户主入口 |
| macOS | DMG | Apple Silicon 默认 mlx 引擎 |
| Linux | AppImage / deb | 有 NVIDIA 时默认 vllm 引擎 |

API 服务有两种运行方式（状态栏「连接设置」可切换）：

- **本地托管（managed，默认）**：桌面端通过 `mineru-kit` 启动并监管
  api-server（及独立 vlm-server），退出时整组清理。
- **外部 API（external）**：连接用户自行启动的 API（`mineru-kit api-server`、
  `scripts/start_mineru_local.*` 脚本、Docker 或远程服务器），桌面端不启动
  任何进程，也不要求完成本地首次准备。

CLI / 脚本 / Docker 启动方式保持不变，见 `LOCAL_START.md` 与各平台部署指南。

## VLM 引擎映射（确定性）

| 平台 | NVIDIA | 引擎 |
|------|:------:|------|
| Windows | 是 | lmdeploy（独立 vlm-server，`mineru[full]`） |
| Windows | 否 | llama.cpp 内联（Vulkan/CPU，无独立 VLM 服务） |
| macOS (arm64) | — | mlx（独立 vlm-server） |
| Linux | 是 | vllm（独立 vlm-server） |
| Linux | 否 | llama.cpp 内联 |

## 运行时布局

| 平台 | 根目录 |
|------|--------|
| Windows | `%LOCALAPPDATA%\MinerU` |
| macOS | `~/Library/Application Support/MinerU` |
| Linux | `~/.local/share/mineru-desktop` |

```
<根目录>/
├── bin/uv(.exe)               # 固定版本 uv（0.7.16，SHA256 校验）
├── runtime/venv/              # uv 管理的 Python 3.12 环境
├── setup-complete.json        # 首次启动完成标记
└── connection.json            # API 连接配置（managed / external）
```

模型默认下载到 `~/.mineru`（`MINERU_MODEL_SOURCE=modelscope`）。

## 分发：wheelhouse

安装包内置 `resources/wheels/`（git 忽略，构建时生成）：

- `docvortex-*.whl`：固定 commit 构建（公开仓库）。
- `mineru-*.whl`：仓库临时副本构建，pyproject 中 `docvortex @ git+ssh://...`
  依赖被替换为纯 `docvortex`，安装时由 `--find-links` 用本地 wheel 满足。

首次启动安装命令等价于：

```
uv venv --python 3.12 <venv>
uv pip install --python <venv> --find-links <wheels> <mineru wheel>
mineru-kit models download --tier standard
```

开发模式下 wheelhouse 缺失时，自动回退到仓库根目录 `uv pip install -e .`。

## 开发

```bash
# 前置：Rust (stable) + Node 22 + uv
cd desktop
npm install
bash ../desktop/build.sh          # 生成 wheelhouse（SKIP_TAURI_BUILD=1 可跳过 tauri build）
npx tauri dev                     # 开发模式（前端热更新）
```

Windows 上等价命令：

```powershell
powershell -ExecutionPolicy Bypass -File desktop\build.ps1
cd desktop
npm install
npx tauri dev
```

## 构建发布

> ⚠️ **必须通过 `npx tauri build`（或 `build.sh` / `build.ps1`）产出发布包。**
> 直接 `cargo build --release` 得到的二进制**没有嵌入前端**：Tauri 仅在
> `custom-protocol` feature 启用时（由 tauri CLI 传入）才嵌入 `frontendDist`，
> 否则运行时加载 `devUrl`（`http://localhost:1420`）。若 1420 端口被其他
> 项目（如 TraceLink 的 vite dev server）占用，应用窗口会渲染出**别的项目的界面**。

在**目标平台本机**执行（Tauri 不支持跨平台交叉编译）：

```powershell
# Windows：NSIS 安装包
powershell -ExecutionPolicy Bypass -File desktop\build.ps1
# 产物：src-tauri/target/release/bundle/nsis/MinerU Desktop Setup x.y.z.exe
```

```bash
# macOS：DMG；Linux：AppImage + deb
bash desktop/build.sh
# 产物：src-tauri/target/release/bundle/{dmg,appimage,deb}/
```

CI：`.github/workflows/desktop.yml`（tag `desktop-v*` 或手动触发，三平台矩阵
windows-latest / macos-latest / ubuntu-latest 分别构建并上传 artifact）。

## 图标

图标由 `tools/make_icons.py` 确定性生成（无字体依赖）：

```bash
.venv/bin/python desktop/tools/make_icons.py
```
