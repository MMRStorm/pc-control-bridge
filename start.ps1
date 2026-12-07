param(
    [int]$Port = 8765,
    [switch]$StrictPort,
    [switch]$StartActive,
    [switch]$WithVirtualDisplay,
    [switch]$DisableVirtualDisplayOnExit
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

function Test-TcpPortAvailable {
    param([int]$CheckPort)
    $listener = $null
    try {
        $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $CheckPort)
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($listener) { $listener.Stop() }
    }
}

$SelectedPort = $Port
if (-not (Test-TcpPortAvailable -CheckPort $SelectedPort)) {
    if ($StrictPort) {
        Write-Host "[PC Control Bridge] ERROR: Port $SelectedPort is already in use (-StrictPort specified)." -ForegroundColor Red
        exit 1
    }
    $found = $false
    for ($p = $Port + 1; $p -le ($Port + 25); $p++) {
        if (Test-TcpPortAvailable -CheckPort $p) {
            Write-Host "[PC Control Bridge] Port $SelectedPort is already in use -> automatically switching to port $p." -ForegroundColor Yellow
            $SelectedPort = $p
            $found = $true
            break
        }
    }
    if (-not $found) {
        Write-Host "[PC Control Bridge] ERROR: Could not find a free port between $Port and $($Port + 25)." -ForegroundColor Red
        exit 1
    }
}

$env:PCB_HOST = "127.0.0.1"
$env:PCB_PORT = "$SelectedPort"
if ($StartActive) {
    $env:PCB_START_PAUSED = "false"
}

$VddScript = Join-Path $PSScriptRoot "scripts\vdd.ps1"
if ($WithVirtualDisplay -and (Test-Path $VddScript)) {
    Write-Host "[PC Control Bridge] Enabling optional Virtual Display Driver..." -ForegroundColor Cyan
    & powershell -NoProfile -ExecutionPolicy Bypass -File $VddScript -Action enable -NoPause
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[PC Control Bridge] Virtual Display Driver could not be enabled (continuing with physical monitors)." -ForegroundColor Yellow
    } else {
        Start-Sleep -Seconds 2
    }
}

Write-Host "[PC Control Bridge] Starting local server on http://127.0.0.1:$SelectedPort ..." -ForegroundColor Green
try {
    & $VenvPython -m uvicorn app.main:app --host 127.0.0.1 --port $SelectedPort
} finally {
    if ($DisableVirtualDisplayOnExit -and (Test-Path $VddScript)) {
        Write-Host "[PC Control Bridge] Disabling optional Virtual Display Driver..." -ForegroundColor Cyan
        & powershell -NoProfile -ExecutionPolicy Bypass -File $VddScript -Action disable -NoPause
    }
}
