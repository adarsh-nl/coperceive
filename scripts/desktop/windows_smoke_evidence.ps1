# SPDX-License-Identifier: Apache-2.0
# Evidence and bounded-wait helpers for the Windows desktop smoke test.
#
# The smoke step runs on a hosted Windows runner. Nothing in it may wait without
# a limit, and the step's own process must never be the one that is stuck:
#
# - A call that can block (a WMI or socket query, a recursive file
#   search, a screenshot, an evidence collector) runs in a child process through
#   Invoke-SmokeBounded or Invoke-SmokeBoundedProcess. The caller waits for the
#   child with a limit, ends it when the limit is hit, and treats that as a
#   failure with a reason.
# - Evidence is appended to its file section by section, so a collector that
#   hangs costs only its own section.
# - No process tree is ended as a tree (taskkill /T, Kill($true)): Windows reuses
#   pids. Stop-SmokeProcessTree ends the pids of Get-SmokeStopList, one by one.
# - windows_smoke_watchdog.ps1 is the backstop: a separate process that writes
#   evidence and ends the step when the step itself has stopped moving.
#
# Everything written to the evidence directory is redacted here before upload.

$SmokeHelperPath = $PSCommandPath

function Redact-SmokeText {
    param([AllowNull()][string]$Text)
    if ($null -eq $Text) { return "" }
    $redacted = [regex]::Replace($Text, '(?i)(Authorization\s*:\s*(?:Bearer\s+)?)[^\s"'']+', '$1<redacted>')
    $redacted = [regex]::Replace($redacted, '(?i)((?:viewer[_-]?)?token["'']?\s*[=:]\s*["'']?)[^\s"'',;&}]+', '$1<redacted>')
    $redacted = [regex]::Replace($redacted, '(?i)(--token\s+)[^\s"'']+', '$1<redacted>')
    $redacted = [regex]::Replace($redacted, '(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+', '$1<redacted>')
    return $redacted
}

function Redact-MarkerText {
    param([AllowNull()][string]$Text)
    if ($null -eq $Text) { return "" }
    $lines = $Text -split "\r?\n"
    if ($lines.Count -ge 2) { $lines[1] = '<redacted>' }
    if ($lines.Count -ge 5) { $lines[4] = '<redacted>' }
    return Redact-SmokeText ($lines -join [Environment]::NewLine)
}

function Get-SmokeFileText {
    param([string]$Path)
    $leaf = Split-Path -Leaf $Path
    if ($leaf -match '(?i)^token.*\.txt$') { return "<redacted>" }
    try {
        $text = Get-Content -LiteralPath $Path -Raw -ErrorAction Stop
    } catch {
        return "<unreadable: $($_.Exception.Message)>"
    }
    if ((Split-Path -Leaf $Path) -match 'marker') { return Redact-MarkerText $text }
    return Redact-SmokeText $text
}

function Add-SmokeEvidenceFile {
    param(
        [System.Text.StringBuilder]$Builder,
        [string]$Path,
        [switch]$Marker
    )
    if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    [void]$Builder.AppendLine("===== FILE: $Path =====")
    $text = if ($Marker) { Redact-MarkerText (Get-Content -LiteralPath $Path -Raw -ErrorAction SilentlyContinue) } else { Get-SmokeFileText $Path }
    if ($text.Length -gt 200000) { $text = $text.Substring(0, 200000) + [Environment]::NewLine + "<truncated>" }
    [void]$Builder.AppendLine($text)
}

function Get-SmokeHelperPath {
    if ($SmokeHelperPath) { return $SmokeHelperPath }
    return (Join-Path $PSScriptRoot "windows_smoke_evidence.ps1")
}

function Get-SmokePwsh {
    $exe = Join-Path $PSHOME "pwsh.exe"
    if (Test-Path -LiteralPath $exe -PathType Leaf) { return $exe }
    return "pwsh"
}

function ConvertTo-SmokeLiteral {
    # A PowerShell single-quoted literal for a value placed in a child's script text.
    param([AllowNull()][string]$Text)
    if ($null -eq $Text) { return "''" }
    return "'" + [System.Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($Text) + "'"
}

function ConvertTo-SmokeEncodedCommand {
    param([string]$ScriptText)
    return [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($ScriptText))
}

function Read-SmokeTextFile {
    param([string]$Path)
    try {
        if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) { return "" }
        $text = Get-Content -LiteralPath $Path -Raw -ErrorAction Stop
        if ($null -eq $text) { return "" }
        return [string]$text
    } catch {
        return ""
    }
}

function Get-SmokeEvidenceDir {
    param([string]$OutDir = "")
    if (-not $OutDir) {
        if ($env:RUNNER_TEMP) { $OutDir = Join-Path $env:RUNNER_TEMP "windows-smoke-evidence" }
        else { $OutDir = Join-Path ([IO.Path]::GetTempPath()) "windows-smoke-evidence" }
    }
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
    return $OutDir
}

function Add-SmokeEvidenceNote {
    # One dated line in deadlines.txt (or File) in the evidence folder. The file is
    # closed after every line, so the line survives whatever happens to this process next.
    param(
        [string]$Text,
        [string]$OutDir = "",
        [string]$File = "deadlines.txt"
    )
    try {
        $dir = Get-SmokeEvidenceDir -OutDir $OutDir
        $line = [DateTime]::UtcNow.ToString("o") + " " + (Redact-SmokeText $Text)
        [IO.File]::AppendAllText((Join-Path $dir $File), $line + [Environment]::NewLine)
    } catch {
        Write-Warning "Could not write a smoke evidence note: $($_.Exception.Message)"
    }
}

