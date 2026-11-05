# Windows Deployment Guide

> This guide targets individual Windows users (MinerU 4.0). Docker deployment does not apply to local Windows scenarios; use the script or the desktop app described here.

## System Requirements

- **OS**: Windows 10 / 11 (x64)
- **Memory**: 16 GB minimum, 32 GB+ recommended
- **Disk**: 20 GB+ (dependencies + models; SSD recommended)
- **GPU (optional)**: an NVIDIA GPU gives the best VLM inference performance;
  without one, the VLM runs inline via llama.cpp (Vulkan/CPU)
- **Python**: no manual installation needed; the script manages it via uv

## 4.0 Architecture Overview

MinerU 4.0 inference paths on Windows:

1. **Small models**: ONNX CPU inference (base package default).
2. **VLM**:
   - NVIDIA GPU: `lmdeploy` (provided by `mineru[full]`, installed automatically by the script).
   - No NVIDIA GPU: `llama.cpp` (Vulkan mode, CPU fallback), running **inline**
     inside the api-server / webui process.
3. **Remote VLM service (optional)**: host VLM inference with an OpenAI-compatible
   service such as LM Studio, configured via `model.vlm.server_url`.

Parse tiers: `flash` (plain text extraction, no models), `basic` (small models),
`standard` / `advanced` (small models + VLM).

## Desktop App (Recommended)

`desktop/` provides a unified Tauri desktop client for Windows / macOS / Linux
that talks to the parsing service exclusively through the V1 HTTP API. The API
can be started together with the desktop app (default — the app prepares
uv/venv/models and supervises the api-server), or started standalone and then
selected in the app's "Connection Settings" as an external API. See
`desktop/README.md` for build and usage instructions.

The rest of this guide covers starting the API standalone (script).

## Step 1: Install uv

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Reopen the terminal afterwards and confirm `uv --version` works.

## Step 2: Configure the Model Source (optional, recommended in mainland China)

```powershell
$env:MINERU_MODEL_SOURCE = "modelscope"
```

See [Model Source](./model_source.md) for download, verification, and offline use.

## Step 3: One-Click Startup Script

Provided script: `setup.ps1` in the repository root (same implementation as `setup.sh`
on Linux / macOS).

Show help:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1 --help
```

Supported modes (everything starts through `mineru-kit` subcommands):

| Command | Description |
|---------|-------------|
| `.\setup.ps1 webui` | Start the Web UI (`mineru-kit webui`, default 8400, auto-managed V1 API server) |
| `.\setup.ps1 api` | Start the V1 parse API (default 8401); with NVIDIA also starts the lmdeploy VLM server, on CPU the VLM runs inline via llama.cpp |
| `.\setup.ps1 vlm` | Start the OpenAI-compatible VLM server (default 8402, **requires NVIDIA/lmdeploy**) |
| `.\setup.ps1 all` | NVIDIA: VLM server + Web UI; CPU: Web UI only (inline VLM) |
| `.\setup.ps1 status` | Probe service ports and `/v1/health` without starting anything |
| `.\setup.ps1 install` | Bootstrap the environment and print versions only |

An empty mode means `api`. The remaining options (`--gpu`, `--host`, `--port`,
`--vlm-engine`, …) are identical to `setup.sh`; see `LOCAL_START.md` in the
repository root.

Script behavior:

- The first run creates the uv environment `.venv` in the repository root and runs
  `uv pip install -e ".[all]"`; later runs only start the services.
- By default the services own exactly one GPU (`CUDA_VISIBLE_DEVICES=0`, override with
  `--gpu` / `MINERU_GPU`), leaving the other card free for another service; data
  parallelism stays at 1.
- If a preferred port is busy, it scans forward for a free port (default span: 98).
- The first Standard/Advanced run downloads the required models from the active
  model source (VLM weights ~2.15 GB); you can pre-download with
  `mineru-kit models download --tier standard`.

### VLM Engines on Windows

| Hardware | Engine | Notes |
|----------|--------|-------|
| NVIDIA GPU | `lmdeploy` | standalone `vlm-server` process; provided by `mineru[full]` (win32 marker) |
| No NVIDIA | `llama.cpp` (inline) | Vulkan acceleration, CPU fallback; no standalone VLM server, so `vlm` mode is unavailable |

There are no usable vllm or mlx builds for Windows, so `MINERU_VLM_ENGINE` on
Windows should only be `lmdeploy` or `inline` (auto-selected by default).

## Step 4: Parse Documents

```powershell
# Standard tier (small models + VLM, recommended)
mineru-kit parse <input_path> -o <output_path> --tier standard

