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
    [string]$LogDir = "",
    [switch]$SkipDetailed
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$BenchScript = Join-Path $RepoRoot "docs\run-benchmark.sh"
if (-not $LogDir) { $LogDir = Join-Path $RepoRoot "logs" }
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

$RunStamp = (Get-Date).ToString("yyyyMMdd-HHmmss")
$HistoryPath = Join-Path $LogDir "history.jsonl"
$TraceLogPath = Join-Path $LogDir "trace-$RunStamp-$Mode.jsonl"
$RawLogPath = Join-Path $LogDir "run-$RunStamp-$Mode.log"

function Redact-Secrets {
    param([string]$Line)
    if ($null -eq $Line) { return "" }
    $out = $Line -replace '(Resume handle \(keep private\):\s*[\w-]+)\.[\w-]+', '$1.[REDACTED]'
    $out = $out -replace '(/run#[\w-]+)\.[\w-]+', '$1.[REDACTED]'
    return $out
}

function Append-Utf8Line {
    param([string]$Path, [string]$Line)
    [System.IO.File]::AppendAllText($Path, $Line + [Environment]::NewLine, [System.Text.UTF8Encoding]::new($false))
}

function Write-BenchmarkReport {
    param(
        [object]$RunData,
        [string]$OutPrefix,
        [string]$ServiceBase,
        [string]$RawLog,
        [string]$TraceLog,
        [string]$HistPath
    )
    $result = $RunData.result
    $tasks = @()
    if ($result -and $result.tasks) { $tasks = @($result.tasks) }

    $passedTasks = @($tasks | Where-Object { $_.grade -and $_.grade.solved -eq $true })
    $failedTasks = @($tasks | Where-Object { -not ($_.grade -and $_.grade.solved -eq $true) })

    $sanitized = [ordered]@{
        loggedAt     = (Get-Date).ToString("o")
        runId        = $RunData.runId
        kind         = $RunData.kind
        engineName   = $RunData.engineName
        teamName     = $RunData.teamName
        state        = $RunData.state
        solved       = if ($result) { $result.solved } else { $null }
        total        = if ($result) { $result.total } else { $null }
        medianTokens = if ($result) { $result.medianTokens } else { $null }
        byBlocker    = if ($result) { $result.byBlocker } else { $null }
        passed       = @($passedTasks | ForEach-Object { $_.id })
        failed       = @($failedTasks | ForEach-Object {
            [ordered]@{
                id          = $_.id
                blocker     = $_.blocker
                reason      = if ($_.grade) { $_.grade.reason } else { $null }
                replyTokens = if ($_.grade) { $_.grade.replyTokens } else { $null }
                title       = $_.title
            }
        })
        tasks        = $tasks
        rawLog       = $RawLog
        traceLog     = $TraceLog
    }

    $jsonPath = "$OutPrefix.json"
    $txtPath = "$OutPrefix.log"
    [System.IO.File]::WriteAllText($jsonPath, ($sanitized | ConvertTo-Json -Depth 10), [System.Text.UTF8Encoding]::new($false))

    $lines = New-Object System.Collections.Generic.List[string]
    $lines.Add("=" * 78)
    $lines.Add("Benchmark Run Report: $($RunData.runId) ($($RunData.kind))")
    $lines.Add("Logged At    : $($sanitized.loggedAt)")
    $lines.Add("Team / Engine: $($RunData.teamName) / $($RunData.engineName)")
    $lines.Add("State        : $($RunData.state)")
    if ($result) {
        $lines.Add("Score        : $($result.solved)/$($result.total) solved (medianTokens=$($result.medianTokens))")
    }
    $lines.Add("Raw Log      : $RawLog")
    $lines.Add("Trace Log    : $TraceLog")
    $lines.Add("=" * 78)
    if ($result -and $result.byBlocker) {
        $lines.Add("")
        $lines.Add("By Blocker:")
        foreach ($prop in ($result.byBlocker.PSObject.Properties | Sort-Object { [int]$_.Name })) {
            $b = $prop.Value
            $lines.Add(("  Blocker {0,2}: {1}/{2} solved" -f [int]$prop.Name, $b.solved, $b.total))
        }
    }
    $lines.Add("")
    $lines.Add("PASSED ($($passedTasks.Count)):")
    foreach ($t in $passedTasks) {
        $tok = if ($t.grade) { $t.grade.replyTokens } else { "-" }
        $lines.Add(("  [PASS] {0,-8} B{1,-2} {2,6} tok | {3}" -f $t.id, $t.blocker, $tok, $t.title))
    }
    $lines.Add("")
    $lines.Add("FAILED ($($failedTasks.Count)):")
    foreach ($t in $failedTasks) {
        $tok = if ($t.grade) { $t.grade.replyTokens } else { "-" }
        $reason = if ($t.grade -and $t.grade.reason) { $t.grade.reason } else { "unknown" }
        $lines.Add(("  [FAIL] {0,-8} B{1,-2} {2,6} tok | {3,-14} | {4}" -f $t.id, $t.blocker, $tok, $reason, $t.title))
    }
    [System.IO.File]::WriteAllText($txtPath, ($lines -join [Environment]::NewLine) + [Environment]::NewLine, [System.Text.UTF8Encoding]::new($false))

    $histEntry = [ordered]@{
        loggedAt     = $sanitized.loggedAt
        mode         = $RunData.kind
        runId        = $RunData.runId
        engineName   = $RunData.engineName
        teamName     = $RunData.teamName
        state        = $RunData.state
        solved       = $sanitized.solved
        total        = $sanitized.total
        medianTokens = $sanitized.medianTokens
        passed       = $sanitized.passed
        failedIds    = @($failedTasks | ForEach-Object { $_.id })
        reportJson   = $jsonPath
        reportLog    = $txtPath
        traceLog     = $TraceLog
    }
    Append-Utf8Line -Path $HistPath -Line ($histEntry | ConvertTo-Json -Compress -Depth 6)

    Write-Host ""
    foreach ($ln in $lines) {
        if ($ln -match '^\s+\[PASS\]') { Write-Host $ln -ForegroundColor Green }
        elseif ($ln -match '^\s+\[FAIL\]') { Write-Host $ln -ForegroundColor Red }
        else { Write-Host $ln }
    }
    Write-Host "Saved JSON report : $jsonPath" -ForegroundColor Cyan
    Write-Host "Saved text report : $txtPath" -ForegroundColor Cyan
    Write-Host "Saved trace log   : $TraceLog" -ForegroundColor Cyan
    Write-Host "Appended history  : $HistPath" -ForegroundColor Cyan
}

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
    if ($Email -notmatch '^[^@\s<>"'']+@[^@\s<>"'']+\.[^@\s<>"'']+$') {
        throw "Invalid -Email '$Email'. Pass your real email address (not a placeholder like '<confirmed>')."
    }
}

