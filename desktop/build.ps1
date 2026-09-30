<#
.SYNOPSIS
  Prepare the desktop wheelhouse and (optionally) build the Tauri app.

.DESCRIPTION
  1. Builds a DocVortex wheel from the pinned public commit.
  2. Builds a MinerU wheel from a temporary copy of the repository with the
     docvortex git+ssh dependency patched to a plain registry name, so the
     bundled docvortex wheel satisfies it via --find-links at install time.
  3. Optionally runs `npx tauri build` (skipped with -SkipTauriBuild).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File desktop\build.ps1
#>
[CmdletBinding()]
param(
  [string]$DocVortexRef = "2e2f3a0edfa559c5a9a8420e36aecf9b2afadc8d",
  [switch]$SkipTauriBuild
)

$ErrorActionPreference = "Stop"

$DesktopDir = $PSScriptRoot
$RepoRoot = Split-Path -Parent $DesktopDir
$WheelsDir = Join-Path $DesktopDir "src-tauri\resources\wheels"
$Tmp = Join-Path $env:TEMP "mineru-desktop-build-$(Get-Random)"

try {
  New-Item -ItemType Directory -Path $WheelsDir, $Tmp | Out-Null

  # ── 1. DocVortex wheel (pinned commit, public repo) ────────────────
  Write-Host "[build] cloning DocVortex @ $DocVortexRef"
  git clone --quiet https://github.com/narrativeos/DocVortex.git (Join-Path $Tmp "docvortex")
  git -C (Join-Path $Tmp "docvortex") checkout --quiet $DocVortexRef
  Write-Host "[build] building docvortex wheel"
  uv build (Join-Path $Tmp "docvortex") --wheel -o $WheelsDir

  # ── 2. MinerU wheel (patched docvortex dependency) ─────────────────
  $src = Join-Path $Tmp "mineru-src"
  New-Item -ItemType Directory -Path $src | Out-Null
  Copy-Item -Recurse (Join-Path $RepoRoot "mineru") (Join-Path $src "mineru")
  Copy-Item (Join-Path $RepoRoot "pyproject.toml") (Join-Path $src "pyproject.toml")
  Copy-Item (Join-Path $RepoRoot "README.md") (Join-Path $src "README.md")
  if (Test-Path (Join-Path $RepoRoot "LICENSE.md")) {
    Copy-Item (Join-Path $RepoRoot "LICENSE.md") (Join-Path $src "LICENSE.md")
  }

  $pyPath = Join-Path $src "pyproject.toml"
  $py = Get-Content $pyPath -Raw
  $patched = $py -replace '"docvortex @ git\+ssh://[^"]*"', '"docvortex"'
  if ($patched -eq $py) {
    throw "failed to patch docvortex dependency in pyproject.toml (pattern not found)"
  }
  Set-Content -Path $pyPath -Value $patched -NoNewline
  Write-Host "[build] building mineru wheel"
  uv build $src --wheel -o $WheelsDir

  Write-Host "[build] wheelhouse ready:"
  Get-ChildItem $WheelsDir | ForEach-Object { Write-Host "        $($_.Name)" }
}
finally {
  if (Test-Path $Tmp) { Remove-Item -Recurse -Force $Tmp }
}

if (-not $SkipTauriBuild) {
  Set-Location $DesktopDir
  npm install
  npx tauri build
}
