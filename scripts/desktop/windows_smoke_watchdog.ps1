# SPDX-License-Identifier: Apache-2.0
# Backstop for the Windows smoke step: a separate process that ends the step when
# the step itself has stopped moving. Started by Start-SmokeWatchdog in
# windows_smoke_evidence.ps1; it is not the main mechanism (every call that can
# block already runs in a child with its own limit).
#
# It does nothing while the step is inside its limits, and exits when the step's
# process is gone. It fires when the step runs past StepDeadlineUtc or
# JobDeadlineUtc, or when a wait named with Set-SmokePhase runs past its limit.
# Then, in this order:
#   1. it creates FiredFile, so the step can tell that its watchdog fired;
#   2. it writes watchdog-<time>.txt in the evidence folder, section by section:
#      the app's logs, the process tree, the foreground window and hung-window
#      flags, a screenshot (a PNG in the screenshot folder);
#   3. it ends every process below the step's process, deepest first, and never
#      itself, and records each result;
#   4. it ends the step's own process last, after the file is complete, so the
#      step returns non-zero and the upload steps (if: always()) run.
# Steps 3 and 4 do not depend on step 2: a failure while writing evidence is
# noted where possible and the step is ended all the same.
#
# Exit codes: 0 the step ended by itself; 10 fired and the step's process ended;
# 11 fired and the step's process is still alive.

