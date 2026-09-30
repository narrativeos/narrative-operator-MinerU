<#
.SYNOPSIS
  One-click local MinerU launcher for Windows (port of scripts/start_mineru_local.sh).

.DESCRIPTION
  Modes:
    gradio  - mineru-kit webui (auto-starts a managed V1 API server)
    api     - vlm-server + api-server (NVIDIA/lmdeploy), or api-server with
              inline llama.cpp (CPU; no standalone VLM server exists for llama.cpp)
    openai  - mineru-kit vlm-server (requires lmdeploy, i.e. an NVIDIA GPU)
    all     - vlm-server + webui (NVIDIA), or webui only (CPU, inline llama.cpp)

  Windows engine mapping (deterministic):
    NVIDIA GPU detected (nvidia-smi) -> lmdeploy (installed via mineru[full])
    no NVIDIA GPU                    -> llama.cpp inline (base package, Vulkan/CPU)

  The script uses a uv-managed .venv in the repository root and installs the
  project (and the matching extra) automatically when dependencies are missing.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start_mineru_local.ps1 gradio

.EXAMPLE
  $env:MINERU_MODEL_SOURCE = "huggingface"
  powershell -ExecutionPolicy Bypass -File scripts\start_mineru_local.ps1 all
#>
[CmdletBinding()]
param(
  [string]$Mode = "gradio"
)

$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

function Write-Info([string]$Message) { Write-Host "[info] $Message" -ForegroundColor Cyan }
function Write-Ok([string]$Message) { Write-Host "[ok] $Message" -ForegroundColor Green }
function Write-WarnMsg([string]$Message) { Write-Host "[warn] $Message" -ForegroundColor Yellow }
function Write-ErrMsg([string]$Message) { Write-Host "[error] $Message" -ForegroundColor Red }

function Print-Usage {
  Write-Host "Usage: powershell -ExecutionPolicy Bypass -File scripts\start_mineru_local.ps1 [gradio|api|openai|all|--help]"
  Write-Host ""
  Write-Host "Modes:"
  Write-Host "  gradio  - Start the Gradio web UI (mineru-kit webui; auto-starts a managed V1 API server)"
  Write-Host "  api     - Start the VLM server and the V1 parse API server (NVIDIA); on CPU the API server uses inline llama.cpp"
  Write-Host "  openai  - Start the OpenAI-compatible VLM server (mineru-kit vlm-server; requires lmdeploy/NVIDIA)"
  Write-Host "  all     - Start the VLM server and the web UI (NVIDIA); on CPU only the web UI (inline llama.cpp)"
}

if ($Mode -eq "--help" -or $Mode -eq "-h") {
  Print-Usage
  exit 0
}

# ── uv ────────────────────────────────────────────────────────────────

function Find-Uv {
  $cmd = Get-Command uv -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  $candidates = @(
    (Join-Path $env:USERPROFILE ".local\bin\uv.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\uv\uv.exe"),
    (Join-Path $env:USERPROFILE ".cargo\bin\uv.exe")
  )
  foreach ($candidate in $candidates) {
    if (Test-Path $candidate) { return $candidate }
  }
  return $null
}

$Uv = Find-Uv
if (-not $Uv) {
  Write-ErrMsg "uv not found. Install it first:"
  Write-Host "    powershell -ExecutionPolicy ByPass -c `"irm https://astral.sh/uv/install.ps1 | iex`""
  exit 1
}
Write-Info "uv: $Uv"

# ── venv ──────────────────────────────────────────────────────────────

$VenvDir = Join-Path $RootDir ".venv"
$Python = Join-Path $VenvDir "Scripts\python.exe"
$MineruKit = Join-Path $VenvDir "Scripts\mineru-kit.exe"

if (-not (Test-Path $Python)) {
  Write-Info "Creating uv environment: .venv"
  & $Uv venv $VenvDir
  if ($LASTEXITCODE -ne 0) {
    Write-ErrMsg "Failed to create .venv. Please run manually: $Uv venv .venv"
    exit 1
  }
}
Write-Info "python: $Python"

function Test-PythonImport([string]$Module) {
  & $Python -c "import $Module" 2>$null | Out-Null
  return ($LASTEXITCODE -eq 0)
}

# ── project install ───────────────────────────────────────────────────

if (-not (Test-PythonImport loguru) -or -not (Test-PythonImport gradio)) {
  Write-Info "Project dependencies not found, installing..."
  & $Uv pip install -e "."
  if ($LASTEXITCODE -ne 0) {
    Write-ErrMsg "Failed to install project dependencies."
    Write-Host "        Please install manually: $Uv pip install -e ."
    exit 1
  }
  Write-Ok "Project installed successfully"
}

