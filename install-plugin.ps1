<#
.SYNOPSIS
    Installs PC Control Bridge as a native Antigravity plugin (MCP Server + Side-Pane MCP App).
.DESCRIPTION
    Stages the plugin files and shared Python capture/input/safety engine into:
        %USERPROFILE%\.gemini\config\plugins\pc-control-bridge\
    Creates a local .venv inside the plugin directory and installs minimal MCP dependencies.
.EXAMPLE
    .\install-plugin.ps1
    .\install-plugin.ps1 -RebuildUI
#>

param(
    [switch]$RebuildUI,
    [string]$TargetDir = (Join-Path $env:USERPROFILE ".gemini\config\plugins\pc-control-bridge")
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$PluginSrc = Join-Path $PSScriptRoot "antigravity-plugin"
$AppSrc = Join-Path $PSScriptRoot "app"
$ReqFile = Join-Path $PSScriptRoot "requirements-plugin.txt"
$UiDir = Join-Path $PluginSrc "ui"
$DistHtml = Join-Path $UiDir "dist\app.html"

function Test-RealPython {
    param([string]$Exe, [string[]]$PrefixArgs = @())
    try {
        $ver = & $Exe @PrefixArgs -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -match '^\d+\.\d+$') { return $true }
    } catch {}
    return $false
}

if ($RebuildUI -or -not (Test-Path $DistHtml)) {
    $npm = Get-Command npm -ErrorAction SilentlyContinue
    if (-not $npm) {
        Write-Host "ERROR: dist/app.html is missing and npm is not installed." -ForegroundColor Red
        exit 1
    }
    Write-Host "[Plugin] Building single-file MCP App UI..." -ForegroundColor Cyan
    Push-Location $UiDir
    try {
        & npm install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw "npm install failed." }
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed." }
    } finally {
        Pop-Location
    }
}

Write-Host "[Plugin] Staging plugin files to $TargetDir ..." -ForegroundColor Cyan
New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null

# Copy plugin metadata & assets
Copy-Item -Path (Join-Path $PluginSrc "plugin.json") -Destination $TargetDir -Force
Copy-Item -Path $ReqFile -Destination (Join-Path $TargetDir "requirements-plugin.txt") -Force

# Render mcp_config.json with resolved local Windows paths (repo file stays 100% generic)
$resolvedRoot = ($TargetDir -replace '\\', '/')
$rawMcpCfg = Get-Content -Path (Join-Path $PluginSrc "mcp_config.json") -Raw -Encoding UTF8
$renderedMcpCfg = $rawMcpCfg.Replace('${PLUGIN_ROOT}', $resolvedRoot)
Set-Content -Path (Join-Path $TargetDir "mcp_config.json") -Value $renderedMcpCfg -Encoding UTF8 -NoNewline

foreach ($sub in @("agents", "assets", "rules", "skills", "server")) {
    $srcSub = Join-Path $PluginSrc $sub
    if (Test-Path $srcSub) {
        $dstSub = Join-Path $TargetDir $sub
        if (Test-Path $dstSub) { Remove-Item -Path $dstSub -Recurse -Force }
        Copy-Item -Path $srcSub -Destination $dstSub -Recurse -Force
    }
}

# Copy bundled single-file MCP App HTML
$dstUiDist = Join-Path $TargetDir "ui\dist"
New-Item -ItemType Directory -Path $dstUiDist -Force | Out-Null
Copy-Item -Path $DistHtml -Destination (Join-Path $dstUiDist "app.html") -Force

# Copy shared Python engine modules (app/)
$dstApp = Join-Path $TargetDir "app"
if (Test-Path $dstApp) { Remove-Item -Path $dstApp -Recurse -Force }
New-Item -ItemType Directory -Path $dstApp -Force | Out-Null
foreach ($py in @("__init__.py", "batch.py", "capture.py", "config.py", "game_profiles.py", "input_win32.py", "macros.py", "models.py", "overlay.py", "rules_store.py", "safety.py", "uia_ocr.py", "vdd.py", "windows_win32.py")) {
    Copy-Item -Path (Join-Path $AppSrc $py) -Destination (Join-Path $dstApp $py) -Force
}

# Clean any __pycache__ copied into app/ or server/ (never touch running .venv)
foreach ($cleanSub in @("app", "server")) {
    $cleanPath = Join-Path $TargetDir $cleanSub
    if (Test-Path $cleanPath) {
        Get-ChildItem -Path $cleanPath -Directory -Recurse -Filter "__pycache__" -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# Create or reuse plugin-local .venv
$VenvDir = Join-Path $TargetDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$StampFile = Join-Path $VenvDir ".deps_sha256"
$UvCmd = Get-Command uv -ErrorAction SilentlyContinue

if (-not (Test-Path $VenvPython)) {
    Write-Host "[Plugin] Creating plugin virtual environment (.venv)..." -ForegroundColor Cyan
    if ($UvCmd) {
        & uv venv --python 3.12 $VenvDir
        if ($LASTEXITCODE -ne 0) { & uv venv $VenvDir }
    } elseif (Test-RealPython "py" @("-3")) {
        & py -3 -m venv $VenvDir
    } elseif (Test-RealPython "python") {
        & python -m venv $VenvDir
    } elseif (Test-RealPython "python3") {
        & python3 -m venv $VenvDir
    } else {
        throw "Python 3.10+ (or uv) is required to install the PC Control Bridge plugin."
    }
    if ($LASTEXITCODE -ne 0) { throw "Failed to create plugin .venv." }
}

$ReqHash = (Get-FileHash -Path $ReqFile -Algorithm SHA256).Hash
$CurrentHash = if (Test-Path $StampFile) { (Get-Content -Path $StampFile -Raw).Trim() } else { "" }

if ($ReqHash -ne $CurrentHash) {
    Write-Host "[Plugin] Installing MCP server Python dependencies..." -ForegroundColor Cyan
    if ($UvCmd) {
        & uv pip install --python $VenvPython -r $ReqFile
    } else {
        & $VenvPython -m pip install --upgrade pip --quiet
        & $VenvPython -m pip install -r $ReqFile
    }
    if ($LASTEXITCODE -ne 0) { throw "Failed to install plugin dependencies." }
    Set-Content -Path $StampFile -Value $ReqHash -NoNewline
}

Write-Host ""
Write-Host "========================================================================" -ForegroundColor Green
Write-Host "  PC Control Bridge plugin installed!" -ForegroundColor Green
Write-Host "  Location: $TargetDir"
Write-Host "  Antigravity discovers it automatically."
Write-Host "  Open the 'PC Control Bridge' tab from the side-pane '+' menu or sidebar."
Write-Host "  Safety: Starts PAUSED; only clicking 'Resume' in the panel arms input."
Write-Host "========================================================================" -ForegroundColor Green