function Invoke-SmokeBoundedProcess {
    # Runs a program as a child and waits for it for at most TimeoutSeconds. The
    # child gets no new window and writes to files, never to this process's output.
    # When the limit is hit the child alone is ended and TimedOut and Problem say so.
    # A non-zero exit code is reported, not judged: the caller decides.
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [double]$TimeoutSeconds = 30,
        [string]$WorkDir = ""
    )
    $result = [pscustomobject]@{
        Name     = $Name
        ChildPid = 0
        Started  = $false
        TimedOut = $false
        ExitCode = $null
        StdOut   = ""
        StdErr   = ""
        Output   = ""
        Seconds  = 0.0
        Limit    = $TimeoutSeconds
        Problem  = ""
    }
    $ownDir = -not $WorkDir
    if ($ownDir) { $WorkDir = Join-Path ([IO.Path]::GetTempPath()) ("smoke-bounded-" + [guid]::NewGuid().ToString("N")) }
    $outFile = Join-Path $WorkDir "stdout.txt"
    $errFile = Join-Path $WorkDir "stderr.txt"
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        New-Item -ItemType Directory -Path $WorkDir -Force | Out-Null
        $startArgs = @{
            FilePath               = $FilePath
            RedirectStandardOutput = $outFile
            RedirectStandardError  = $errFile
            NoNewWindow            = $true
            PassThru               = $true
            ErrorAction            = "Stop"
        }
        if ($ArgumentList.Count -gt 0) { $startArgs["ArgumentList"] = $ArgumentList }
        $proc = Start-Process @startArgs
        $result.Started = $true
        $result.ChildPid = $proc.Id
        # Hold the process handle, so the exit code can still be read after a quick exit.
        try { $null = $proc.Handle } catch { }
        $limitMs = [int][math]::Max(1, [math]::Ceiling($TimeoutSeconds * 1000))
        if ($proc.WaitForExit($limitMs)) {
            try { $result.ExitCode = $proc.ExitCode } catch { $result.ExitCode = $null }
        } else {
            $result.TimedOut = $true
            $result.Problem = "timed out after $TimeoutSeconds s"
            try { $proc.Kill() } catch { }
            [void]$proc.WaitForExit(2000)
        }
    } catch {
        $result.Problem = "could not run: $($_.Exception.Message)"
    }
    $watch.Stop()
    $result.Seconds = [math]::Round($watch.Elapsed.TotalSeconds, 2)
    $result.StdOut = Read-SmokeTextFile $outFile
    $result.StdErr = Read-SmokeTextFile $errFile
    if ($ownDir) { Remove-Item -LiteralPath $WorkDir -Recurse -Force -ErrorAction SilentlyContinue }
    return $result
}

function Invoke-SmokeBounded {
    # Runs PowerShell source in a child pwsh and waits for it for at most
    # TimeoutSeconds. What the source returns comes back as text in Output. A child
    # that fails, cannot start or hits the limit comes back with Problem set.
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$ScriptText,
        [double]$TimeoutSeconds = 30
    )
    $workDir = Join-Path ([IO.Path]::GetTempPath()) ("smoke-bounded-" + [guid]::NewGuid().ToString("N"))
    $resultFile = Join-Path $workDir "result.txt"
    $failFile = Join-Path $workDir "failure.txt"
    $wrapped = @(
        '$ErrorActionPreference = "Stop"'
        '$ProgressPreference = "SilentlyContinue"'
        'try {'
        '    $smokeChildResult = & {'
        $ScriptText
        '    }'
        '    $smokeChildText = (@($smokeChildResult) | ForEach-Object { [string]$_ }) -join [Environment]::NewLine'
        ('    [IO.File]::WriteAllText(' + (ConvertTo-SmokeLiteral $resultFile) + ', $smokeChildText)')
        '    exit 0'
        '} catch {'
        ('    [IO.File]::WriteAllText(' + (ConvertTo-SmokeLiteral $failFile) + ', ($_ | Out-String))')
        '    exit 3'
        '}'
    ) -join [Environment]::NewLine
    $arguments = @("-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", (ConvertTo-SmokeEncodedCommand $wrapped))
    $result = Invoke-SmokeBoundedProcess -Name $Name -FilePath (Get-SmokePwsh) -ArgumentList $arguments -TimeoutSeconds $TimeoutSeconds -WorkDir $workDir
    # The child writes result.txt as its last act, so that file is the proof of success.
    $succeeded = Test-Path -LiteralPath $resultFile -PathType Leaf
    $result.Output = Read-SmokeTextFile $resultFile
    $failure = Read-SmokeTextFile $failFile
    Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
    if (-not $result.Problem -and -not $succeeded) {
        $detail = "no error text"
        if ($failure.Trim()) { $detail = $failure.Trim() } elseif ($result.StdErr.Trim()) { $detail = $result.StdErr.Trim() }
        $result.Problem = "failed (exit code $($result.ExitCode)): $detail"
    }
    return $result
}

function Invoke-SmokeJsonQuery {
    # A bounded query whose child returns JSON rows. Ok is true only when the child
    # finished in time, succeeded and returned at least one row that has KeyProperty.
    param(
        [string]$Name,
        [string]$QueryScript,
        [string]$KeyProperty,
        [double]$TimeoutSeconds = 30
    )
    $query = [pscustomobject]@{ Ok = $false; Reason = ""; Rows = @(); Seconds = 0.0 }
    $run = Invoke-SmokeBounded -Name $Name -ScriptText $QueryScript -TimeoutSeconds $TimeoutSeconds
    $query.Seconds = $run.Seconds
    if ($run.Problem) {
        $query.Reason = "the $Name $($run.Problem)"
        return $query
    }
    $rows = @()
    try {
        $rows = @($run.Output | ConvertFrom-Json -ErrorAction Stop)
    } catch {
        $query.Reason = "the $Name returned text that is not JSON: $($_.Exception.Message)"
        return $query
    }
    $rows = @($rows | Where-Object { $null -ne $_ -and $null -ne $_.$KeyProperty })
    if ($rows.Count -eq 0) {
        $query.Reason = "the $Name returned no rows"
        return $query
    }
    $query.Rows = $rows
    $query.Ok = $true
    return $query
}

