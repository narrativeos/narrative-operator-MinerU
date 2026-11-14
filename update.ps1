<#
.SYNOPSIS
  MinerU 更新入口（Windows）：拉取当前分支的远端更新 -> 更新依赖 -> 自动重启服务。

.DESCRIPTION
  update.sh 的 Windows 对应版。停启与 mode 反推只有一份实现，在 mineru/kit/launch.py：
  这里只做「识别在跑的服务 -> git pull -> setup.ps1 重启」的编排。

    .\update.ps1                  # 在跑：停掉旧服务，用新代码与新依赖按原样重启；没在跑：只更新，不启动
    .\update.ps1 install          # 只更新代码与依赖，不碰服务
    .\update.ps1 api|webui|...    # 更新后用这个 mode 启动（没在跑也会启动）

  upstream（opendatalab/MinerU）只读，同步上游请按 fork-remote.md 手动 merge。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\update.ps1

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\update.ps1 webui
#>
[CmdletBinding()]
param(
  [Parameter(ValueFromRemainingArguments = $true)]
  [string[]]$Arguments = @()
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

function Write-Info([string]$Message) { Write-Host "[update] $Message" }

if (-not (Test-Path (Join-Path $PSScriptRoot ".git"))) {
  Write-Error "这里不是 git checkout（缺少 .git），只能手动更新后重跑 .\setup.ps1。"
  exit 1
}

$Action = "auto"
if ($Arguments.Count -gt 0) {
  $first = [string]$Arguments[0]
  if ($first -in @("install", "api", "webui", "vlm", "router", "all", "restart")) {
    $Action = $first
    if ($Arguments.Count -gt 1) { $Arguments = $Arguments[1..($Arguments.Count - 1)] } else { $Arguments = @() }
  }
}

# 在跑的服务用启动器的归属判定来问（launch.py modes：退出码 0 有 / 1 没有 / 2 读不到）。
# 这一步在 git merge 之前：旧服务还在跑时重装 editable 包，import 会落在半新半旧的树上。
$Python = if (Test-Path ".venv\Scripts\python.exe") {
  ".venv\Scripts\python.exe"
} else {
  $found = Get-Command python -ErrorAction SilentlyContinue
  if ($found) { $found.Source } else { $null }
}
if (-not $Python) {
  Write-Error "需要 Python 3.10+ 才能识别在跑的服务（launcher 只用标准库）。"
  exit 1
}

if ($Action -eq "auto") {
  & $Python "mineru\kit\launch.py" modes | Out-Null
  switch ($LASTEXITCODE) {
    0 { $Action = "restart" }
    1 { $Action = "install" }
    2 {
      Write-Error "无法识别在跑的服务；先 .\setup.ps1 status 确认，再手动 .\stop.ps1 + .\setup.ps1。"
      exit 1
    }
  }
}

$Branch = (& git symbolic-ref --short HEAD 2>$null)
if (-not $Branch) { Write-Error "HEAD 不在分支上（detached）；先切回分支再更新。"; exit 1 }
$Branch = ([string]$Branch).Trim()
$Remote = (& git config --get "branch.$Branch.remote" 2>$null)
if (-not $Remote) { $Remote = "origin"; Write-Info "分支 $Branch 没有配置远端，按默认用 $Remote。" }
$Remote = ([string]$Remote).Trim()

Write-Info "从 $Remote/$Branch 拉取更新（ff-only，不动本地提交）"
& git fetch $Remote $Branch
if ($LASTEXITCODE -ne 0) { Write-Error "git fetch $Remote $Branch 失败；检查网络与远端配置。"; exit 1 }
$Behind = [int]((& git rev-list --count "HEAD..$Remote/$Branch") | Select-Object -Last 1)
if ($Behind -eq 0) {
  Write-Info "$Branch 已是最新（$Remote/$Branch 没有新提交）。"
} else {
  # ff 会把未提交的本地改动烘进本次更新，而本脚本既不提交也不回滚：带冲突风险时报错退出。
  & git --no-optional-locks diff --quiet
  if ($LASTEXITCODE -ne 0) { Write-Error "工作区有未提交改动；先提交或 stash 再更新。"; exit 1 }
  & git --no-optional-locks diff --cached --quiet
  if ($LASTEXITCODE -ne 0) { Write-Error "暂存区有未提交改动；先提交或 unstage 再更新。"; exit 1 }
  & git merge --ff-only "$Remote/$Branch"
  if ($LASTEXITCODE -ne 0) { Write-Error "$Branch 与 $Remote/$Branch 已分叉，无法 ff-only；请手动 rebase/merge 后再跑。"; exit 1 }
  Write-Info "已前进 $Behind 个提交。"
}

if ($Action -eq "install") {
  Write-Info "更新代码与依赖：.\setup.ps1 install $($Arguments -join ' ')"
  & ".\setup.ps1" install @Arguments
} else {
  Write-Info "重启服务（含依赖重装）：.\setup.ps1 $Action $($Arguments -join ' ')"
  & ".\setup.ps1" $Action @Arguments
}
exit $LASTEXITCODE