# ── GPU / VLM engine detection ────────────────────────────────────────
# Windows has no vllm and no mlx. Standalone vlm-server supports lmdeploy
# (NVIDIA) only; llama.cpp runs inline inside api-server/webui (Vulkan/CPU).

function Test-NvidiaGpu {
  $cmd = Get-Command nvidia-smi -ErrorAction SilentlyContinue
  if (-not $cmd) { return $false }
  & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null | Out-Null
  return ($LASTEXITCODE -eq 0)
}

$HasNvidia = Test-NvidiaGpu

if ($env:MINERU_VLM_ENGINE) {
  $VlmEngine = $env:MINERU_VLM_ENGINE
} elseif ($HasNvidia) {
  $VlmEngine = "lmdeploy"
} else {
  $VlmEngine = "inline"
}

if ($VlmEngine -eq "lmdeploy" -and -not (Test-PythonImport lmdeploy)) {
  Write-Info "Detected NVIDIA GPU, installing mineru[full] (lmdeploy)..."
  & $Uv pip install -e ".[full]"
  if ($LASTEXITCODE -ne 0) {
    Write-ErrMsg "Failed to install mineru[full]. Please run manually: $Uv pip install -e .[full]"
    exit 1
  }
  Write-Ok "lmdeploy installed successfully"
} elseif ($VlmEngine -eq "inline") {
  Write-Info "No NVIDIA GPU detected, VLM will run inline via llama.cpp (Vulkan/CPU)"
}

# ── environment ───────────────────────────────────────────────────────
# Model source: default to ModelScope (faster in mainland China). Override by
# pre-setting MINERU_MODEL_SOURCE (auto / huggingface / modelscope / local).
if (-not $env:MINERU_MODEL_SOURCE) { $env:MINERU_MODEL_SOURCE = "modelscope" }

$GpuMemoryUtilization = if ($env:MINERU_GPU_MEMORY_UTILIZATION) { $env:MINERU_GPU_MEMORY_UTILIZATION } else { "0.4" }
$DataParallelSize = if ($env:MINERU_DATA_PARALLEL_SIZE) { $env:MINERU_DATA_PARALLEL_SIZE } else { "1" }
$MaxPages = $env:MINERU_MAX_PAGES

$GradioPort = if ($env:MINERU_GRADIO_PORT) { [int]$env:MINERU_GRADIO_PORT } else { 8400 }
$ApiPort = if ($env:MINERU_API_PORT) { [int]$env:MINERU_API_PORT } else { 8401 }
$OpenAiPort = if ($env:MINERU_OPENAI_PORT) { [int]$env:MINERU_OPENAI_PORT } else { 8402 }
$PortScanSpan = if ($env:MINERU_PORT_SCAN_SPAN) { [int]$env:MINERU_PORT_SCAN_SPAN } else { 98 }

function Find-FreePort([int]$StartPort, [int]$Span) {
  $endPort = $StartPort + $Span
  for ($port = $StartPort; $port -le $endPort; $port++) {
    try {
      $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Any, $port)
      $listener.Start()
      $listener.Stop()
      return $port
    } catch {
      # port busy, keep scanning
    }
  }
  return $null
}

function Pick-Port([int]$PreferredPort, [string]$ServiceName) {
  $selectedPort = Find-FreePort $PreferredPort $PortScanSpan
  if (-not $selectedPort) {
    Write-ErrMsg "no free port found for ${ServiceName} in range ${PreferredPort}-$($PreferredPort + $PortScanSpan)"
    exit 1
  }
  if ($selectedPort -ne $PreferredPort) {
    Write-WarnMsg "${ServiceName} preferred port :${PreferredPort} is busy, using :${selectedPort}"
  }
  return $selectedPort
}

function Build-VlmServerArgs([int]$Port) {
  $args = @("vlm-server", "--engine", $VlmEngine, "--host", "0.0.0.0", "--port", "$Port")
  if ($VlmEngine -ne "mlx") {
    $args += @("--data-parallel-size", $DataParallelSize, "--gpu-memory-utilization", $GpuMemoryUtilization)
  }
  return $args
}

function Start-Service([string[]]$Arguments, [string]$Label) {
  Write-Host "[start] ${Label}"
  return (Start-Process -FilePath $MineruKit -ArgumentList $Arguments -NoNewWindow -PassThru)
}