function Get-SmokeProcessSnapshot {
    # Every process with its parent and its creation time (Created: ticks, UTC, 0
    # when unknown): one WMI query, run in a child with a limit. The time is a plain
    # number, so it comes back from JSON unchanged.
    param(
        [double]$TimeoutSeconds = 30,
        [string]$QueryScript = 'Get-CimInstance Win32_Process -ErrorAction Stop | Select-Object ProcessId, ParentProcessId, Name, @{ Name = "Created"; Expression = { if ($_.CreationDate) { $_.CreationDate.ToUniversalTime().Ticks } else { 0 } } } | ConvertTo-Json -Compress'
    )
    return Invoke-SmokeJsonQuery -Name "process query" -QueryScript $QueryScript -KeyProperty "ProcessId" -TimeoutSeconds $TimeoutSeconds
}

function Get-SmokeListeners {
    # Every listening TCP socket with its owner, run in a child with a limit. A
    # Windows machine always has some, so an empty answer is a failed query.
    param(
        [double]$TimeoutSeconds = 30,
        [string]$QueryScript = 'Get-NetTCPConnection -State Listen -ErrorAction Stop | Select-Object LocalAddress, LocalPort, OwningProcess | ConvertTo-Json -Compress'
    )
    return Invoke-SmokeJsonQuery -Name "listening-socket query" -QueryScript $QueryScript -KeyProperty "OwningProcess" -TimeoutSeconds $TimeoutSeconds
}

function Get-SmokeRowCreated {
    # When the process of a snapshot row was created, in ticks (UTC); 0 when unknown.
    param($Row)
    try {
        if ($null -eq $Row) { return [long]0 }
        $created = $Row.PSObject.Properties["Created"]
        if ($null -ne $created -and $null -ne $created.Value) { return [long]$created.Value }
    } catch { }
    return [long]0
}

function Format-SmokeTicks {
    param([long]$Ticks)
    if ($Ticks -le 0) { return "unknown" }
    try {
        return ([DateTime]::new($Ticks, [DateTimeKind]::Utc)).ToString("o")
    } catch {
        return "$Ticks"
    }
}

function Get-SmokeTreePids {
    # The root pid and every descendant of it in the rows of a process snapshot.
    # Windows hands the pid of an ended process to a new one, and a row keeps the
    # pid of its parent after the parent has ended. So a matching parent pid alone
    # proves nothing: a row joins only when its process was created no earlier than
    # its parent's. Where the parent's creation time is unknown (the root has
    # already ended), NotBeforeTicks stands in for it; without one, nothing joins
    # there. Refused receives a line for every row older than its parent; Unknown a
    # line for every row with a missing creation time ("could not tell").
    param(
        [object[]]$Processes,
        [int]$RootPid,
        [long]$NotBeforeTicks = 0,
        [System.Collections.Generic.List[string]]$Refused = $null,
        [System.Collections.Generic.List[string]]$Unknown = $null
    )
    $createdOf = @{}
    foreach ($row in $Processes) { $createdOf[[int]$row.ProcessId] = Get-SmokeRowCreated $row }
    $tree = New-Object System.Collections.Generic.HashSet[int]
    [void]$tree.Add($RootPid)
    $queue = New-Object System.Collections.Generic.Queue[int]
    $queue.Enqueue($RootPid)
    while ($queue.Count -gt 0) {
        $parentId = $queue.Dequeue()
        $floor = [long]0
        if ($createdOf.ContainsKey($parentId)) { $floor = [long]$createdOf[$parentId] }
        if ($floor -le 0) { $floor = $NotBeforeTicks }
        foreach ($row in $Processes) {
            if ([int]$row.ParentProcessId -ne $parentId) { continue }
            $childId = [int]$row.ProcessId
            if ($childId -eq $parentId -or $tree.Contains($childId)) { continue }
            $childCreated = [long]$createdOf[$childId]
            if ($floor -le 0 -or $childCreated -le 0) {
                if ($null -ne $Unknown) {
                    $Unknown.Add("pid $childId ($($row.Name), created $(Format-SmokeTicks $childCreated)) names pid $parentId (created $(Format-SmokeTicks $floor)) as its parent, and a creation time is missing: cannot tell whether it is its child")
                }
                continue
            }
            if ($childCreated -lt $floor) {
                if ($null -ne $Refused) {
                    $Refused.Add("pid $childId ($($row.Name), created $(Format-SmokeTicks $childCreated)) names pid $parentId as its parent, but a child of the process that has that pid now cannot be older than $(Format-SmokeTicks $floor): not counted as its child")
                }
                continue
            }
            [void]$tree.Add($childId)
            $queue.Enqueue($childId)
        }
    }
    return , $tree
}

function Get-SmokeStopList {
    # What Stop-SmokeProcessTree may end: the root, then the rows the checked walk
    # found below it. Nothing else is ever on this list.
    param([object[]]$Processes = @(), [int]$RootPid, [long]$NotBeforeTicks = 0, $Refused = $null, $Unknown = $null)
    $tree = Get-SmokeTreePids -Processes $Processes -RootPid $RootPid -NotBeforeTicks $NotBeforeTicks -Refused $Refused -Unknown $Unknown
    $stops = @([pscustomobject]@{ ProcessId = $RootPid; Name = "root" })
    foreach ($row in $Processes) {
        $id = [int]$row.ProcessId
        if ($id -ne $RootPid -and $tree.Contains($id)) { $stops += [pscustomobject]@{ ProcessId = $id; Name = [string]$row.Name } }
    }
    return $stops
}