# Basic tier (small models only, runs on CPU)
mineru-kit parse <input_path> -o <output_path> --tier basic

# Fast text extraction (no models)
mineru-kit parse <input_path> -o <output_path> --tier flash
```

## Tier Selection Guide

| Tier | Model requirements | Use case |
|------|--------------------|----------|
| `flash` | none | plain text extraction, quick preview |
| `basic` | small model pack | CPU-friendly, everyday documents |
| `standard` / `advanced` | small model pack + VLM model (or remote VLM service) | complex layouts, formulas, tables; best accuracy |

## Environment Variables

```powershell
# Model source (recommended in mainland China)
$env:MINERU_MODEL_SOURCE = "modelscope"

# Remote VLM service (optional, e.g. LM Studio)
$env:MINERU_MODEL_VLM_SERVER_URL = "http://127.0.0.1:1234/v1"

# Explicit VLM engine (optional: lmdeploy / inline)
$env:MINERU_VLM_ENGINE = "lmdeploy"

# Ports and scan span
$env:MINERU_GRADIO_PORT = "8400"
$env:MINERU_API_PORT = "8401"
$env:MINERU_OPENAI_PORT = "8402"
$env:MINERU_PORT_SCAN_SPAN = "98"

# VRAM utilization (vlm-server / lmdeploy only)
$env:MINERU_GPU_MEMORY_UTILIZATION = "0.4"
$env:MINERU_DATA_PARALLEL_SIZE = "1"

# Cap pages per non-Flash PDF conversion in the webui
$env:MINERU_MAX_PAGES = "200"
```

## Endpoints

- Web UI (Gradio): `http://127.0.0.1:<webui_port>`
- V1 parse API health: `http://127.0.0.1:<api_port>/v1/health`
- V1 parse API capability discovery: `http://127.0.0.1:<api_port>/v1/tiers`
- OpenAI-compatible VLM server (example): `http://127.0.0.1:<vlm_port>/v1/models`

Actual ports follow the `[start] ... on :<port>` lines in the startup log; run
`./setup.sh status` for a one-shot check or `./setup.sh monitor` for the read-only
monitor page (services, model status, GPU, task queue).

## Stopping

- Single-service modes (`webui` / `vlm`) and `api` on CPU: press `Ctrl+C` in the terminal.
- `api` / `all` with NVIDIA: `Ctrl+C` stops the VLM server and the API/Web UI together.

## FAQ

### Q1: "uv not found"

Install uv (Step 1), or reopen the terminal after installing.

### Q2: Slow parsing (no NVIDIA GPU)

1. Make sure your GPU driver supports Vulkan (llama.cpp prefers Vulkan).
2. Use the `basic` tier (no VLM).
3. Use a remote VLM service (LM Studio) for VLM inference.

### Q3: Out of memory

1. Close other memory-hungry applications.
2. Use the `basic` tier (no VLM).
3. Use a remote VLM service to reduce local memory pressure.

### Q4: Cannot reach ModelScope

```powershell
$env:MINERU_MODEL_SOURCE = "huggingface"
# or use already-downloaded models offline
$env:MINERU_MODEL_SOURCE = "local"
```

### Q5: ExecutionPolicy error

Always run the script with `powershell -ExecutionPolicy Bypass -File ...`,
or adjust temporarily: `Set-ExecutionPolicy -Scope Process Bypass`.

### Q6: Antivirus / SmartScreen warnings

All MinerU dependencies are open-source PyPI packages; if one is falsely
flagged, mark it as trusted and rerun `uv pip install -e .`.

## Related Documentation

- [macOS Setup Guide](./macos_setup.md)
- [Quick Start](../quick_start/index.md)
- [CLI Tools](./cli_tools.md)
- [FAQ](../faq/index.md)
