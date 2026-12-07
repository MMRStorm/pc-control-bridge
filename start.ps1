param(
    [int]$Port = 8765,
    [switch]$StartActive
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$VenvDir = Join-Path $PSScriptRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$ReqFile = Join-Path $PSScriptRoot "requirements.txt"
$StampFile = Join-Path $VenvDir ".deps_sha256"

function Test-RealPython {
    param([string]$Exe, [string[]]$PrefixArgs = @())
    try {
        $ver = & $Exe @PrefixArgs -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -match '^\d+\.\d+$') {
            return $true
        }
    } catch {}
    return $false
}

$UvCmd = Get-Command uv -ErrorAction SilentlyContinue

if (-not (Test-Path $VenvPython)) {
    Write-Host "[PC Control Bridge] Creating local virtual environment (.venv)..." -ForegroundColor Cyan
    if ($UvCmd) {
        & uv venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv using uv." }
    } elseif (Test-RealPython "py" @("-3")) {
        & py -3 -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv using py -3." }
    } elseif (Test-RealPython "python") {
        & python -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv using python." }
    } elseif (Test-RealPython "python3") {
        & python3 -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv using python3." }
    } else {
        Write-Host ""
        Write-Host "ERROR: Python 3.10+ (or uv) was not found in PATH." -ForegroundColor Red
        Write-Host "Install Python from https://www.python.org/downloads/windows/ and try again." -ForegroundColor Yellow
        exit 1
    }
}

$ReqHash = (Get-FileHash -Path $ReqFile -Algorithm SHA256).Hash
$CurrentHash = if (Test-Path $StampFile) { (Get-Content -Path $StampFile -Raw).Trim() } else { "" }

if ($ReqHash -ne $CurrentHash) {
    Write-Host "[PC Control Bridge] Installing dependencies..." -ForegroundColor Cyan
    if ($UvCmd) {
        & uv pip install --python $VenvPython -r $ReqFile
    } else {
        & $VenvPython -m pip install --upgrade pip --quiet
        & $VenvPython -m pip install -r $ReqFile
    }
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
    Set-Content -Path $StampFile -Value $ReqHash -NoNewline
}

$env:PCB_HOST = "127.0.0.1"
$env:PCB_PORT = "$Port"
if ($StartActive) {
    $env:PCB_START_PAUSED = "false"
}

Write-Host "[PC Control Bridge] Starting local server on http://127.0.0.1:$Port ..." -ForegroundColor Green
& $VenvPython -m uvicorn app.main:app --host 127.0.0.1 --port $Port