function Resolve-SmokeListenerCheck {
    # The production-launch check: no process in the app's tree may listen on TCP.
    # It passes only when both queries answered and the process list contains the
    # app itself. "Could not look" is never "nothing there": a row whose creation
    # time is missing fails the check. Refused lists the rows the walk did not count.
    param(
        $Snapshot,
        $Listeners,
        [int]$RootPid
    )
    $check = [pscustomobject]@{ Passed = $false; Reason = ""; Owned = @(); Refused = @() }
    if ($null -eq $Snapshot -or -not $Snapshot.Ok) {
        $check.Reason = "cannot tell which processes belong to the app: " + $(if ($null -eq $Snapshot) { "no process query result" } else { $Snapshot.Reason })
        return $check
    }
    if (@($Snapshot.Rows | Where-Object { [int]$_.ProcessId -eq $RootPid }).Count -eq 0) {
        $check.Reason = "cannot tell which processes belong to the app: the process query does not list the app (pid $RootPid)"
        return $check
    }
    if ($null -eq $Listeners -or -not $Listeners.Ok) {
        $check.Reason = "cannot tell which sockets are listening: " + $(if ($null -eq $Listeners) { "no socket query result" } else { $Listeners.Reason })
        return $check
    }
    $refused = New-Object System.Collections.Generic.List[string]
    $unknown = New-Object System.Collections.Generic.List[string]
    $tree = Get-SmokeTreePids -Processes $Snapshot.Rows -RootPid $RootPid -Refused $refused -Unknown $unknown
    $check.Refused = $refused.ToArray() + $unknown.ToArray()
    if ($unknown.Count -gt 0) {
        $check.Reason = "cannot tell which processes belong to the app: " + ($unknown.ToArray() -join "; ")
        return $check
    }
    $owned = @($Listeners.Rows | Where-Object { $tree.Contains([int]$_.OwningProcess) })
    $check.Owned = $owned
    if ($owned.Count -gt 0) {
        $described = @($owned | ForEach-Object { "$($_.LocalAddress):$($_.LocalPort) (pid $($_.OwningProcess))" }) -join ", "
        $check.Reason = "listening TCP socket(s) in the app's process tree: $described"
        return $check
    }
    $check.Passed = $true
    return $check
}

function Format-SmokeProcessTree {
    # The rows of a process snapshot as an indented tree; Marked pids are flagged.
    param(
        [object[]]$Processes,
        [int[]]$Marked = @()
    )
    $created = @{}
    foreach ($row in $Processes) { $created[[int]$row.ProcessId] = Get-SmokeRowCreated $row }
    $byParent = @{}
    foreach ($row in $Processes) {
        $id = [int]$row.ProcessId
        $parentId = [int]$row.ParentProcessId
        $key = -1
        # A row older than the process that has its parent's pid now is a root (a reused pid).
        if ($parentId -ne $id -and $created.ContainsKey($parentId) -and -not ($created[$id] -gt 0 -and $created[$parentId] -gt 0 -and $created[$id] -lt $created[$parentId])) { $key = $parentId }
        if (-not $byParent.ContainsKey($key)) { $byParent[$key] = New-Object System.Collections.Generic.List[object] }
        $byParent[$key].Add($row)
    }
    $lines = New-Object System.Collections.Generic.List[string]
    $seen = New-Object System.Collections.Generic.HashSet[int]
    $stack = New-Object System.Collections.Generic.Stack[object]
    if ($byParent.ContainsKey(-1)) {
        foreach ($row in @($byParent[-1] | Sort-Object -Property @{ Expression = { [int]$_.ProcessId } } -Descending)) {
            $stack.Push([pscustomobject]@{ Row = $row; Depth = 0 })
        }
    }
    while ($stack.Count -gt 0) {
        $entry = $stack.Pop()
        $id = [int]$entry.Row.ProcessId
        if (-not $seen.Add($id)) { continue }
        $flag = ""
        if ($Marked -contains $id) { $flag = "   <== in the step's tree" }
        $lines.Add(("  " * [int]$entry.Depth) + "$id $($entry.Row.Name)$flag")
        if ($byParent.ContainsKey($id)) {
            foreach ($child in @($byParent[$id] | Sort-Object -Property @{ Expression = { [int]$_.ProcessId } } -Descending)) {
                $stack.Push([pscustomobject]@{ Row = $child; Depth = ([int]$entry.Depth + 1) })
            }
        }
    }
    return ($lines -join [Environment]::NewLine)
}

function Get-SmokeLogFilesText {
    # Runs in a collector child: the app's logs and the smoke run's own files.
    param([string]$TempDir = "")
    $builder = New-Object System.Text.StringBuilder
    $files = @()
    if ($TempDir -and (Test-Path -LiteralPath $TempDir -PathType Container)) {
        $files += Get-ChildItem -LiteralPath $TempDir -File -Recurse -ErrorAction SilentlyContinue |
            Where-Object { @('.log', '.txt', '.json') -contains $_.Extension }
    }
    $tempRoot = [IO.Path]::GetTempPath()
    if ($tempRoot -and (Test-Path -LiteralPath $tempRoot -PathType Container)) {
        $files += Get-ChildItem -Path $tempRoot -Directory -Filter "coperceive-*" -ErrorAction SilentlyContinue |
            ForEach-Object { Get-ChildItem -LiteralPath $_.FullName -File -Recurse -ErrorAction SilentlyContinue } |
            Where-Object { @('.log', '.txt', '.json') -contains $_.Extension }
    }
    $localLogs = Join-Path $env:LOCALAPPDATA "nl.adarsh.coperceive\logs"
    if ($localLogs -and (Test-Path -LiteralPath $localLogs -PathType Container)) {
        $files += Get-ChildItem -LiteralPath $localLogs -File -Filter "*.log" -ErrorAction SilentlyContinue
    }
    foreach ($file in ($files | Sort-Object FullName -Unique)) {
        Add-SmokeEvidenceFile -Builder $builder -Path $file.FullName -Marker:(($file.Name -match 'marker'))
    }
    if ($builder.Length -eq 0) { return "<no files found>" }
    return $builder.ToString()
}

