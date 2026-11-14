<#
.SYNOPSIS
  MinerU 本地一键启动（Windows）：首次运行建环境并装依赖，之后只启动服务。

.DESCRIPTION
  setup.sh 的 Windows 对应版，只负责环境与依赖；服务编排全部在 mineru/kit/launch.py
  （单一实现，模式与选项与 Linux / macOS 完全一致）。

    .\setup.ps1                       # 默认 api：VLM 服务 + V1 解析 API
    .\setup.ps1 api|webui|vlm|router|all|status|install|stop|restart|modes

  更新代码或依赖用 .\update.ps1（拉取 → 重装 → 自动重启本 checkout 的服务）。
  停服务用 .\stop.ps1（不需要 .venv，只停本 checkout 拉起的服务）。
    .\setup.ps1 --help

  VLM 引擎由 launch.py 静态决定：有 nvidia-smi → lmdeploy/vllm（auto）；无 NVIDIA →
  inline（解析服务进程内跑 llama.cpp，Vulkan/CPU），因此 CPU 机器上 vlm 模式不可用。

  环境变量：MINERU_VENV / MINERU_EXTRAS / MINERU_SKIP_INSTALL / MINERU_MODEL_SOURCE / MINERU_GPU

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\setup.ps1 api

.EXAMPLE
  $env:MINERU_GPU = "1"; powershell -ExecutionPolicy Bypass -File .\setup.ps1 all
#>
[CmdletBinding()]
param(
  [Parameter(ValueFromRemainingArguments = $true)]
  [string[]]$Arguments = @()
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$VenvDir = if ($env:MINERU_VENV) { $env:MINERU_VENV } else { ".venv" }
$Extras = if ($null -ne $env:MINERU_EXTRAS) { $env:MINERU_EXTRAS } else { "[all]" }
$Python = Join-Path $VenvDir "Scripts\python.exe"
$MineruKit = Join-Path $VenvDir "Scripts\mineru-kit.exe"

function Write-Info([string]$Message) { Write-Host "[setup] $Message" }

# status / stop / --help 是只读或纯环境请求，不创建环境也不装依赖。
$ReadOnly = $false
$SkipInstall = if ($env:MINERU_SKIP_INSTALL) { $true } else { $false }
foreach ($arg in $Arguments) {
  if ($arg -in @("status", "stop", "--help", "-h")) { $ReadOnly = $true; $SkipInstall = $true }
  if ($arg -eq "restart" -or $arg -like "restart-*") { $SkipInstall = $true }
}

function Find-Uv {
  $cmd = Get-Command uv -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  foreach ($candidate in @(
      (Join-Path $env:USERPROFILE ".local\bin\uv.exe"),
      (Join-Path $env:LOCALAPPDATA "Programs\uv\uv.exe"),
      (Join-Path $env:USERPROFILE ".cargo\bin\uv.exe"))) {
    if (Test-Path $candidate) { return $candidate }
  }
  return $null
}

if ($ReadOnly -and -not (Test-Path $Python)) {
  $fallback = Get-Command python -ErrorAction SilentlyContinue
  if (-not $fallback) { Write-Error "需要 Python 3.10+ 才能运行 status；先执行 .\setup.ps1 install。"; exit 1 }
  & $fallback.Source "mineru\kit\launch.py" @Arguments
  exit $LASTEXITCODE
}

$Uv = Find-Uv
if (-not (Test-Path $Python)) {
  if ($Uv) {
    Write-Info "用 uv 创建虚拟环境 $VenvDir"
    & $Uv venv $VenvDir
    if ($LASTEXITCODE -ne 0) { Write-Error "创建 $VenvDir 失败，可手动执行：$Uv venv $VenvDir"; exit 1 }
  } else {
    Write-Error "找不到 uv，无法创建虚拟环境。安装 uv：powershell -ExecutionPolicy ByPass -c `"irm https://astral.sh/uv/install.ps1 | iex`""
    exit 1
  }
}

# 依赖是否就绪以入口命令为准（uv 建的 venv 本来就不带 pip）。
if (-not $SkipInstall -and -not (Test-Path $MineruKit)) {
  Write-Info "安装项目依赖：-e `".$Extras`"（首次运行需要几分钟）"
  if ($Uv) {
    & $Uv pip install -p $Python -e ".$Extras"
  } else {
    & $Python -m pip install --upgrade pip *> $null
    & $Python -m pip install -e ".$Extras"
  }
  if ($LASTEXITCODE -ne 0) { Write-Error "依赖安装失败，可手动执行：& $Python -m pip install -e `".$Extras`""; exit 1 }
  Write-Info "依赖安装完成"
}

& $Python "mineru\kit\launch.py" @Arguments
exit $LASTEXITCODE
