# SPDX-License-Identifier: Apache-2.0
# Self-test for the Windows smoke fail-fast helpers: redaction, bounded calls,
# the checked process-tree stop, the listener check, evidence creation and the watchdog.
# Run before the real smoke test, inside a 2-minute step.

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows_smoke_evidence.ps1")

$secret = "viewer-secret-6f4c2a1e"
$jsonSample = '{"token": "' + $secret + '"}'
$samples = @(
    "token=$secret",
    "Authorization: Bearer $secret",
    $jsonSample,
    "viewer_token=$secret",
    "--token $secret",
    "GET /viewer?token=$secret&frame=1"
)
foreach ($sample in $samples) {
    $redacted = Redact-SmokeText $sample
    if ($redacted -match [regex]::Escape($secret)) { throw "redactor leaked a token: $sample" }
    if ($redacted -notmatch '<redacted>') { throw "redactor did not mark a token: $sample" }
}

$marker = (@("http://127.0.0.1:9", $secret, "serve.log", "1234", "ctrl-$secret") -join [Environment]::NewLine)
$markerRedacted = Redact-MarkerText $marker
if ($markerRedacted -match [regex]::Escape($secret)) { throw "marker redactor leaked a token" }
if ($markerRedacted -notmatch '<redacted>') { throw "marker redactor did not mark a token" }

# The smoke test relies on this parameter to end a request whose body stalls.
if (-not (Get-Command Invoke-RestMethod).Parameters.ContainsKey("OperationTimeoutSeconds")) {
    throw "Invoke-RestMethod has no -OperationTimeoutSeconds on this PowerShell ($($PSVersionTable.PSVersion))"
}