function Get-SmokeSidecarLogsText {
    # Runs in a collector child: serve-*.log anywhere under the temp folder (a
    # recursive search). Without -All it leaves out the coperceive-* folders, which
    # Get-SmokeLogFilesText already covers.
    param([switch]$All)
    $builder = New-Object System.Text.StringBuilder
    $tempRoot = [IO.Path]::GetTempPath()
    $files = @()
    if ($tempRoot -and (Test-Path -LiteralPath $tempRoot -PathType Container)) {
        $files += Get-ChildItem -Path $tempRoot -Filter "serve-*.log" -File -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $All -or $_.FullName -notmatch '[\\/]coperceive-[^\\/]*[\\/]' } |
            Select-Object -First 20
    }
    foreach ($file in ($files | Sort-Object FullName -Unique)) {
        Add-SmokeEvidenceFile -Builder $builder -Path $file.FullName
    }
    if ($builder.Length -eq 0) { return "<no files found>" }
    return $builder.ToString()
}

function Get-SmokeWindowsTypeSource {
    return @(
        'using System;'
        'using System.Runtime.InteropServices;'
        'using System.Text;'
        'public static class SmokeWindows {'
        '    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();'
        '    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);'
        '    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);'
        '    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder text, int count);'
        '    [DllImport("user32.dll")] public static extern bool IsHungAppWindow(IntPtr hWnd);'
        '}'
    ) -join [Environment]::NewLine
}

function Get-SmokeWindowsHelperPath {
    param([string]$CacheDir = "")
    if (-not $CacheDir) {
        $CacheDir = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [IO.Path]::GetTempPath() }
    }
    $bytes = [System.Text.Encoding]::UTF8.GetBytes((Get-SmokeWindowsTypeSource))
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '').ToLowerInvariant().Substring(0, 12)
    } finally {
        $sha.Dispose()
    }
    return Join-Path $CacheDir ("coperceive-smoke-windows-" + $hash + ".dll")
}

