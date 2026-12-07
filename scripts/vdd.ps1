<#
.SYNOPSIS
    Optional Virtual Display Driver (VDD) helper for PC Control Bridge.
.DESCRIPTION
    Checks, installs (via winget: VirtualDrivers.Virtual-Display-Driver), enables,
    or disables a Windows Virtual Display Driver (MTT VDD, IddSampleDriver, Parsec VDD,
    Sunshine/Apollo SudoVDA) so AI agents can use a dedicated virtual monitor without
    hall-of-mirrors feedback.
.EXAMPLE
    .\scripts\vdd.ps1 status
    .\scripts\vdd.ps1 install
    .\scripts\vdd.ps1 enable
    .\scripts\vdd.ps1 disable
#>

param(
    [ValidateSet("status", "install", "enable", "disable", "toggle")]
    [string]$Action = "status",
    [switch]$NoPause
)

$ErrorActionPreference = "Stop"

$VddPatterns = @(
    "*Virtual Display*",
    "*MttVDD*",
    "*IddSampleDriver*",
    "*Parsec Virtual*",
    "*SudoVDA*",
    "*Indirect Display*",
    "*Amyuni*",
    "*LuminonCore*"
)

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-SelfElevated {
    param(
        [ValidateSet("install", "enable", "disable", "toggle")]
        [string]$RequestedAction
    )
    Write-Host "[VDD] Administrator permission is required for '$RequestedAction'. Opening UAC prompt..." -ForegroundColor Yellow
    $safeScript = $PSCommandPath.Replace('"', '\"')
    $argList = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", "`"$safeScript`"",
        "-Action", $RequestedAction,
        "-NoPause"
    )
    $proc = Start-Process -FilePath "powershell.exe" -ArgumentList $argList -Verb RunAs -Wait -PassThru
    exit $proc.ExitCode
}

function Get-VddDevices {
    $allDisplay = @(Get-PnpDevice -Class Display -ErrorAction SilentlyContinue)
    $matched = @()
    foreach ($dev in $allDisplay) {
        $name = "$($dev.FriendlyName)"
        $id = "$($dev.InstanceId)"
        $hit = $false
        foreach ($pat in $VddPatterns) {
            if ($name -like $pat -or $id -like $pat) {
                $hit = $true
                break
            }
        }
        if ($hit) {
            $matched += $dev
        }
    }
    return $matched
}

function Show-VddStatus {
    $devices = @(Get-VddDevices)
    if ($devices.Count -eq 0) {
        Write-Host "[VDD] No Virtual Display Driver detected." -ForegroundColor Yellow
        Write-Host "      Install the open-source Virtual Display Driver (optional) with:" -ForegroundColor Gray
        Write-Host "      .\scripts\vdd.ps1 install" -ForegroundColor Cyan
        return
    }
    Write-Host "[VDD] Detected Virtual Display Driver adapter(s):" -ForegroundColor Green
    foreach ($d in $devices) {
        $isEnabled = ($d.Status -eq "OK" -and $d.Problem -ne 22)
        $stateText = if ($isEnabled) { "ENABLED" } else { "DISABLED" }
        $color = if ($isEnabled) { "Green" } else { "Yellow" }
        Write-Host ("  - [{0}] {1} ({2})" -f $stateText, $d.FriendlyName, $d.InstanceId) -ForegroundColor $color
    }
}

switch ($Action) {
    "status" {
        Show-VddStatus
    }
    "install" {
        if (-not (Test-IsAdmin)) {
            Invoke-SelfElevated -RequestedAction "install"
        }
        $winget = Get-Command winget -ErrorAction SilentlyContinue
        if (-not $winget) {
            Write-Host "[VDD] ERROR: winget was not found. Install manually from:" -ForegroundColor Red
            Write-Host "      https://github.com/VirtualDrivers/Virtual-Display-Driver/releases" -ForegroundColor Cyan
            exit 1
        }
        Write-Host "[VDD] Installing VirtualDrivers.Virtual-Display-Driver via winget..." -ForegroundColor Cyan
        & winget install --id=VirtualDrivers.Virtual-Display-Driver -e --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[VDD] winget exited with code $LASTEXITCODE." -ForegroundColor Yellow
            exit $LASTEXITCODE
        }
        Write-Host "[VDD] Installation finished. Looking for VDD Control.exe..." -ForegroundColor Green
        $pkg = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\VirtualDrivers.Virtual-Display-Driver*" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($pkg) {
            $exe = Join-Path $pkg.FullName "VDD Control.exe"
            if (Test-Path $exe) {
                try {
                    $lnkPath = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\VDD Control.lnk"
                    $ws = New-Object -ComObject WScript.Shell
                    $sc = $ws.CreateShortcut($lnkPath)
                    $sc.TargetPath = $exe
                    $sc.WorkingDirectory = $pkg.FullName
                    $sc.Description = "Virtual Display Driver Control (MTT VDD)"
                    $sc.Save()
                    Write-Host "[VDD] Added 'VDD Control' shortcut to Windows Start Menu." -ForegroundColor Cyan
                } catch {}
                Write-Host "[VDD] Launching VDD Control.exe -> click 'Install Driver' to attach your virtual monitor." -ForegroundColor Cyan
                Start-Process -FilePath $exe -WorkingDirectory $pkg.FullName
            }
        }
        Write-Host "[VDD] Tip: in Windows Display Settings, choose 'Extend these displays' (100% scale recommended)." -ForegroundColor Green
        Show-VddStatus
    }
    "enable" {
        if (-not (Test-IsAdmin)) {
            Invoke-SelfElevated -RequestedAction "enable"
        }
        $devices = @(Get-VddDevices)
        if ($devices.Count -eq 0) {
            Write-Host "[VDD] No Virtual Display Driver found. Run '.\scripts\vdd.ps1 install' first." -ForegroundColor Red
            exit 1
        }
        foreach ($d in $devices) {
            Write-Host "[VDD] Enabling $($d.FriendlyName) ($($d.InstanceId))..." -ForegroundColor Cyan
            Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false
        }
        Start-Sleep -Seconds 2
        Show-VddStatus
    }
    "disable" {
        if (-not (Test-IsAdmin)) {
            Invoke-SelfElevated -RequestedAction "disable"
        }
        $devices = @(Get-VddDevices)
        if ($devices.Count -eq 0) {
            Write-Host "[VDD] No Virtual Display Driver found." -ForegroundColor Yellow
            exit 0
        }
        foreach ($d in $devices) {
            Write-Host "[VDD] Disabling $($d.FriendlyName) ($($d.InstanceId))..." -ForegroundColor Cyan
            Disable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false
        }
        Show-VddStatus
    }
    "toggle" {
        $devices = @(Get-VddDevices)
        if ($devices.Count -eq 0) {
            Write-Host "[VDD] No Virtual Display Driver found. Run '.\scripts\vdd.ps1 install' first." -ForegroundColor Red
            exit 1
        }
        $anyEnabled = $false
        foreach ($d in $devices) {
            if ($d.Status -eq "OK" -and $d.Problem -ne 22) { $anyEnabled = $true }
        }
        $nextAction = if ($anyEnabled) { "disable" } else { "enable" }
        & $PSCommandPath -Action $nextAction -NoPause:$NoPause
    }
}
