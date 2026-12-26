<#
.SYNOPSIS
    Run detailed Ledger benchmarks (checker.py) and official contract check (docs/run-benchmark.sh).
.EXAMPLE
    .\run-bench.ps1
    (Runs detailed 15-case report + official MODE=check smoke test)
.EXAMPLE
    .\run-bench.ps1 -Seed 99
.EXAMPLE
    .\run-bench.ps1 -Mode practice -Name "Your Name" -TeamName "your-team" -Email "you@example.com" -EngineName "Ledger"
#>
param(
    [ValidateSet("check", "practice", "final")]
    [string]$Mode = "check",
    [int]$Port = 8787,
    [int]$SitePort = 8790,
    [int]$Seed = 42,
    [string]$Query = "Pine Harbor ferry weekend schedule",
    [string]$Seeds = "",
    [string]$Name = "",
    [string]$TeamName = "",
    [string]$Email = "",
    [string]$EngineName = "Ledger",
    [string]$Pass = "",
    [string]$Resume = "",
    [string]$BenchmarkUrl = "",
    [string]$EngineCmd = "",
    [switch]$SkipDetailed
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$BenchScript = Join-Path $RepoRoot "docs\run-benchmark.sh"

if (-not (Test-Path -LiteralPath $BenchScript)) {
    throw "Benchmark script not found: $BenchScript"
}

function Find-GitBash {
    $candidates = @(
        "C:\Program Files\Git\bin\bash.exe",
        "C:\Program Files (x86)\Git\bin\bash.exe",
        "$env:LOCALAPPDATA\Programs\Git\bin\bash.exe"
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c) { return $c }
    }
    $cmd = Get-Command bash -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Test-PortOpen {
    param([int]$CheckPort)
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect("127.0.0.1", $CheckPort, $null, $null)
        $connected = $iar.AsyncWaitHandle.WaitOne(300, $false) -and $client.Connected
        $client.Close()
        return $connected
    } catch {
        return $false
    }
}

$Bash = Find-GitBash
if (-not $Bash) {
    throw "Git Bash (bash.exe) was not found. Install Git for Windows or add bash.exe to PATH."
}

if (-not $EngineCmd) {
    $EngineCmd = "python server.py --port $Port"
}

if ($Mode -in @("practice", "final") -and -not $Resume) {
    if (-not $Name) { throw "Set -Name for MODE=$Mode (or pass -Resume)." }
    if (-not $TeamName) { throw "Set -TeamName for MODE=$Mode (or pass -Resume)." }
    if (-not $Email) { throw "Set -Email for MODE=$Mode (or pass -Resume)." }
}

Push-Location -LiteralPath $RepoRoot
try {
    # Step 1: Detailed 15-case evaluation report (expected vs result + timing)
    if ($Mode -eq "check" -and -not $SkipDetailed) {
        Write-Host ""
        Write-Host ">>> STEP 1/2: Running detailed test-case benchmark (checker.py --seed $Seed)" -ForegroundColor Cyan
        python checker.py --seed $Seed
        $checkerCode = $LASTEXITCODE
        if ($checkerCode -ne 0) {
            Write-Host "Detailed benchmark reported failures (exit code $checkerCode)." -ForegroundColor Red
            exit $checkerCode
        }
    }

    # Step 2: Official docs/run-benchmark.sh runner
    $tempSiteProc = $null
    if ($Mode -eq "check" -and -not $Seeds) {
        $Seeds = "http://127.0.0.1:$SitePort"
        if (-not (Test-PortOpen -CheckPort $SitePort)) {
            Write-Host ""
            Write-Host "No test site detected on :$SitePort. Starting temporary test site (seed=$Seed)..." -ForegroundColor Yellow
            $tempSiteProc = Start-Process -FilePath "python" -ArgumentList @("-m", "testsites.server", "--port", "$SitePort", "--seed", "$Seed") -WorkingDirectory $RepoRoot -PassThru -WindowStyle Hidden
            $ready = $false
            for ($i = 0; $i -lt 30; $i++) {
                if (Test-PortOpen -CheckPort $SitePort) { $ready = $true; break }
                Start-Sleep -Milliseconds 250
            }
            if (-not $ready) {
                if ($tempSiteProc -and -not $tempSiteProc.HasExited) { Stop-Process -Id $tempSiteProc.Id -Force }
                throw "Temporary test site failed to start on port $SitePort."
            }
        }
    }

    $env:MODE = $Mode
    $env:PORT = "$Port"
    $env:QUERY = $Query
    $env:ENGINE_CMD = $EngineCmd
    $env:ENGINE_NAME = $EngineName
    if ($Seeds) { $env:LEDGER_SEEDS = $Seeds }
    if ($Name) { $env:NAME = $Name }
    if ($TeamName) { $env:TEAM_NAME = $TeamName }
    if ($Email) { $env:EMAIL = $Email }
    if ($Pass) { $env:PASS = $Pass }
    if ($Resume) { $env:RESUME = $Resume }
    if ($BenchmarkUrl) { $env:BENCHMARK_URL = $BenchmarkUrl }

    Write-Host ""
    if ($Mode -eq "check") {
        Write-Host ">>> STEP 2/2: Official agent-search/1 smoke check (docs/run-benchmark.sh)" -ForegroundColor Cyan
        Write-Host "    Port  : 127.0.0.1:$Port"
        Write-Host "    Seeds : $Seeds"
        Write-Host "    Query : $Query"
        Write-Host "    Checks: POST /find (HTTP(S) url) -> POST /inspect (outline + warnings) -> POST /open (slice_id + content + warnings)"
    } else {
        Write-Host ">>> Running official benchmark (MODE=$Mode, PORT=$Port)" -ForegroundColor Cyan
    }

    try {
        & $Bash "docs/run-benchmark.sh"
        $exitCode = $LASTEXITCODE
    } finally {
        if ($tempSiteProc -and -not $tempSiteProc.HasExited) {
            Stop-Process -Id $tempSiteProc.Id -Force -ErrorAction SilentlyContinue
        }
    }

    if ($exitCode -ne 0) {
        Write-Host "Benchmark exited with code $exitCode" -ForegroundColor Red
        exit $exitCode
    }
    Write-Host "All benchmarks completed successfully." -ForegroundColor Green
} finally {
    Pop-Location
}