function Initialize-SmokeWindowsHelper {
    # Compiles [SmokeWindows] once to a reusable assembly outside timed evidence
    # collection, so timed child collectors load it via `Add-Type -Path` in milliseconds
    # instead of invoking the C# compiler under CPU contention inside a 15 s budget.
    param([string]$CacheDir = "")
    $dllPath = Get-SmokeWindowsHelperPath -CacheDir $CacheDir
    if (Test-Path -LiteralPath $dllPath -PathType Leaf) {
        return $dllPath
    }
    $parent = Split-Path -Path $dllPath -Parent
    if ($parent -and -not (Test-Path -LiteralPath $parent -PathType Container)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $tmpPath = "$dllPath.tmp.$PID." + [guid]::NewGuid().ToString("N") + ".dll"
    try {
        Add-Type -TypeDefinition (Get-SmokeWindowsTypeSource) -OutputAssembly $tmpPath -ErrorAction Stop
        try {
            [IO.File]::Move($tmpPath, $dllPath)
        } catch {
            # Another concurrent process may have placed the identical content-hashed DLL first.
            if (-not (Test-Path -LiteralPath $dllPath -PathType Leaf)) { throw }
        }
        return $dllPath
    } catch {
        return ""
    } finally {
        if (Test-Path -LiteralPath $tmpPath -PathType Leaf) {
            Remove-Item -LiteralPath $tmpPath -Force -ErrorAction SilentlyContinue
        }
    }
}

function Get-SmokeCollectorScript {
    # The source a collector child runs for one evidence section.
    param(
        [ValidateSet("ProcessCommandLines", "Processes", "Sockets", "InstallDir", "LogFiles", "SidecarLogs", "Windows")][string]$Kind,
        [string]$InstallDir = "",
        [string]$TempDir = "",
        [string]$HelperAssemblyPath = ""
    )
    $loadHelpers = ". " + (ConvertTo-SmokeLiteral (Get-SmokeHelperPath))
    switch ($Kind) {
        "ProcessCommandLines" {
            return @(
                $loadHelpers
                '$text = Get-CimInstance Win32_Process -ErrorAction Stop |'
                '    Where-Object { $_.Name -match ''(?i)coperceive|python|node|nsis|uninstall'' } |'
                '    Select-Object ProcessId, ParentProcessId, Name, CommandLine | Format-List | Out-String'
                'Redact-SmokeText $text'
            ) -join [Environment]::NewLine
        }
        "Processes" {
            return 'Get-Process -ErrorAction SilentlyContinue | Sort-Object CPU -Descending | Select-Object -First 60 Id, ProcessName, CPU, WorkingSet64 | Format-Table -AutoSize | Out-String'
        }
        "Sockets" {
            return 'Get-NetTCPConnection -State Listen -ErrorAction Stop | Select-Object LocalAddress, LocalPort, OwningProcess, State | Format-Table -AutoSize | Out-String'
        }
        "InstallDir" {
            return @(
                ('$dir = ' + (ConvertTo-SmokeLiteral $InstallDir))
                'if (Test-Path -LiteralPath $dir -PathType Container) {'
                '    Get-ChildItem -LiteralPath $dir -File -ErrorAction SilentlyContinue | Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize | Out-String'
                '} else {'
                '    "<the install dir does not exist>"'
                '}'
            ) -join [Environment]::NewLine
        }
        "LogFiles" {
            return @(
                $loadHelpers
                ('Get-SmokeLogFilesText -TempDir ' + (ConvertTo-SmokeLiteral $TempDir))
            ) -join [Environment]::NewLine
        }
        "SidecarLogs" {
            return @(
                $loadHelpers
                'Get-SmokeSidecarLogsText'
            ) -join [Environment]::NewLine
        }
        "Windows" {
            $assemblyPath = if ($HelperAssemblyPath) { $HelperAssemblyPath } else { Get-SmokeWindowsHelperPath }
            $loadType = if ($assemblyPath -and (Test-Path -LiteralPath $assemblyPath -PathType Leaf)) {
                'Add-Type -Path ' + (ConvertTo-SmokeLiteral $assemblyPath)
            } else {
                'Add-Type -TypeDefinition ' + (ConvertTo-SmokeLiteral (Get-SmokeWindowsTypeSource))
            }
            return @(
                $loadType
                '$lines = New-Object System.Collections.Generic.List[string]'
                '$hwnd = [SmokeWindows]::GetForegroundWindow()'
                '$fgPid = [uint32]0'
                '$null = [SmokeWindows]::GetWindowThreadProcessId($hwnd, [ref]$fgPid)'
                '$title = New-Object System.Text.StringBuilder 256'
                '$null = [SmokeWindows]::GetWindowText($hwnd, $title, 256)'
                '$class = New-Object System.Text.StringBuilder 256'
                '$null = [SmokeWindows]::GetClassName($hwnd, $class, 256)'
                '$fgName = "?"'
                'try { $fgName = (Get-Process -Id $fgPid -ErrorAction Stop).ProcessName } catch { }'
                '$lines.Add("foreground window: hwnd=$hwnd pid=$fgPid process=$fgName class=''$($class.ToString())'' title=''$($title.ToString())'' hung=$([SmokeWindows]::IsHungAppWindow($hwnd))")'
                '$lines.Add("")'
                '$lines.Add("main window of every process that has one (pid, process, hwnd, hung, responding, title):")'
                'foreach ($p in @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne [IntPtr]::Zero })) {'
                '    $hung = [SmokeWindows]::IsHungAppWindow($p.MainWindowHandle)'
                '    $responding = "not asked"'
                '    if ($p.ProcessName -match ''(?i)coperceive|python|msedgewebview2'') { try { $responding = $p.Responding } catch { $responding = "?" } }'
                '    $lines.Add("$($p.Id) $($p.ProcessName) hwnd=$($p.MainWindowHandle) hung=$hung responding=$responding title=''$($p.MainWindowTitle)''")'
                '}'
                '$lines -join [Environment]::NewLine'
            ) -join [Environment]::NewLine
        }
    }
}

function Add-SmokeEvidenceSection {
    # Collects one section in a child with a limit and appends it to Target at once.
    # The limit is CollectorSeconds or what is left until Deadline, whichever is less.
    param(
        [string]$Target,
        [string]$Title,
        [string]$ScriptText,
        [DateTime]$Deadline,
        [double]$CollectorSeconds = 10
    )
    $remaining = ($Deadline - [DateTime]::UtcNow).TotalSeconds
    $limit = [math]::Floor([math]::Min($CollectorSeconds, $remaining))
    $body = ""
    if ($limit -lt 1) {
        $body = "<not collected: the time allowed for evidence was used up>"
    } else {
        $run = Invoke-SmokeBounded -Name $Title -ScriptText $ScriptText -TimeoutSeconds $limit
        if ($run.Problem) { $body = "<not collected: $($run.Problem)>" } else { $body = $run.Output }
    }
    [IO.File]::AppendAllText($Target, "===== $Title =====" + [Environment]::NewLine + (Redact-SmokeText $body) + [Environment]::NewLine)
}

function Save-SmokeScreenshot {
    # A screenshot of the primary screen as a PNG, taken in a child with a limit.
    param(
        [string]$Path,
        [double]$TimeoutSeconds = 30
    )
    $script = @(
        'Add-Type -AssemblyName System.Windows.Forms'
        'Add-Type -AssemblyName System.Drawing'
        '$bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds'
        '$bitmap = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height'
        '$graphics = [System.Drawing.Graphics]::FromImage($bitmap)'
        '$graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)'
        ('$bitmap.Save(' + (ConvertTo-SmokeLiteral $Path) + ', [System.Drawing.Imaging.ImageFormat]::Png)')
        '$graphics.Dispose()'
        '$bitmap.Dispose()'
        '"saved"'
    ) -join [Environment]::NewLine
    return Invoke-SmokeBounded -Name "screenshot" -ScriptText $script -TimeoutSeconds $TimeoutSeconds
}

function Write-SmokeEvidence {
    # Writes the evidence file section by section. Every collector runs in a child
    # with a limit of CollectorSeconds, and all of them together get BudgetSeconds.
    param(
        [string]$Label = "smoke failure",
        [string]$AppExe = "",
        [string]$InstallDir = "",
        [string]$TempDir = "",
        [string]$OutDir = "",
        [double]$BudgetSeconds = 60,
        [double]$CollectorSeconds = 10
    )
    $OutDir = Get-SmokeEvidenceDir -OutDir $OutDir
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss-fff"
    $target = Join-Path $OutDir ("evidence-" + $stamp + ".txt")
    $header = @(
        "Windows desktop smoke evidence"
        "label: $Label"
        "time: $((Get-Date).ToUniversalTime().ToString("o"))"
        "app: $AppExe"
        "install dir: $InstallDir"
        ""
    ) -join [Environment]::NewLine
    [IO.File]::AppendAllText($target, $header + [Environment]::NewLine)
    $deadline = [DateTime]::UtcNow.AddSeconds($BudgetSeconds)
    $sections = @(
        @{ Title = "PROCESS COMMAND LINES"; Kind = "ProcessCommandLines" }
        @{ Title = "PROCESSES"; Kind = "Processes" }
        @{ Title = "LISTENING SOCKETS"; Kind = "Sockets" }
    )
    if ($InstallDir) { $sections += @{ Title = "INSTALL DIR FILES"; Kind = "InstallDir" } }
    $sections += @{ Title = "APP LOGS AND SMOKE FILES"; Kind = "LogFiles" }
    $sections += @{ Title = "SIDECAR LOGS UNDER THE TEMP FOLDER"; Kind = "SidecarLogs" }
    foreach ($section in $sections) {
        $script = Get-SmokeCollectorScript -Kind $section.Kind -InstallDir $InstallDir -TempDir $TempDir
        Add-SmokeEvidenceSection -Target $target -Title $section.Title -ScriptText $script -Deadline $deadline -CollectorSeconds $CollectorSeconds
    }
    Write-Host "Windows smoke evidence written to $target"
    if ($env:GITHUB_STEP_SUMMARY) {
        Add-Content -Path $env:GITHUB_STEP_SUMMARY -Value "### Windows smoke evidence"
        Add-Content -Path $env:GITHUB_STEP_SUMMARY -Value ("**" + $Label + "**")
        Add-Content -Path $env:GITHUB_STEP_SUMMARY -Value "<pre>"
        $summary = Read-SmokeTextFile $target
        if ($summary.Length -gt 12000) { $summary = $summary.Substring(0, 12000) + [Environment]::NewLine + "<truncated>" }
        Add-Content -Path $env:GITHUB_STEP_SUMMARY -Value ([System.Net.WebUtility]::HtmlEncode($summary))
        Add-Content -Path $env:GITHUB_STEP_SUMMARY -Value "</pre>"
    }
    return $target
}

function Stop-SmokeProcessTree {
    # Ends the root and the processes Get-SmokeStopList found below it, one by one,
    # root first. TimeoutSeconds: three quarters for the process list, one quarter
    # for the processes to be gone. A pid that went to another process after the
    # list was taken is left alone. The list and every outcome are printed and noted
    # in stops.txt; Problems receives what could not be listed, told or ended.
    param(
        [int]$RootPid,
        [long]$NotBeforeTicks = 0,
        [double]$TimeoutSeconds = 15,
        [System.Collections.Generic.List[string]]$Problems = (New-Object System.Collections.Generic.List[string])
    )
    if ($RootPid -le 0) { return }
    $record = {
        param([string]$Text, [bool]$IsProblem = $false)
        Write-Host "SMOKE_STOP: tree of pid ${RootPid}: $Text"
        Add-SmokeEvidenceNote -Text "tree of pid ${RootPid}: $Text" -File "stops.txt"
        if ($IsProblem) { $Problems.Add($Text) }
    }
    $snapshot = Get-SmokeProcessSnapshot -TimeoutSeconds ([math]::Max(1, [math]::Floor($TimeoutSeconds * 0.75)))
    $listedTicks = [DateTime]::UtcNow.Ticks
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds * 0.25)
    $rows = @()
    if ($snapshot.Ok) { $rows = @($snapshot.Rows) } else { & $record "only pid $RootPid itself is ended, the processes below it could not be listed: $($snapshot.Reason)" $true }
    $refused = New-Object System.Collections.Generic.List[string]
    $unknown = New-Object System.Collections.Generic.List[string]
    $stops = @(Get-SmokeStopList -Processes $rows -RootPid $RootPid -NotBeforeTicks $NotBeforeTicks -Refused $refused -Unknown $unknown)
    foreach ($line in $refused) { Write-Host "SMOKE_TREE_REFUSED: $line" }
    foreach ($line in $unknown) { & $record "not ended: $line" $true }
    & $record ("ending " + (@($stops | ForEach-Object { "pid $($_.ProcessId) ($($_.Name))" }) -join ", "))
    foreach ($stop in $stops) {
        $outcome, $failed, $note = "already gone", $false, ""
        try {
            $process = Get-Process -Id $stop.ProcessId -ErrorAction SilentlyContinue
            if ($null -ne $process -and $snapshot.Ok -and $process.StartTime.ToUniversalTime().Ticks -gt $listedTicks) {
                $outcome = "left alone: the pid now belongs to another process (started $($process.StartTime.ToUniversalTime().ToString('o')), list taken $(Format-SmokeTicks $listedTicks))"
            } elseif ($null -ne $process) {
                # A process that is already ending refuses the kill. What counts is
                # that it is gone before the deadline.
                try { $process.Kill() } catch { $note = " (the kill reported: $($_.Exception.Message))" }
                $waitMs = [int][math]::Max(0, ($deadline - [DateTime]::UtcNow).TotalMilliseconds)
                $failed = -not $process.WaitForExit($waitMs)
                $outcome = $(if ($failed) { "still alive $waitMs ms after the kill" } else { "ended" }) + $note
            }
        } catch {
            $message = $_.Exception.Message
            while ((Get-Process -Id $stop.ProcessId -ErrorAction SilentlyContinue) -and [DateTime]::UtcNow -lt $deadline) { Start-Sleep -Milliseconds 100 }
            $failed = [bool](Get-Process -Id $stop.ProcessId -ErrorAction SilentlyContinue)
            if ($failed) { $outcome = "not ended: $message" }
        }
        & $record "pid $($stop.ProcessId) ($($stop.Name)): $outcome" $failed
    }
}

