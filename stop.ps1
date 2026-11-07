# MinerU 停止入口（Windows）：停掉本 checkout 拉起的服务；别的 checkout 不受影响。
#   .\stop.ps1
# 停止不需要 .venv，也不需要已装依赖——只需一个能跑 mineru\kit\launch.py 的 Python 3.10+。
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$python = $null
if (Test-Path ".venv\Scripts\python.exe") {
    $python = ".venv\Scripts\python.exe"
} else {
    foreach ($name in @("python", "python3", "py")) {
        $found = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        & $found.Source -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { $python = $found.Source; break }
    }
}
if (-not $python) {
    Write-Host "[stop] 需要一个 Python 3.10+（不导入本项目任何模块）。" -ForegroundColor Red
    exit 1
}

& $python "mineru\kit\launch.py" stop
exit $LASTEXITCODE
