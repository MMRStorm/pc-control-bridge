<#
.SYNOPSIS
    Uninstalls the PC Control Bridge Antigravity plugin from %USERPROFILE%\.gemini\config\plugins\.
#>

param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE ".gemini\config\plugins\pc-control-bridge")
)

$ErrorActionPreference = "Stop"

if (Test-Path $TargetDir) {
    Write-Host "[Plugin] Removing $TargetDir ..." -ForegroundColor Yellow
    Remove-Item -Path $TargetDir -Recurse -Force
    Write-Host "[Plugin] PC Control Bridge plugin removed." -ForegroundColor Green
} else {
    Write-Host "[Plugin] Plugin directory not found ($TargetDir). Nothing to remove." -ForegroundColor Gray
}
