<#
.SYNOPSIS
    Multi-client MCP installer for PC Control Bridge (Antigravity, Claude Desktop, Cursor, Windsurf).
.DESCRIPTION
    First stages the self-contained MCP server + plugin venv via install-plugin.ps1,
    then registers the `pc_control_bridge` stdio MCP server into the selected MCP client config(s)
    without overwriting any existing MCP servers.
.EXAMPLE
    .\install-mcp.ps1 -Client antigravity
    .\install-mcp.ps1 -Client claude
    .\install-mcp.ps1 -Client cursor
    .\install-mcp.ps1 -Client windsurf
    .\install-mcp.ps1 -Client all
#>

param(
    [ValidateSet("antigravity", "claude", "cursor", "windsurf", "all")]
    [string]$Client = "antigravity",
    [switch]$RebuildUI,
    [string]$PluginDir = (Join-Path $env:USERPROFILE ".gemini\config\plugins\pc-control-bridge")
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

# Always stage/update the plugin runtime (.venv + server + app modules)
$installArgs = @{ TargetDir = $PluginDir }
if ($RebuildUI) { $installArgs["RebuildUI"] = $true }
& (Join-Path $PSScriptRoot "install-plugin.ps1") @installArgs
if ($LASTEXITCODE -ne 0) { throw "install-plugin.ps1 failed." }

$pythonExe = (Join-Path $PluginDir ".venv\Scripts\python.exe") -replace '\\', '/'
$serverPy  = (Join-Path $PluginDir "server\mcp_server.py") -replace '\\', '/'

function Merge-McpClientConfig {
    param(
        [string]$ClientName,
        [string]$ConfigPath
    )

    $dir = Split-Path -Path $ConfigPath -Parent
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }

    $cfg = @{}
    if (Test-Path $ConfigPath) {
        $raw = Get-Content -Path $ConfigPath -Raw -Encoding UTF8
        if ($raw -and $raw.Trim().Length -gt 0) {
            $parsed = $raw | ConvertFrom-Json
            foreach ($p in $parsed.PSObject.Properties) {
                $cfg[$p.Name] = $p.Value
            }
        }
    }

    $servers = @{}
    if ($cfg.ContainsKey("mcpServers") -and $null -ne $cfg["mcpServers"]) {
        foreach ($p in $cfg["mcpServers"].PSObject.Properties) {
            $servers[$p.Name] = $p.Value
        }
    }

    $servers["pc_control_bridge"] = [ordered]@{
        command = $pythonExe
        args    = @($serverPy)
        env     = [ordered]@{
            PCB_START_PAUSED = "true"
            PYTHONUTF8       = "1"
        }
    }
    $cfg["mcpServers"] = $servers

    $json = $cfg | ConvertTo-Json -Depth 10
    Set-Content -Path $ConfigPath -Value $json -Encoding UTF8
    Write-Host "[MCP] Registered pc_control_bridge for $ClientName -> $ConfigPath" -ForegroundColor Green
}

$targets = @()
switch ($Client) {
    "antigravity" { } # Already handled by install-plugin.ps1
    "claude"      { $targets += @{ Name = "Claude Desktop"; Path = (Join-Path $env:APPDATA "Claude\claude_desktop_config.json") } }
    "cursor"      { $targets += @{ Name = "Cursor";         Path = (Join-Path $env:USERPROFILE ".cursor\mcp.json") } }
    "windsurf"    { $targets += @{ Name = "Windsurf";       Path = (Join-Path $env:USERPROFILE ".codeium\windsurf\mcp_config.json") } }
    "all"         {
        $targets += @{ Name = "Claude Desktop"; Path = (Join-Path $env:APPDATA "Claude\claude_desktop_config.json") }
        $targets += @{ Name = "Cursor";         Path = (Join-Path $env:USERPROFILE ".cursor\mcp.json") }
        $targets += @{ Name = "Windsurf";       Path = (Join-Path $env:USERPROFILE ".codeium\windsurf\mcp_config.json") }
    }
}

foreach ($t in $targets) {
    Merge-McpClientConfig -ClientName $t.Name -ConfigPath $t.Path
}

Write-Host ""
Write-Host "Done! Restart your MCP client to load pc_control_bridge (starts in Safe Mode: PAUSED)." -ForegroundColor Cyan