param(
    [Parameter(Mandatory = $true)][int]$TargetPid,
    [Parameter(Mandatory = $true)][string]$StepDeadlineUtc,
    [string]$JobDeadlineUtc = "",
    [string]$PhaseFile = "",
    [string]$FiredFile = "",
    [string]$EvidenceDir = "",
    [string]$ScreenshotDir = "",
    [double]$DumpSeconds = 60,
    [double]$KillSeconds = 15,
    [string]$Label = "Windows smoke step"
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows_smoke_evidence.ps1")

function ConvertTo-WatchdogTime {
    param([string]$Text)
    return [DateTime]::Parse($Text, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind).ToUniversalTime()
}

function Test-WatchdogTargetAlive {
    # The process this watchdog was started for, not merely its pid: the handle
    # taken at the start stays bound to that process.
    try {
        return (-not $target.HasExited)
    } catch {
        return $true
    }
}

function Get-WatchdogPhase {
    # Read with full sharing, so the step can rewrite the file at any moment.
    if (-not $PhaseFile) { return $null }
    try {
        $stream = [IO.File]::Open($PhaseFile, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
        try {
            $reader = New-Object System.IO.StreamReader($stream)
            $text = $reader.ReadToEnd()
        } finally {
            $stream.Dispose()
        }
        if (-not $text.Trim()) { return $null }
        $parts = @($text -split '\|', 3)
        if ($parts.Count -lt 3) { return $null }
        return [pscustomobject]@{ Deadline = (ConvertTo-WatchdogTime $parts[0]); Seconds = $parts[1]; Name = $parts[2].Trim() }
    } catch {
        return $null
    }
}

function Add-WatchdogText {
    # Appends and closes. A failed write must never stop the watchdog.
    param([string]$Text)
    try {
        [IO.File]::AppendAllText($evidenceFile, $Text + [Environment]::NewLine)
    } catch { }
}

function Get-WatchdogProcessRows {
    # Every process with its parent and start time, as PowerShell reports them: no
    # WMI. A process whose start time cannot be read is left out.
    $rows = New-Object System.Collections.Generic.List[object]
    foreach ($process in @(Get-Process -ErrorAction SilentlyContinue)) {
        $startTime = $null
        try { $startTime = $process.StartTime } catch { continue }
        if ($null -eq $startTime) { continue }
        $parentId = 0
        try {
            $parent = $process.Parent
            if ($null -ne $parent) { $parentId = [int]$parent.Id }
        } catch { }
        $rows.Add([pscustomobject]@{ ProcessId = [int]$process.Id; ParentProcessId = $parentId; Name = $process.ProcessName; Started = $startTime; Created = [long]$startTime.ToUniversalTime().Ticks })
    }
    return $rows.ToArray()
}

function Get-WatchdogVictims {
    # Every process below the step's process, deepest first, without this process,
    # without the step's own process and without console hosts (ending a console
    # host ends everything on that console, this process included). Parent links
    # come from Rows; SnapshotRows (WMI) only fill gaps. A child must have started
    # no earlier than its parent, so a reused pid joins nothing.
    param(
        [object[]]$Rows = @(),
        [object[]]$SnapshotRows = @()
    )
    $started = @{}
    $parentOf = @{}
    $nameOf = @{}
    foreach ($row in $Rows) {
        $id = [int]$row.ProcessId
        $started[$id] = $row.Started
        $nameOf[$id] = [string]$row.Name
        if ([int]$row.ParentProcessId -gt 0) { $parentOf[$id] = [int]$row.ParentProcessId }
    }
    foreach ($row in $SnapshotRows) {
        $id = [int]$row.ProcessId
        if (-not $parentOf.ContainsKey($id)) { $parentOf[$id] = [int]$row.ParentProcessId }
    }
    $order = New-Object System.Collections.Generic.List[object]
    $inTree = New-Object System.Collections.Generic.HashSet[int]
    [void]$inTree.Add($TargetPid)
    $frontier = @($TargetPid)
    while ($frontier.Count -gt 0) {
        $next = New-Object System.Collections.Generic.List[int]
        foreach ($key in @($parentOf.Keys)) {
            $childId = [int]$key
            if ($childId -eq $PID -or $inTree.Contains($childId)) { continue }
            $parentId = [int]$parentOf[$key]
            if ($frontier -notcontains $parentId) { continue }
            if (-not $started.ContainsKey($childId) -or -not $started.ContainsKey($parentId)) { continue }
            if ($started[$childId] -lt $started[$parentId]) { continue }
            [void]$inTree.Add($childId)
            $next.Add($childId)
            if ($nameOf[$childId] -ne "conhost") {
                $order.Add([pscustomobject]@{ ProcessId = $childId; Name = $nameOf[$childId]; Started = $started[$childId] })
            }
        }
        $frontier = @($next)
    }
    $order.Reverse()
    return $order.ToArray()
}

$target = $null
try {
    $target = Get-Process -Id $TargetPid -ErrorAction Stop
    $null = $target.Handle
    $targetStart = $target.StartTime
} catch {
    # The step is already gone, or cannot be watched; say why and leave.
    Write-Host "watchdog: cannot watch pid ${TargetPid}: $($_.Exception.Message)"
    if ($null -eq $target) { exit 0 }
    exit 12
}

# Precompile [SmokeWindows] before waiting so firing never spends its 15 s
# foreground-window collector budget inside the C# compiler.
$windowsHelperAssembly = Initialize-SmokeWindowsHelper

# The step limit is counted on a stopwatch from here, not read off the wall clock.
$stepSeconds = ((ConvertTo-WatchdogTime $StepDeadlineUtc) - [DateTime]::UtcNow).TotalSeconds
$stepWatch = [System.Diagnostics.Stopwatch]::StartNew()
$jobDeadline = [DateTime]::MaxValue
if ($JobDeadlineUtc) { $jobDeadline = ConvertTo-WatchdogTime $JobDeadlineUtc }

$reason = ""
while (-not $reason) {
    if (-not (Test-WatchdogTargetAlive)) { exit 0 }
    $now = [DateTime]::UtcNow
    $phase = Get-WatchdogPhase
    if ($stepWatch.Elapsed.TotalSeconds -ge $stepSeconds) {
        $reason = "the step ran past its limit (step deadline $StepDeadlineUtc)"
    } elseif ($now -ge $jobDeadline) {
        $reason = "the job is close to its time limit (job deadline $JobDeadlineUtc)"
    } elseif ($null -ne $phase -and $now -ge $phase.Deadline) {
        $reason = "the wait '$($phase.Name)' ran past its limit of $($phase.Seconds) s"
    } else {
        Start-Sleep -Milliseconds 500
    }
}

# Fired. Say so first, then write evidence; every line is appended and the file
# closed again at once.
if ($FiredFile) {
    try { [IO.File]::WriteAllText($FiredFile, $reason) } catch { }
}
$stamp = Get-Date -Format "yyyyMMdd-HHmmss-fff"
$evidenceFile = ""
$snapshotRows = @()
$processRows = @()
try {
    $outDir = Get-SmokeEvidenceDir -OutDir $EvidenceDir
    $evidenceFile = Join-Path $outDir ("watchdog-" + $stamp + ".txt")
    $lastPhase = Get-WatchdogPhase
    $lastWait = "none"
    if ($null -ne $lastPhase) { $lastWait = "$($lastPhase.Name) (limit $($lastPhase.Seconds) s)" }
    $header = @(
        "Windows smoke watchdog"
        "label: $Label"
        "time: $([DateTime]::UtcNow.ToString("o"))"
        "fired because: $reason"
        "last named wait: $lastWait"
        "step process: pid $TargetPid, started $($targetStart.ToUniversalTime().ToString("o"))"
        "watchdog process: pid $PID"
        ""
    ) -join [Environment]::NewLine
    Add-WatchdogText $header

    $dumpDeadline = [DateTime]::UtcNow.AddSeconds($DumpSeconds)

    $logScript = Get-SmokeCollectorScript -Kind "LogFiles"
    Add-SmokeEvidenceSection -Target $evidenceFile -Title "APP LOGS AND SMOKE FILES" -ScriptText $logScript -Deadline $dumpDeadline -CollectorSeconds 10

    # The process tree: from WMI when it answers, otherwise from the process list.
    try { $processRows = @(Get-WatchdogProcessRows) } catch { $processRows = @() }
    $treeRows = $processRows
    $treeSource = "from the process list, because WMI was not asked: the time allowed for evidence was used up"
    $snapshotLimit = [math]::Floor([math]::Min(10, ($dumpDeadline - [DateTime]::UtcNow).TotalSeconds))
    if ($snapshotLimit -ge 1) {
        $snapshot = Get-SmokeProcessSnapshot -TimeoutSeconds $snapshotLimit
        if ($snapshot.Ok) {
            $snapshotRows = @($snapshot.Rows)
            $treeRows = $snapshotRows
            $treeSource = "from WMI"
        } else {
            $treeSource = "from the process list, because $($snapshot.Reason)"
        }
    }
    $treeText = "<not collected: no process could be listed>"
    if ($treeRows.Count -gt 0) {
        $stepTree = Get-SmokeTreePids -Processes $treeRows -RootPid $TargetPid
        $treeText = Format-SmokeProcessTree -Processes $treeRows -Marked @($stepTree)
    }
    Add-WatchdogText ("===== PROCESS TREE (pid, name; $treeSource) =====" + [Environment]::NewLine + (Redact-SmokeText $treeText))

    $windowScript = Get-SmokeCollectorScript -Kind "Windows" -HelperAssemblyPath $windowsHelperAssembly
    Add-SmokeEvidenceSection -Target $evidenceFile -Title "FOREGROUND WINDOW AND HUNG-WINDOW FLAGS" -ScriptText $windowScript -Deadline $dumpDeadline -CollectorSeconds 15

    $shotText = "<not collected: the time allowed for evidence was used up>"
    $shotLimit = [math]::Floor([math]::Min(10, ($dumpDeadline - [DateTime]::UtcNow).TotalSeconds))
    if ($shotLimit -ge 1) {
        try {
            if (-not $ScreenshotDir) {
                $ScreenshotDir = if ($env:RUNNER_TEMP) { Join-Path $env:RUNNER_TEMP "e2e-shots" } else { Join-Path ([IO.Path]::GetTempPath()) "e2e-shots" }
            }
            New-Item -ItemType Directory -Path $ScreenshotDir -Force | Out-Null
            $shotPath = Join-Path $ScreenshotDir ("watchdog-" + $stamp + ".png")
            $shot = Save-SmokeScreenshot -Path $shotPath -TimeoutSeconds $shotLimit
            if ($shot.Problem) { $shotText = "<not collected: $($shot.Problem)>" } else { $shotText = "saved as $shotPath" }
        } catch {
            $shotText = "<not collected: $($_.Exception.Message)>"
        }
    }
    Add-WatchdogText ("===== SCREENSHOT =====" + [Environment]::NewLine + (Redact-SmokeText $shotText))

    $sidecarScript = Get-SmokeCollectorScript -Kind "SidecarLogs"
    Add-SmokeEvidenceSection -Target $evidenceFile -Title "SIDECAR LOGS UNDER THE TEMP FOLDER" -ScriptText $sidecarScript -Deadline $dumpDeadline -CollectorSeconds 10
} catch {
    Add-WatchdogText "<the evidence could not be completed: $(Redact-SmokeText $_.Exception.Message)>"
}

# Stop the step, whatever happened above. Processes below it go first; its own
# process goes last.
$killDeadline = [DateTime]::UtcNow.AddSeconds($KillSeconds)
Add-WatchdogText "===== STOPPING THE STEP ====="
$victims = @()
try {
    # A fresh list: the one used for the tree above may be a minute old.
    try { $processRows = @(Get-WatchdogProcessRows) } catch { }
    $victims = @(Get-WatchdogVictims -Rows $processRows -SnapshotRows $snapshotRows)
} catch {
    Add-WatchdogText "could not list the processes below the step: $($_.Exception.Message)"
}
foreach ($victim in $victims) {
    $outcome = "ended"
    try {
        $process = Get-Process -Id $victim.ProcessId -ErrorAction SilentlyContinue
        if ($null -eq $process) {
            $outcome = "already gone"
        } elseif ($process.StartTime -ne $victim.Started) {
            $outcome = "left alone: the pid now belongs to another process"
        } else {
            $process.Kill()
            $waitMs = [int][math]::Max(0, [math]::Min(2000, ($killDeadline - [DateTime]::UtcNow).TotalMilliseconds))
            if (-not $process.WaitForExit($waitMs)) { $outcome = "still alive $waitMs ms after the kill" }
        }
    } catch {
        $outcome = "not ended: $($_.Exception.Message)"
    }
    Add-WatchdogText "pid $($victim.ProcessId) ($($victim.Name)): $outcome"
}
Add-WatchdogText "ending the step's own process (pid $TargetPid) now. This file is complete before that, so nothing is lost when the step returns."
$rootProblem = ""
try {
    $target.Kill()
} catch {
    $rootProblem = $_.Exception.Message
}
while ([DateTime]::UtcNow -lt $killDeadline) {
    if (-not (Test-WatchdogTargetAlive)) { exit 10 }
    Start-Sleep -Milliseconds 200
}
if (-not (Test-WatchdogTargetAlive)) { exit 10 }
Add-WatchdogText "the step's own process (pid $TargetPid) is still alive $KillSeconds s after the kill. $rootProblem"
exit 11