function Wait-SmokeChild {
    param(
        [System.Diagnostics.Process]$Process,
        [int]$TimeoutSeconds = 120
    )
    if ($null -eq $Process) { return $false }
    try {
        return $Process.WaitForExit($TimeoutSeconds * 1000)
    } catch {
        return $false
    }
}

function Find-SmokeInstalledExe {
    # The three searches for the installed app, in a child with a limit. Output is
    # the full path, or nothing when no search found it.
    param([double]$TimeoutSeconds = 120)
    $script = @(
        '$found = Get-ChildItem -Path $env:LOCALAPPDATA -Filter "coperceive-desktop.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1'
        'if (-not $found) {'
        '    $found = Get-ChildItem -Path $env:LOCALAPPDATA -Filter "Coperceive.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1'
        '}'
        'if (-not $found) {'
        '    $found = Get-ChildItem -Path @($env:LOCALAPPDATA, $env:ProgramFiles) -Filter "*coperceive*.exe" -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.Name -notmatch "uninstall" } | Select-Object -First 1'
        '}'
        'if ($found) { $found.FullName }'
    ) -join [Environment]::NewLine
    return Invoke-SmokeBounded -Name "search for the installed app" -ScriptText $script -TimeoutSeconds $TimeoutSeconds
}

function Set-SmokePhase {
    # Tells the watchdog what the step waits for now and for how long at most.
    # Without a watchdog (no SMOKE_PHASE_FILE) this does nothing.
    param(
        [string]$Name,
        [double]$Seconds
    )
    if (-not $env:SMOKE_PHASE_FILE) { return }
    try {
        $deadline = [DateTime]::UtcNow.AddSeconds($Seconds).ToString("o")
        [IO.File]::WriteAllText($env:SMOKE_PHASE_FILE, "$deadline|$Seconds|$Name")
    } catch {
        Write-Warning "Could not tell the smoke watchdog about '$Name': $($_.Exception.Message)"
    }
}