# Measure cold Add-Type C# compilation vs loading the precompiled [SmokeWindows] assembly
# in a child process (W1), and warm the shared helper before launching stand-ins.
$timingDir = Join-Path ([IO.Path]::GetTempPath()) ("coperceive-helper-timing-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $timingDir -Force | Out-Null
try {
    $compileWatch = [System.Diagnostics.Stopwatch]::StartNew()
    $coldDll = Initialize-SmokeWindowsHelper -CacheDir $timingDir
    $compileWatch.Stop()
    if (-not $coldDll -or -not (Test-Path -LiteralPath $coldDll -PathType Leaf)) {
        throw "Initialize-SmokeWindowsHelper failed to produce a precompiled DLL"
    }
    $timedScript = Get-SmokeCollectorScript -Kind "Windows" -HelperAssemblyPath $coldDll
    if ($timedScript -notmatch 'Add-Type -Path ') {
        throw "Get-SmokeCollectorScript -Kind Windows did not load the precompiled DLL via Add-Type -Path"
    }
    if ($timedScript -match 'Add-Type -TypeDefinition ') {
        throw "Get-SmokeCollectorScript -Kind Windows unexpectedly fell back to Add-Type -TypeDefinition"
    }
    $loadWatch = [System.Diagnostics.Stopwatch]::StartNew()
    $loadRun = Invoke-SmokeBounded -Name "precompiled SmokeWindows check" -ScriptText $timedScript -TimeoutSeconds 15
    $loadWatch.Stop()
    if ($loadRun.Problem -or -not $loadRun.Output.Contains("foreground window: hwnd=")) {
        throw "precompiled SmokeWindows collector failed: problem=$($loadRun.Problem) output=$($loadRun.Output)"
    }
    Write-Host "SMOKE_WINDOWS_HELPER_TIMING: compile_ms=$([math]::Round($compileWatch.Elapsed.TotalMilliseconds, 1)) load_and_collect_ms=$([math]::Round($loadWatch.Elapsed.TotalMilliseconds, 1))"
} finally {
    Remove-Item -LiteralPath $timingDir -Recurse -Force -ErrorAction SilentlyContinue
}
$null = Initialize-SmokeWindowsHelper

$outDir = if ($env:RUNNER_TEMP) { Join-Path $env:RUNNER_TEMP "windows-smoke-evidence" } else { Join-Path ([IO.Path]::GetTempPath()) "windows-smoke-evidence" }
$testTemp = Join-Path ([IO.Path]::GetTempPath()) ("coperceive-failfast-selftest-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $testTemp -Force | Out-Null
Set-Content -LiteralPath (Join-Path $testTemp "viewer.log") -Value (@("GET /?token=$secret", "Authorization: Bearer $secret") -join [Environment]::NewLine)
Set-Content -LiteralPath (Join-Path $testTemp "token-12345.txt") -Value $secret

# Stand-ins for the smoke step, each with the real watchdog on itself. They run
# while the other checks do, and are checked at the end. Their folders are not
# under a coperceive-* name, so no evidence collector reads them.
$standInRoot = Join-Path ([IO.Path]::GetTempPath()) ("smoke-selftest-" + [guid]::NewGuid().ToString("N"))
$smokeScript = Join-Path $PSScriptRoot "smoke_test_windows.ps1"
$standIns = @{}

function Start-StandInStep {
    # Body runs after the helpers are loaded. {WATCHDOG} in it becomes the options
    # that send this stand-in's watchdog evidence to its own folders.
    param(
        [string]$Name,
        [string]$Body
    )
    $dir = Join-Path $standInRoot $Name
    $evidence = Join-Path $dir "evidence"
    $shots = Join-Path $dir "shots"
    New-Item -ItemType Directory -Path $evidence -Force | Out-Null
    New-Item -ItemType Directory -Path $shots -Force | Out-Null
    $options = "-DumpSeconds 45 -KillSeconds 10 -EvidenceDir " + (ConvertTo-SmokeLiteral $evidence) + " -ScreenshotDir " + (ConvertTo-SmokeLiteral $shots) + " -Label " + (ConvertTo-SmokeLiteral "self-test: $Name")
    $source = @(
        '$ErrorActionPreference = "Stop"'
        (". " + (ConvertTo-SmokeLiteral (Get-SmokeHelperPath)))
        $Body.Replace("{WATCHDOG}", $options)
    ) -join [Environment]::NewLine
    $startArgs = @{
        FilePath               = (Get-SmokePwsh)
        ArgumentList           = @("-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", (ConvertTo-SmokeEncodedCommand $source))
        RedirectStandardOutput = (Join-Path $dir "stdout.txt")
        RedirectStandardError  = (Join-Path $dir "stderr.txt")
        NoNewWindow            = $true
        PassThru               = $true
    }
    $process = Start-Process @startArgs
    # Hold the process handle, so the exit code and exit time can be read later.
    try { $null = $process.Handle } catch { }
    $standIns[$Name] = [pscustomobject]@{
        Name     = $Name
        Process  = $process
        Dir      = $dir
        Evidence = $evidence
        Shots    = $shots
    }
}

function Test-ProcessOutlived {
    # Whether the process that had this pid before the given moment is still there.
    # A pid that was handed to a newer process does not count.
    param(
        [int]$ProcessId,
        [DateTime]$Before
    )
    $process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($null -eq $process) { return $false }
    try { return ($process.StartTime -le $Before) } catch { return $true }
}

function Get-TreeText {
    # The pids of a tree (Get-SmokeTreePids) in ascending order, as "1,2,3".
    param($Tree)
    $ids = New-Object System.Collections.Generic.List[int]
    foreach ($id in $Tree) { $ids.Add([int]$id) }
    $ids.Sort()
    return ($ids.ToArray() -join ",")
}

function Get-ParentChainText {
    # For each pid, its row and the rows of its parents up to RootPid, as one line
    # of text: how that pid came to be counted in the tree. Only used to explain a
    # failed listener check of this self-test.
    param(
        [object[]]$Processes,
        [int[]]$Pids = @(),
        [int]$RootPid
    )
    $rowOf = @{}
    foreach ($row in $Processes) { $rowOf[[int]$row.ProcessId] = $row }
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($start in $Pids) {
        $parts = New-Object System.Collections.Generic.List[string]
        $id = [int]$start
        for ($hop = 0; $hop -lt 16; $hop++) {
            if (-not $rowOf.ContainsKey($id)) {
                $parts.Add("pid $id (not in the process list)")
                break
            }
            $row = $rowOf[$id]
            $parts.Add("pid $id ($($row.Name), created $(Format-SmokeTicks (Get-SmokeRowCreated $row)))")
            if ($id -eq $RootPid) { break }
            $next = [int]$row.ParentProcessId
            if ($next -eq $id) { break }
            $id = $next
        }
        $lines.Add(($parts.ToArray() -join ", child of "))
    }
    return ($lines.ToArray() -join [Environment]::NewLine)
}

function Get-StandInText {
    param($StandIn)
    return (Read-SmokeTextFile (Join-Path $StandIn.Dir "stdout.txt")) + (Read-SmokeTextFile (Join-Path $StandIn.Dir "stderr.txt"))
}

function Get-StandInArmedTime {
    param($StandIn)
    $text = Get-StandInText $StandIn
    if ($text -notmatch 'WATCHDOG_ARMED_UTC=(\S+)') { throw "stand-in '$($StandIn.Name)' did not start its watchdog. Output: $text" }
    return [DateTime]::Parse($Matches[1], [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind).ToUniversalTime()
}

$armedLine = 'Write-Host ("WATCHDOG_ARMED_UTC=" + [DateTime]::UtcNow.ToString("o") + " WATCHDOG_PID=" + $watchdog.Process.Id)'
$standInsStarted = [System.Diagnostics.Stopwatch]::StartNew()
try {
    # A never-ending step, planted in the smoke script's test mode: the step limit (4 s) fires.
    Start-StandInStep -Name "planted-hang" -Body (@(
            '$watchdog = Start-SmokeWatchdog -StepSeconds 4 {WATCHDOG}'
            $armedLine
            ("& " + (ConvertTo-SmokeLiteral $smokeScript) + " -PlantedHang")
        ) -join [Environment]::NewLine)
    # A named wait that runs past its own limit (3 s) long before the step limit.
    Start-StandInStep -Name "planted-wait" -Body (@(
            '$watchdog = Start-SmokeWatchdog -StepSeconds 90 {WATCHDOG}'
            $armedLine
            'Set-SmokePhase "planted wait" 3'
            'Start-Sleep -Seconds 600'
        ) -join [Environment]::NewLine)
    # A step that finishes in time and stops its watchdog, as the real step does.
    Start-StandInStep -Name "in-time" -Body (@(
            '$watchdog = Start-SmokeWatchdog -StepSeconds 90 {WATCHDOG}'
            $armedLine
            'Set-SmokePhase "short wait" 60'
            'Start-Sleep -Seconds 3'
            '$state = Stop-SmokeWatchdog $watchdog'
            'if (-not $state.WasRunning) { exit 7 }'
            'exit 0'
        ) -join [Environment]::NewLine)
    # A step that ends without stopping its watchdog: the watchdog must leave by itself.
    Start-StandInStep -Name "left-alone" -Body (@(
            '$watchdog = Start-SmokeWatchdog -StepSeconds 90 {WATCHDOG}'
            $armedLine
            'Start-Sleep -Seconds 2'
            'exit 0'
        ) -join [Environment]::NewLine)

    # Bounded calls: a value comes back; a failure is reported; a never-ending call
    # is ended at its limit and its process is gone.
    $value = Invoke-SmokeBounded -Name "self-test value" -ScriptText '"bounded-ok-" + (1 + 1)' -TimeoutSeconds 30
    if ($value.Problem -or $value.Output.Trim() -ne "bounded-ok-2") { throw "a bounded call did not return its value: '$($value.Output)' $($value.Problem)" }
    $failing = Invoke-SmokeBounded -Name "self-test failure" -ScriptText 'throw "planted failure"' -TimeoutSeconds 30
    if ($failing.TimedOut -or $failing.Problem -notmatch "planted failure") { throw "a failing bounded call was not reported: '$($failing.Problem)'" }
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $never = Invoke-SmokeBounded -Name "self-test never-ending call" -ScriptText 'Start-Sleep -Seconds 600' -TimeoutSeconds 2
    $watch.Stop()
    $afterNever = [DateTime]::Now
    if (-not $never.TimedOut -or $never.Problem -notmatch "timed out") { throw "a never-ending bounded call was not ended at its limit: '$($never.Problem)'" }
    if ($watch.Elapsed.TotalSeconds -gt 10) { throw "ending a never-ending bounded call took too long: $($watch.Elapsed.TotalSeconds)s" }
    if ($never.ChildPid -le 0 -or (Test-ProcessOutlived -ProcessId $never.ChildPid -Before $afterNever)) { throw "the never-ending bounded call's process survived (pid $($never.ChildPid))" }

    # A real parent with a real child of its own: the stop list holds both, both are
    # ended one by one, and both are recorded.
    $pwshExe = Get-SmokePwsh
    New-Item -ItemType Directory -Path $standInRoot -Force | Out-Null
    $grandFile = Join-Path $standInRoot "grandchild-pid.txt"
    $parentScript = '$g = Start-Process -FilePath ' + (ConvertTo-SmokeLiteral $pwshExe) + ' -ArgumentList @("-NoProfile", "-Command", "Start-Sleep -Seconds 600") -PassThru; [IO.File]::WriteAllText(' + (ConvertTo-SmokeLiteral $grandFile) + ', [string]$g.Id); Start-Sleep -Seconds 600'
    $child = Start-Process -FilePath $pwshExe -ArgumentList @("-NoProfile", "-EncodedCommand", (ConvertTo-SmokeEncodedCommand $parentScript)) -PassThru
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $finished = Wait-SmokeChild -Process $child -TimeoutSeconds 2
    $watch.Stop()
    if ($finished) { throw "the fake hung child exited before the bound" }
    if ($watch.Elapsed.TotalSeconds -gt 8) { throw "the bounded wait took too long: $($watch.Elapsed.TotalSeconds)s" }
    $grandDeadline = [DateTime]::UtcNow.AddSeconds(20)
    while (-not (Read-SmokeTextFile $grandFile).Trim() -and [DateTime]::UtcNow -lt $grandDeadline) { Start-Sleep -Milliseconds 200 }
    $grandPid = 0
    if (-not [int]::TryParse((Read-SmokeTextFile $grandFile).Trim(), [ref]$grandPid) -or $grandPid -le 0) { throw "the fake hung child did not start a child of its own within 20 s" }
    $beforeKill = [DateTime]::Now
    $stopProblems = New-Object System.Collections.Generic.List[string]
    Stop-SmokeProcessTree -RootPid $child.Id -Problems $stopProblems
    if ($stopProblems.Count -gt 0) { throw "stopping a real parent and child reported: $($stopProblems.ToArray() -join '; ')" }
    if (Test-ProcessOutlived -ProcessId $child.Id -Before $beforeKill) { throw "the fake hung child survived the stop" }
    if (Test-ProcessOutlived -ProcessId $grandPid -Before $beforeKill) { throw "the child of the fake hung child (pid $grandPid) survived the stop" }
    $stopNotes = Read-SmokeTextFile (Join-Path (Get-SmokeEvidenceDir) "stops.txt")
    foreach ($stopped in @($child.Id, $grandPid)) {
        if ($stopNotes -notmatch "tree of pid $($child.Id): pid $stopped \([^)]*\): ended") { throw "stopping pid $stopped was not recorded as ended in stops.txt: $stopNotes" }
    }

    # The production-launch listener check, on real queries and on planted ones.
    $snapshot = Get-SmokeProcessSnapshot -TimeoutSeconds 30
    if (-not $snapshot.Ok) { throw "the process query does not work here: $($snapshot.Reason)" }
    $sockets = Get-SmokeListeners -TimeoutSeconds 30
    if (-not $sockets.Ok) { throw "the listening-socket query does not work here: $($sockets.Reason)" }
    $quiet = Resolve-SmokeListenerCheck -Snapshot $snapshot -Listeners $sockets -RootPid $PID
    foreach ($line in @($quiet.Refused)) { Write-Host "SMOKE_TREE_REFUSED: $line" }
    if (-not $quiet.Passed) {
        $ownerPids = @($quiet.Owned | ForEach-Object { [int]$_.OwningProcess } | Select-Object -Unique -First 6)
        throw ("a process tree without listeners did not pass the check: $($quiet.Reason)" + [Environment]::NewLine + "How each listening process was counted in the tree:" + [Environment]::NewLine + (Get-ParentChainText -Processes $snapshot.Rows -Pids $ownerPids -RootPid $PID))
    }
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    try {
        $socketsNow = Get-SmokeListeners -TimeoutSeconds 30
        $caught = Resolve-SmokeListenerCheck -Snapshot $snapshot -Listeners $socketsNow -RootPid $PID
        if ($caught.Passed -or @($caught.Owned).Count -lt 1 -or $caught.Reason -notmatch "listening TCP socket") { throw "a listening socket in the tree passed the check: $($caught.Reason)" }
    } finally {
        $listener.Stop()
    }
    $failedQuery = Get-SmokeProcessSnapshot -TimeoutSeconds 30 -QueryScript 'throw "planted query failure"'
    $afterFailure = Resolve-SmokeListenerCheck -Snapshot $failedQuery -Listeners $sockets -RootPid $PID
    if ($afterFailure.Passed -or $afterFailure.Reason -notmatch "planted query failure") { throw "a failed process query passed the listener check: $($afterFailure.Reason)" }
    $hungQuery = Get-SmokeListeners -TimeoutSeconds 2 -QueryScript 'Start-Sleep -Seconds 600'
    $afterTimeout = Resolve-SmokeListenerCheck -Snapshot $snapshot -Listeners $hungQuery -RootPid $PID
    if ($afterTimeout.Passed -or $afterTimeout.Reason -notmatch "timed out") { throw "a timed-out socket query passed the listener check: $($afterTimeout.Reason)" }
    $emptyQuery = Get-SmokeListeners -TimeoutSeconds 30 -QueryScript '"[]"'
    $afterEmpty = Resolve-SmokeListenerCheck -Snapshot $snapshot -Listeners $emptyQuery -RootPid $PID
    if ($afterEmpty.Passed -or $afterEmpty.Reason -notmatch "no rows") { throw "an empty socket query passed the listener check: $($afterEmpty.Reason)" }
    $rowsWithoutApp = @($snapshot.Rows | Where-Object { [int]$_.ProcessId -ne $PID })
    $snapshotWithoutApp = [pscustomobject]@{ Ok = $true; Reason = ""; Rows = $rowsWithoutApp; Seconds = 0.0 }
    $withoutApp = Resolve-SmokeListenerCheck -Snapshot $snapshotWithoutApp -Listeners $sockets -RootPid $PID
    if ($withoutApp.Passed -or $withoutApp.Reason -notmatch "does not list the app") { throw "a process list without the app passed the listener check: $($withoutApp.Reason)" }

    # A reused pid joins nothing. Windows hands the pid of an ended process to a new
    # one, and a row keeps naming that pid as its parent. Made-up rows: pid 100 is
    # the app; 200 is its child; 300 and 400 are an older program whose parent had
    # pid 100 before the app did.
    $reuseRows = @(
        [pscustomobject]@{ ProcessId = 100; ParentProcessId = 1; Name = "app"; Created = 1000 }
        [pscustomobject]@{ ProcessId = 200; ParentProcessId = 100; Name = "real-child"; Created = 1100 }
        [pscustomobject]@{ ProcessId = 300; ParentProcessId = 100; Name = "older-program"; Created = 500 }
        [pscustomobject]@{ ProcessId = 400; ParentProcessId = 300; Name = "older-program-child"; Created = 600 }
    )
    $reuseSnapshot = [pscustomobject]@{ Ok = $true; Reason = ""; Rows = $reuseRows; Seconds = 0.0 }
    $reuseTree = Get-SmokeTreePids -Processes $reuseRows -RootPid 100
    $reuseList = Get-TreeText -Tree $reuseTree
    if ($reuseList -ne "100,200") { throw "the tree of the made-up app is '$reuseList', expected '100,200'" }
    $olderSockets = [pscustomobject]@{ Ok = $true; Reason = ""; Seconds = 0.0; Rows = @(
            [pscustomobject]@{ LocalAddress = "0.0.0.0"; LocalPort = 135; OwningProcess = 300 }
            [pscustomobject]@{ LocalAddress = "0.0.0.0"; LocalPort = 445; OwningProcess = 400 }
        ) }
    $olderCheck = Resolve-SmokeListenerCheck -Snapshot $reuseSnapshot -Listeners $olderSockets -RootPid 100
    if (-not $olderCheck.Passed) { throw "sockets of an older program that only shares a parent pid failed the listener check: $($olderCheck.Reason)" }
    $refusedText = @($olderCheck.Refused) -join [Environment]::NewLine
    if ($refusedText -notmatch "pid 300 ") { throw "the refused join was not reported: $refusedText" }
    # What a stop may end is that tree and nothing else: never the older program.
    $stopRefused = New-Object System.Collections.Generic.List[string]
    $stopList = (@(Get-SmokeStopList -Processes $reuseRows -RootPid 100 -Refused $stopRefused) | ForEach-Object { [int]$_.ProcessId }) -join ","
    if ($stopList -ne "100,200") { throw "the stop list of the made-up app is '$stopList', expected '100,200'" }
    if (($stopRefused.ToArray() -join " ") -notmatch "pid 300 ") { throw "the stop list did not report the join it refused: $($stopRefused.ToArray() -join ' ')" }
    foreach ($stopId in ($stopList -split ",")) {
        if (-not $reuseTree.Contains([int]$stopId)) { throw "the stop list holds pid $stopId, which is not in the checked tree '$reuseList'" }
    }
    # A row with no creation time that names a tree member as its parent: the check
    # cannot tell, so it fails and says so, even with no socket in sight; a stop
    # leaves that process alone and reports it.
    $unknownRows = @($reuseRows) + @([pscustomobject]@{ ProcessId = 500; ParentProcessId = 200; Name = "no-creation-time"; Created = 0 })
    $unknownSnapshot = [pscustomobject]@{ Ok = $true; Reason = ""; Rows = $unknownRows; Seconds = 0.0 }
    $unknownCheck = Resolve-SmokeListenerCheck -Snapshot $unknownSnapshot -Listeners $olderSockets -RootPid 100
    if ($unknownCheck.Passed -or $unknownCheck.Reason -notmatch "cannot tell" -or $unknownCheck.Reason -notmatch "pid 500 ") { throw "a row without a creation time passed the listener check: $($unknownCheck.Reason)" }
    if ((@($unknownCheck.Refused) -join " ") -notmatch "pid 500 ") { throw "the row without a creation time was not reported: $(@($unknownCheck.Refused) -join ' ')" }
    $unknownStops = New-Object System.Collections.Generic.List[string]
    $unknownList = (@(Get-SmokeStopList -Processes $unknownRows -RootPid 100 -Unknown $unknownStops) | ForEach-Object { [int]$_.ProcessId }) -join ","
    if ($unknownList -ne "100,200") { throw "the stop list with a row without a creation time is '$unknownList', expected '100,200'" }
    if (($unknownStops.ToArray() -join " ") -notmatch "pid 500 ") { throw "the stop list did not report the row without a creation time" }
    # A row without a creation time whose parent is not in the tree changes nothing.
    $farRows = @($reuseRows) + @([pscustomobject]@{ ProcessId = 600; ParentProcessId = 4; Name = "no-creation-time-elsewhere"; Created = 0 })
    $farCheck = Resolve-SmokeListenerCheck -Snapshot ([pscustomobject]@{ Ok = $true; Reason = ""; Rows = $farRows; Seconds = 0.0 }) -Listeners $olderSockets -RootPid 100
    if (-not $farCheck.Passed) { throw "a row without a creation time outside the tree failed the listener check: $($farCheck.Reason)" }
    $childSockets = [pscustomobject]@{ Ok = $true; Reason = ""; Seconds = 0.0; Rows = @(
            [pscustomobject]@{ LocalAddress = "127.0.0.1"; LocalPort = 8731; OwningProcess = 200 }
        ) }
    $childCheck = Resolve-SmokeListenerCheck -Snapshot $reuseSnapshot -Listeners $childSockets -RootPid 100
    if ($childCheck.Passed -or $childCheck.Reason -notmatch "127\.0\.0\.1:8731 \(pid 200\)") { throw "a listening socket of a real child passed the listener check: $($childCheck.Reason)" }
    $chainText = Get-ParentChainText -Processes $reuseRows -Pids @(200) -RootPid 100
    if ($chainText -notmatch "pid 200 \(real-child, created [^)]+\), child of pid 100 \(app, ") { throw "the parent chain of a counted process reads '$chainText'" }
    # The app has already ended and only its children are left: the time the run
    # started stands in for the app's creation time; without it nothing joins.
    $orphanRows = @($reuseRows | Where-Object { $_.ProcessId -ne 100 })
    $orphanTree = Get-SmokeTreePids -Processes $orphanRows -RootPid 100 -NotBeforeTicks 1000
    $orphanList = Get-TreeText -Tree $orphanTree
    if ($orphanList -ne "100,200") { throw "the tree of an ended app is '$orphanList', expected '100,200'" }
    $bareTree = Get-SmokeTreePids -Processes $orphanRows -RootPid 100
    $bareList = Get-TreeText -Tree $bareTree
    if ($bareList -ne "100") { throw "the tree of an ended app without a start time is '$bareList', expected '100'" }

    # A reused pid can close a loop of parent pids: here the oldest process names
    # the newest as its parent. The tree text must still show every process, with
    # the oldest as a root (CI run 48054473581: the step's tree was missing).
    $loopRows = @(
        [pscustomobject]@{ ProcessId = 10; ParentProcessId = 30; Name = "old-root"; Created = 100 }
        [pscustomobject]@{ ProcessId = 20; ParentProcessId = 10; Name = "step"; Created = 200 }
        [pscustomobject]@{ ProcessId = 30; ParentProcessId = 20; Name = "step-child"; Created = 300 }
    )
    $loopText = Format-SmokeProcessTree -Processes $loopRows -Marked @(20, 30)
    $loopExpected = @("10 old-root", "  20 step   <== in the step's tree", "    30 step-child   <== in the step's tree") -join [Environment]::NewLine
    if ($loopText -ne $loopExpected) { throw "the process tree of a loop of parent pids reads '$loopText'" }

    $noteDir = Join-Path $standInRoot "notes"
    Add-SmokeEvidenceNote -Text "self-test: $($afterTimeout.Reason)" -OutDir $noteDir
    if ((Read-SmokeTextFile (Join-Path $noteDir "deadlines.txt")) -notmatch "timed out") { throw "the reason of a failed check was not written to the evidence folder" }

    # Evidence: every section is there, nothing leaks, and a collector that never
    # ends costs only its own section.
    $evidence = Write-SmokeEvidence -Label "fail-fast self-test" -TempDir $testTemp -OutDir $outDir
    if (-not (Test-Path -LiteralPath $evidence -PathType Leaf)) { throw "evidence file was not written" }
    Add-SmokeEvidenceSection -Target $evidence -Title "PLANTED NEVER-ENDING COLLECTOR" -ScriptText 'Start-Sleep -Seconds 600' -Deadline ([DateTime]::UtcNow.AddSeconds(30)) -CollectorSeconds 2
    Add-SmokeEvidenceSection -Target $evidence -Title "SECTION AFTER THE PLANTED ONE" -ScriptText '"still collected"' -Deadline ([DateTime]::UtcNow.AddSeconds(30)) -CollectorSeconds 10
    $evidenceText = Get-Content -LiteralPath $evidence -Raw
    if ($evidenceText -match [regex]::Escape($secret)) { throw "evidence leaked a token" }
    if ($evidenceText -notmatch '<redacted>') { throw "evidence did not contain a redaction marker" }
    foreach ($title in @("PROCESS COMMAND LINES", "PROCESSES", "LISTENING SOCKETS", "APP LOGS AND SMOKE FILES", "SIDECAR LOGS UNDER THE TEMP FOLDER")) {
        if ($evidenceText -notmatch [regex]::Escape("===== $title =====")) { throw "evidence has no section '$title'" }
    }
    if ($evidenceText -notmatch '<not collected: timed out after 2 s>') { throw "a never-ending collector was not recorded as timed out" }
    if ($evidenceText -notmatch 'still collected') { throw "the section after a never-ending collector is missing" }

    # The stand-ins. All four end within the watchdog's own budget.
    $waitDeadline = [DateTime]::UtcNow.AddSeconds([math]::Max(5, 75 - $standInsStarted.Elapsed.TotalSeconds))
    foreach ($standIn in $standIns.Values) {
        $remaining = [int][math]::Max(1, ($waitDeadline - [DateTime]::UtcNow).TotalSeconds)
        if (-not (Wait-SmokeChild -Process $standIn.Process -TimeoutSeconds $remaining)) {
            throw "stand-in step '$($standIn.Name)' was still running 75 s after its start. Output: $(Get-StandInText $standIn)"
        }
    }

    foreach ($case in @(
            @{ Name = "planted-hang"; Limit = 4; Because = "the step ran past its limit" }
            @{ Name = "planted-wait"; Limit = 3; Because = "the wait 'planted wait' ran past its limit of 3 s" }
        )) {
        $standIn = $standIns[$case.Name]
        $output = Get-StandInText $standIn
        if ($standIn.Process.ExitCode -eq 0) { throw "stand-in step '$($case.Name)' returned 0 after its watchdog fired. Output: $output" }
        $armed = Get-StandInArmedTime $standIn
        $ended = ($standIn.Process.ExitTime.ToUniversalTime() - $armed).TotalSeconds
        if ($ended -lt ($case.Limit - 1)) { throw "stand-in step '$($case.Name)' ended after $ended s, before its limit of $($case.Limit) s. Output: $output" }
        if ($ended -gt ($case.Limit + 45 + 10)) { throw "stand-in step '$($case.Name)' ended after $ended s, outside the watchdog budget ($($case.Limit) + 45 + 10 s)" }
        $files = @(Get-ChildItem -LiteralPath $standIn.Evidence -Filter "watchdog-*.txt" -File)
        if ($files.Count -ne 1) { throw "stand-in step '$($case.Name)': expected one watchdog evidence file, found $($files.Count). Output: $output" }
        $text = Get-Content -LiteralPath $files[0].FullName -Raw
        if ($text -match [regex]::Escape($secret)) { throw "watchdog evidence leaked a token ($($case.Name))" }
        foreach ($needle in @(
                "fired because: $($case.Because)"
                "===== APP LOGS AND SMOKE FILES ====="
                "<redacted>"
                "===== PROCESS TREE (pid, name; "
                "<== in the step's tree"
                "===== FOREGROUND WINDOW AND HUNG-WINDOW FLAGS ====="
                "foreground window: hwnd="
                "===== SCREENSHOT ====="
                "saved as "
                "===== STOPPING THE STEP ====="
                "ending the step's own process (pid $($standIn.Process.Id)) now"
            )) {
            if (-not $text.Contains($needle)) { throw "watchdog evidence ($($case.Name)) lacks '$needle'. Evidence: $text" }
        }
        $shots = @(Get-ChildItem -LiteralPath $standIn.Shots -Filter "watchdog-*.png" -File)
        if ($shots.Count -ne 1 -or $shots[0].Length -lt 100) { throw "stand-in step '$($case.Name)': the watchdog screenshot is missing or empty" }
        $magic = [IO.File]::ReadAllBytes($shots[0].FullName)[0..3] -join ","
        if ($magic -ne "137,80,78,71") { throw "the watchdog screenshot is not a PNG ($magic)" }
        if ($case.Name -eq "planted-hang") {
            if ($output -notmatch 'SMOKE_PLANTED_HANG sleeper=(\d+)') { throw "the planted never-ending step did not start. Output: $output" }
            $sleeperPid = [int]$Matches[1]
            if (Test-ProcessOutlived -ProcessId $sleeperPid -Before $standIn.Process.ExitTime) { throw "the planted step's child (pid $sleeperPid) survived the watchdog" }
            if (-not $text.Contains("pid $sleeperPid (pwsh): ended")) { throw "the watchdog did not record ending the planted step's child (pid $sleeperPid). Evidence: $text" }
        }
    }

    foreach ($name in @("in-time", "left-alone")) {
        $standIn = $standIns[$name]
        $output = Get-StandInText $standIn
        if ($standIn.Process.ExitCode -ne 0) { throw "stand-in step '$name' returned $($standIn.Process.ExitCode). Output: $output" }
        if ($output -notmatch 'WATCHDOG_PID=(\d+)') { throw "stand-in step '$name' did not start its watchdog. Output: $output" }
        $watchdogPid = [int]$Matches[1]
        $goneBy = [DateTime]::UtcNow.AddSeconds(10)
        while ((Test-ProcessOutlived -ProcessId $watchdogPid -Before $standIn.Process.ExitTime) -and [DateTime]::UtcNow -lt $goneBy) { Start-Sleep -Milliseconds 200 }
        if (Test-ProcessOutlived -ProcessId $watchdogPid -Before $standIn.Process.ExitTime) { throw "the watchdog of stand-in step '$name' (pid $watchdogPid) did not leave" }
        $left = @(Get-ChildItem -LiteralPath $standIn.Evidence -File) + @(Get-ChildItem -LiteralPath $standIn.Shots -File)
        if ($left.Count -ne 0) { throw "the watchdog of stand-in step '$name' wrote evidence although the step ended in time: $($left.Name -join ', ')" }
    }
} finally {
    foreach ($standIn in $standIns.Values) {
        if ($standIn.Process -and -not $standIn.Process.HasExited) { Stop-SmokeProcessTree -RootPid $standIn.Process.Id }
    }
    Remove-Item -LiteralPath $standInRoot -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $testTemp -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host "WINDOWS_FAILFAST_SELFTEST_OK evidence=$evidence seconds=$([math]::Round($standInsStarted.Elapsed.TotalSeconds, 1))"