Push-Location -LiteralPath $RepoRoot
try {
    Append-Utf8Line -Path $RawLogPath -Line ("=== run-bench.ps1 start: {0} | Mode={1} | Engine={2} | Team={3} ===" -f (Get-Date).ToString("o"), $Mode, $EngineName, $TeamName)

    # Step 1: Detailed 15-case evaluation report (expected vs result + timing)
    $checkerPassed = @()
    $checkerFailed = @()
    $checkerSummary = ""
    if ($Mode -eq "check" -and -not $SkipDetailed) {
        Write-Host ""
        Write-Host ">>> STEP 1/2: Running detailed test-case benchmark (checker.py --seed $Seed)" -ForegroundColor Cyan
        Append-Utf8Line -Path $RawLogPath -Line "--- STEP 1/2: checker.py --seed $Seed ---"
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & python checker.py --seed $Seed 2>&1 | ForEach-Object {
                $line = if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.ToString() } else { "$_" }
                Write-Host $line
                Append-Utf8Line -Path $RawLogPath -Line $line
                if ($line -match '^\[PASS\]\s+(#\d+\s+.+)$') { $checkerPassed += $Matches[1] }
                elseif ($line -match '^\[FAIL\]\s+(#\d+\s+.+)$') { $checkerFailed += $Matches[1] }
                elseif ($line -match '^Summary\s+.+$') { $checkerSummary = $line }
            }
            $checkerCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($checkerCode -ne 0) {
            $histEntry = [ordered]@{
                loggedAt   = (Get-Date).ToString("o")
                mode       = "check"
                seed       = $Seed
                status     = "failed"
                passed     = $checkerPassed.Count
                failed     = $checkerFailed.Count
                failedList = $checkerFailed
                summary    = $checkerSummary
                rawLog     = $RawLogPath
                traceLog   = $TraceLogPath
            }
            Append-Utf8Line -Path $HistoryPath -Line ($histEntry | ConvertTo-Json -Compress -Depth 4)
            Write-Host "Detailed benchmark reported failures (exit code $checkerCode). Log: $RawLogPath" -ForegroundColor Red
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
    $prevDebugLog = $env:LEDGER_DEBUG_LOG
    if (-not $env:LEDGER_DEBUG_LOG) { $env:LEDGER_DEBUG_LOG = $TraceLogPath }
    else { $TraceLogPath = $env:LEDGER_DEBUG_LOG }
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
        Append-Utf8Line -Path $RawLogPath -Line "--- STEP 2/2: docs/run-benchmark.sh (MODE=check) ---"
    } else {
        Write-Host ">>> Running official benchmark (MODE=$Mode, PORT=$Port)" -ForegroundColor Cyan
        Write-Host "    Raw log   : $RawLogPath"
        Write-Host "    Trace log : $TraceLogPath"
        Append-Utf8Line -Path $RawLogPath -Line "--- docs/run-benchmark.sh (MODE=$Mode) ---"
    }

    $capturedRunId = ""
    $capturedRunKey = ""
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Bash "docs/run-benchmark.sh" 2>&1 | ForEach-Object {
            $line = if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.ToString() } else { "$_" }
            if ($line -match 'Resume handle \(keep private\):\s*([\w-]+)\.([\w-]+)') {
                $capturedRunId = $Matches[1]
                $capturedRunKey = $Matches[2]
            }
            Write-Host $line
            Append-Utf8Line -Path $RawLogPath -Line (Redact-Secrets $line)
        }
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
        if ($null -eq $prevDebugLog) { Remove-Item Env:LEDGER_DEBUG_LOG -ErrorAction SilentlyContinue }
        else { $env:LEDGER_DEBUG_LOG = $prevDebugLog }
        if ($tempSiteProc -and -not $tempSiteProc.HasExited) {
            Stop-Process -Id $tempSiteProc.Id -Force -ErrorAction SilentlyContinue
        }
    }

    if ($Mode -in @("practice", "final") -and $capturedRunId -and $capturedRunKey) {
        $serviceBase = if ($BenchmarkUrl) { $BenchmarkUrl.TrimEnd("/") } else { "https://bench.hack.produck.dev" }
        try {
            $headers = @{ Authorization = "Bearer $capturedRunKey" }
            $runData = Invoke-RestMethod -Uri "$serviceBase/v1/runs/$capturedRunId" -Headers $headers -Method GET -TimeoutSec 30
            $shortId = if ($capturedRunId.Length -ge 8) { $capturedRunId.Substring(0, 8) } else { $capturedRunId }
            $outPrefix = Join-Path $LogDir "bench-$RunStamp-$Mode-$shortId"
            Write-BenchmarkReport -RunData $runData -OutPrefix $outPrefix -ServiceBase $serviceBase -RawLog $RawLogPath -TraceLog $TraceLogPath -HistPath $HistoryPath
        } catch {
            $warnMsg = "Could not fetch detailed grading report for run $capturedRunId : $($_.Exception.Message)"
            Write-Warning $warnMsg
            Append-Utf8Line -Path $RawLogPath -Line "WARN: $warnMsg"
        }
    } elseif ($Mode -eq "check") {
        $histEntry = [ordered]@{
            loggedAt   = (Get-Date).ToString("o")
            mode       = "check"
            seed       = $Seed
            status     = if ($exitCode -eq 0) { "passed" } else { "failed" }
            passed     = $checkerPassed.Count
            failed     = $checkerFailed.Count
            failedList = $checkerFailed
            summary    = $checkerSummary
            smokeExit  = $exitCode
            rawLog     = $RawLogPath
            traceLog   = $TraceLogPath
        }
        Append-Utf8Line -Path $HistoryPath -Line ($histEntry | ConvertTo-Json -Compress -Depth 4)
        Write-Host "Saved check log  : $RawLogPath" -ForegroundColor Cyan
        Write-Host "Saved trace log  : $TraceLogPath" -ForegroundColor Cyan
        Write-Host "Appended history : $HistoryPath" -ForegroundColor Cyan
    }

    if ($exitCode -ne 0) {
        Write-Host "Benchmark exited with code $exitCode" -ForegroundColor Red
        exit $exitCode
    }
    Write-Host "All benchmarks completed successfully." -ForegroundColor Green
} finally {
    Pop-Location
}