function Stop-Processes([System.Collections.Generic.List[system.diagnostics.process]]$Processes) {
  foreach ($proc in $Processes) {
    if (-not $proc.HasExited) {
      try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
  }
  Start-Sleep -Milliseconds 500
  foreach ($proc in $Processes) {
    if (-not $proc.HasExited) {
      try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
  }
}

Write-Host "[info] working dir: $RootDir"
Write-Host "[info] model source: $env:MINERU_MODEL_SOURCE"
Write-Host "[info] vlm-engine: $VlmEngine"

switch ($Mode) {
  "gradio" {
    $selectedGradioPort = Pick-Port $GradioPort "gradio"
    $webuiArgs = @("webui", "--server-name", "0.0.0.0", "--server-port", "$selectedGradioPort", "--enable-api")
    if ($MaxPages) { $webuiArgs += @("--max-pages", $MaxPages) }
    Write-Host "[start] webui on :$selectedGradioPort"
    & $MineruKit @webuiArgs
  }
  "api" {
    $selectedApiPort = Pick-Port $ApiPort "api"
    if ($VlmEngine -eq "inline") {
      # No standalone VLM server for llama.cpp; the API server runs VLM inline.
      $apiArgs = @("api-server", "--host", "0.0.0.0", "--port", "$selectedApiPort")
      Write-Host "[start] api on :$selectedApiPort (VLM inline via llama.cpp)"
      & $MineruKit @apiArgs
    } else {
      $selectedOpenAiPort = Pick-Port $OpenAiPort "openai"
      $vlmArgs = Build-VlmServerArgs $selectedOpenAiPort
      $apiArgs = @(
        "api-server", "--host", "0.0.0.0", "--port", "$selectedApiPort",
        "--vlm-server-url", "http://127.0.0.1:$selectedOpenAiPort/v1"
      )
      $pids = [System.Collections.Generic.List[system.diagnostics.process]]::new()
      try {
        $pids.Add((Start-Service $vlmArgs "openai server on :$selectedOpenAiPort"))
        Write-Host "[start] api on :$selectedApiPort (VLM -> :$selectedOpenAiPort)"
        $pids.Add((Start-Service $apiArgs "api server"))
        Write-Host "[ok] started api + vlm services in foreground-managed mode"
        Write-Host "[info] press Ctrl+C to stop all"
        while ($true) {
          $allExited = $true
          foreach ($proc in $pids) {
            $proc.Refresh()
            if (-not $proc.HasExited) { $allExited = $false }
          }
          if ($allExited) { break }
          Start-Sleep -Seconds 2
        }
      } finally {
        Write-Host ""
        Write-Host "[info] stopping all services..."
        Stop-Processes $pids
        Write-Host "[ok] all services stopped"
      }
    }
  }
  "openai" {
    if ($VlmEngine -eq "inline") {
      Write-ErrMsg "openai mode requires a standalone VLM server (lmdeploy on NVIDIA)."
      Write-Host "        On CPU, use 'gradio' or 'api' mode (llama.cpp runs inline)."
      exit 1
    }
    $selectedOpenAiPort = Pick-Port $OpenAiPort "openai"
    $vlmArgs = Build-VlmServerArgs $selectedOpenAiPort
    Write-Host "[start] openai server on :$selectedOpenAiPort"
    & $MineruKit @vlmArgs
  }
  "all" {
    $selectedGradioPort = Pick-Port $GradioPort "gradio"
    $webuiArgs = @("webui", "--server-name", "0.0.0.0", "--server-port", "$selectedGradioPort", "--enable-api")
    if ($MaxPages) { $webuiArgs += @("--max-pages", $MaxPages) }
    if ($VlmEngine -eq "inline") {
      # CPU: webui only; its managed API server runs VLM inline via llama.cpp.
      Write-Host "[start] webui on :$selectedGradioPort (VLM inline via llama.cpp)"
      & $MineruKit @webuiArgs
    } else {
      $selectedOpenAiPort = Pick-Port $OpenAiPort "openai"
      $vlmArgs = Build-VlmServerArgs $selectedOpenAiPort
      $env:MINERU_MODEL_VLM_SERVER_URL = "http://127.0.0.1:$selectedOpenAiPort/v1"
      $pids = [System.Collections.Generic.List[system.diagnostics.process]]::new()
      try {
        $pids.Add((Start-Service $vlmArgs "openai server on :$selectedOpenAiPort"))
        Write-Host "[start] webui on :$selectedGradioPort"
        $pids.Add((Start-Service $webuiArgs "webui"))
        Write-Host "[ok] started all services in foreground-managed mode"
        Write-Host "[info] press Ctrl+C to stop all"
        while ($true) {
          $allExited = $true
          foreach ($proc in $pids) {
            $proc.Refresh()
            if (-not $proc.HasExited) { $allExited = $false }
          }
          if ($allExited) { break }
          Start-Sleep -Seconds 2
        }
      } finally {
        Write-Host ""
        Write-Host "[info] stopping all services..."
        Stop-Processes $pids
        Write-Host "[ok] all services stopped"
      }
    }
  }
  default {
    Write-ErrMsg "Unknown mode: $Mode"
    Print-Usage
    exit 1
  }
}

