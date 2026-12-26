<#
.SYNOPSIS
    Launch Ledger test sites, engine, and Demo Evidence Viewer in three separate terminal windows.
.PARAMETER Seed
    Random seed for the local test sites (default: 42).
.PARAMETER SitePort
    Port for the test-site server (default: 8790).
.PARAMETER EnginePort
    Port for the Ledger engine (default: 8787).
.PARAMETER ViewerPort
    Port for the Demo Evidence Viewer (default: 8788).
.PARAMETER OpenBrowser
    Open the viewer URL in the default browser after starting.
#>
param(
    [int]$Seed = 42,
    [int]$SitePort = 8790,
    [int]$EnginePort = 8787,
    [int]$ViewerPort = 8788,
    [switch]$OpenBrowser
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$SiteUrl = "http://127.0.0.1:$SitePort"
$EngineUrl = "http://127.0.0.1:$EnginePort"
$ViewerUrl = "http://127.0.0.1:$ViewerPort"

function Start-TerminalWindow {
    param(
        [string]$Title,
        [string]$Command
    )
    $wrapped = "Set-Location -LiteralPath '$RepoRoot'; `$Host.UI.RawUI.WindowTitle = '$Title'; Write-Host '=== $Title ===' -ForegroundColor Cyan; $Command"
    Start-Process -FilePath "powershell.exe" -ArgumentList @(
        "-NoExit",
        "-ExecutionPolicy", "Bypass",
        "-Command", $wrapped
    ) | Out-Null
}

Write-Host "Starting Ledger services from $RepoRoot ..." -ForegroundColor Green

# 1. Randomized local test sites
Start-TerminalWindow -Title "Ledger Test Sites (:$SitePort)" -Command "python -m testsites.server --port $SitePort --seed $Seed"

# 2. Ledger evidence engine
Start-TerminalWindow -Title "Ledger Engine (:$EnginePort)" -Command "`$env:LEDGER_SEEDS='$SiteUrl'; Write-Host 'LEDGER_SEEDS='$env:LEDGER_SEEDS; python server.py --port $EnginePort"

# 3. Demo Evidence Viewer
Start-TerminalWindow -Title "Ledger Viewer (:$ViewerPort)" -Command "python viewer/server.py --port $ViewerPort --engine $EngineUrl"

Write-Host ""
Write-Host "Opened 3 terminal windows:" -ForegroundColor Green
Write-Host "  Test Sites : $SiteUrl (seed=$Seed)"
Write-Host "  Engine     : $EngineUrl"
Write-Host "  Viewer     : $ViewerUrl"

if ($OpenBrowser) {
    Start-Sleep -Seconds 2
    Start-Process $ViewerUrl
}