function Start-SmokeWatchdog {
    # Starts windows_smoke_watchdog.ps1 as a separate process that watches
    # TargetPid (this process by default). It fires StepSeconds from now, or
    # JobSeconds after JobStartedUtc, whichever comes first, or when a wait named
    # with Set-SmokePhase runs past its limit.
    param(
        [int]$TargetPid = $PID,
        [double]$StepSeconds = 780,
        [string]$JobStartedUtc = "",
        [double]$JobSeconds = 1500,
        [double]$DumpSeconds = 60,
        [double]$KillSeconds = 15,
        [string]$EvidenceDir = "",
        [string]$ScreenshotDir = "",
        [string]$Label = "Windows smoke step"
    )
    $stepDeadline = [DateTime]::UtcNow.AddSeconds($StepSeconds).ToString("o")
    $jobDeadline = ""
    if ($JobStartedUtc) {
        $jobStart = [DateTime]::Parse($JobStartedUtc, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind)
        $jobDeadline = $jobStart.ToUniversalTime().AddSeconds($JobSeconds).ToString("o")
    }
    $workDir = Join-Path ([IO.Path]::GetTempPath()) ("smoke-watchdog-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $workDir -Force | Out-Null
    $phaseFile = Join-Path $workDir "phase.txt"
    $firedFile = Join-Path $workDir "fired.txt"
    [IO.File]::WriteAllText($phaseFile, "")
    $watchdogScript = Join-Path (Split-Path -Parent (Get-SmokeHelperPath)) "windows_smoke_watchdog.ps1"
    $command = @(
        "& " + (ConvertTo-SmokeLiteral $watchdogScript)
        "-TargetPid $TargetPid"
        "-StepDeadlineUtc " + (ConvertTo-SmokeLiteral $stepDeadline)
        "-JobDeadlineUtc " + (ConvertTo-SmokeLiteral $jobDeadline)
        "-PhaseFile " + (ConvertTo-SmokeLiteral $phaseFile)
        "-FiredFile " + (ConvertTo-SmokeLiteral $firedFile)
        "-EvidenceDir " + (ConvertTo-SmokeLiteral $EvidenceDir)
        "-ScreenshotDir " + (ConvertTo-SmokeLiteral $ScreenshotDir)
        "-DumpSeconds $DumpSeconds"
        "-KillSeconds $KillSeconds"
        "-Label " + (ConvertTo-SmokeLiteral $Label)
    ) -join " "
    $command = $command + [Environment]::NewLine + 'exit $LASTEXITCODE'
    $arguments = @("-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", (ConvertTo-SmokeEncodedCommand $command))
    $startArgs = @{
        FilePath               = (Get-SmokePwsh)
        ArgumentList           = $arguments
        RedirectStandardOutput = (Join-Path $workDir "stdout.txt")
        RedirectStandardError  = (Join-Path $workDir "stderr.txt")
        NoNewWindow            = $true
        PassThru               = $true
        ErrorAction            = "Stop"
    }
    $proc = Start-Process @startArgs
    try { $null = $proc.Handle } catch { }
    $env:SMOKE_PHASE_FILE = $phaseFile
    return [pscustomobject]@{
        Process         = $proc
        WorkDir         = $workDir
        PhaseFile       = $phaseFile
        FiredFile       = $firedFile
        StepDeadlineUtc = $stepDeadline
        JobDeadlineUtc  = $jobDeadline
    }
}

function Stop-SmokeWatchdog {
    # Ends the watchdog when the step is over. WasRunning: it was still watching and
    # had not fired. Fired: it fired (FiredBecause says why); the step must then fail,
    # however far it got. Otherwise ExitCode and Log say how the watchdog ended.
    param($Watchdog)
    $state = [pscustomobject]@{ WasRunning = $false; Fired = $false; FiredBecause = ""; ExitCode = $null; Log = "" }
    if ($null -eq $Watchdog -or $null -eq $Watchdog.Process) { return $state }
    try {
        if (Test-Path -LiteralPath $Watchdog.FiredFile -PathType Leaf) {
            # It fired: let it finish its evidence and end this step; do not cut it short.
            $state.Fired = $true
            [void]$Watchdog.Process.WaitForExit(90000)
        }
        if ($Watchdog.Process.HasExited) {
            try { $state.ExitCode = $Watchdog.Process.ExitCode } catch { }
        } else {
            $state.WasRunning = -not $state.Fired
            $Watchdog.Process.Kill()
            [void]$Watchdog.Process.WaitForExit(5000)
        }
    } catch {
        $state.Log = "could not stop the watchdog: $($_.Exception.Message)" + [Environment]::NewLine
    }
    # It may have fired between the first look and the kill.
    if (Test-Path -LiteralPath $Watchdog.FiredFile -PathType Leaf) {
        $state.Fired = $true
        $state.WasRunning = $false
        $state.FiredBecause = (Read-SmokeTextFile $Watchdog.FiredFile).Trim()
    }
    $state.Log += Redact-SmokeText ((Read-SmokeTextFile (Join-Path $Watchdog.WorkDir "stdout.txt")) + (Read-SmokeTextFile (Join-Path $Watchdog.WorkDir "stderr.txt")))
    Remove-Item Env:\SMOKE_PHASE_FILE -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $Watchdog.WorkDir -Recurse -Force -ErrorAction SilentlyContinue
    return $state
}
