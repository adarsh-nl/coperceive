# SPDX-License-Identifier: Apache-2.0
"""The Windows smoke step cannot wait without a limit, and its limits fit together.

The step hung until the job's 30-minute limit and left no evidence. These tests pin
the wiring that prevents that: the watchdog is armed before anything else, every
limit that existed is unchanged, the new ones fit under the step's and the job's
limits, calls that can block run in a child process, and the evidence still leaves
through the two upload steps. PowerShell itself runs only in CI
(scripts/desktop/test_windows_failfast.ps1).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_YML = ROOT / ".github" / "workflows" / "release.yml"
DESKTOP = ROOT / "scripts" / "desktop"
SMOKE = DESKTOP / "smoke_test_windows.ps1"
HELPERS = DESKTOP / "windows_smoke_evidence.ps1"
WATCHDOG = DESKTOP / "windows_smoke_watchdog.ps1"
SELFTEST = DESKTOP / "test_windows_failfast.ps1"

SELFTEST_STEP = "Run Windows fail-fast self-test"
SMOKE_STEP = "Run Windows Smoke Test on Installed NSIS Package"

# Every count-bounded poll in the smoke script: the loop head as it was before, and
# its nominal limit in seconds (count x pause). The wall-clock deadline equals it.
POLLS = [
    ("while (-not (Test-Path $MarkerFile) -and $elapsed -lt $timeout", "$timeout", 90),
    ("while ($waited -lt 50", "10", 10),
    ("while ($waited -lt 30", "6", 6),
    ("while ($elapsed -lt 45", "45", 45),
    ("for ($i = 0; $i -lt 120", "30", 30),
    ("for ($i = 0; $i -lt 480", "240", 240),
    ("for ($i = 0; $i -lt 60", "15", 15),
    ("while (-not (Test-Path $tempResult) -and $waited -lt 100", "20", 20),
]


def _windows_job() -> str:
    ci = CI_YML.read_text(encoding="utf-8")
    return ci[ci.index("  desktop-windows:") : ci.index("  desktop-macos:")]


def _step(job: str, name: str) -> str:
    start = job.index(f"      - name: {name}\n")
    end = job.find("\n      - ", start + 1)
    return job[start:] if end == -1 else job[start:end]


def _number(text: str, flag: str) -> int:
    found = re.findall(rf"{re.escape(flag)} (\d+)\b", text)
    assert len(found) == 1, f"{flag}: {found}"
    return int(found[0])


def _code_lines(path: Path) -> list[str]:
    """The file's lines without comment lines."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if not line.lstrip().startswith("#")]


def test_the_job_start_is_recorded_before_any_other_step() -> None:
    job = _windows_job()
    steps = job[job.index("    steps:\n") :]
    first = steps[steps.index("      - ") :]
    first = first[: first.index("\n      - ", 1)]
    assert "- name: Record the job start time" in first
    assert "SMOKE_JOB_STARTED_UTC=" in first
    assert "$env:GITHUB_ENV" in first
    assert job.index("SMOKE_JOB_STARTED_UTC=") < job.index("actions/checkout@")


def test_no_limit_that_existed_before_was_changed() -> None:
    job = _windows_job()
    head = job[: job.index("    steps:\n")]
    assert "    timeout-minutes: 30\n" in head
    assert "        timeout-minutes: 2\n" in _step(job, SELFTEST_STEP)
    smoke_step = _step(job, SMOKE_STEP)
    assert "        timeout-minutes: 15\n" in smoke_step
    assert job.count("timeout-minutes:") == 3
    assert "Wait-SmokeChild -Process $installerProc -TimeoutSeconds 120)" in smoke_step
    assert "Wait-SmokeChild -Process $smokeProc -TimeoutSeconds 480)" in smoke_step
    assert "Wait-SmokeChild -Process $uninstallerProc -TimeoutSeconds 120)" in smoke_step

    smoke = SMOKE.read_text(encoding="utf-8")
    # 14 pre-existing -TimeoutSec 10 HTTP calls + 1 CSP violation probe (G13).
    assert re.findall(r"-TimeoutSec (\d+)", smoke) == ["10"] * 15
    assert "$timeout = 90\n" in smoke
    for loop_head, _, _ in POLLS:
        assert loop_head in smoke, loop_head
    assert smoke.count("for ($i = 0; $i -lt 120") == 2
    # Three of the four 200 ms pauses are left: the fourth was the 10 s wait for a
    # stopped tree to be gone, which is now a quarter of the stop's 40 s.
    assert smoke.count("Start-Sleep -Milliseconds 200") == 3
    assert "-NotBeforeTicks $SmokeStartedTicks -TimeoutSeconds 40 -Problems $problems" in smoke
    stop_limits = HELPERS.read_text(encoding="utf-8")
    assert "[math]::Floor($TimeoutSeconds * 0.75)" in stop_limits
    assert "$deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds * 0.25)" in stop_limits
    assert smoke.count("Start-Sleep -Milliseconds 250") == 3
    assert smoke.count("Start-Sleep -Milliseconds 500") == 4


def test_every_poll_also_ends_at_its_nominal_limit_on_the_clock() -> None:
    lines = SMOKE.read_text(encoding="utf-8").splitlines()
    seen = 0
    for loop_head, seconds, _ in POLLS:
        for index, line in enumerate(lines):
            if not line.startswith(loop_head):
                continue
            seen += 1
            assert "[DateTime]::UtcNow -lt $pollDeadline" in line, line
            assert lines[index - 1] == f"$pollDeadline = [DateTime]::UtcNow.AddSeconds({seconds})"
    assert seen == len(POLLS) + 1  # the 120-count poll occurs twice
    # count x pause, from the loops themselves
    assert [nominal for _, _, nominal in POLLS] == [
        90,
        round(50 * 0.2),
        round(30 * 0.2),
        45,
        round(120 * 0.25),
        round(480 * 0.5),
        round(60 * 0.25),
        round(100 * 0.2),
    ]
    assert [seconds for _, seconds, _ in POLLS][1:] == [str(n) for _, _, n in POLLS][1:]


def test_the_watchdog_is_armed_first_and_stopped_last() -> None:
    step = _step(_windows_job(), SMOKE_STEP)
    armed = step.index("$watchdog = Start-SmokeWatchdog ")
    assert step.index('"scripts/desktop/windows_smoke_evidence.ps1")') < armed
    assert armed < step.index("$installer = Get-ChildItem")
    assert armed < step.index("Start-Process -FilePath $installer.FullName")
    assert "-JobStartedUtc $env:SMOKE_JOB_STARTED_UTC" in step
    assert step.index("if (-not $env:SMOKE_JOB_STARTED_UTC) { throw") < armed
    final = step[step.index("          finally {") :]
    assert final.index("Write-SmokeEvidence") < final.index("Stop-SmokeWatchdog $watchdog")
    # A step whose watchdog fired or died is not a pass.
    assert "if ($watchdogState.Fired) {" in final
    assert "} elseif (-not $watchdogState.WasRunning) {" in final
    assert final.rstrip().endswith("if ($watchdogProblem) { throw $watchdogProblem }")


def test_the_watchdog_ends_inside_the_step_limit_and_three_minutes_before_the_job_limit() -> None:
    job = _windows_job()
    step = _step(job, SMOKE_STEP)
    step_seconds = _number(step, "-StepSeconds")
    job_seconds = _number(step, "-JobSeconds")
    dump = _number(step, "-DumpSeconds")
    kill = _number(step, "-KillSeconds")
    step_limit = 60 * _number(step, "timeout-minutes:")
    job_limit = 60 * _number(job[: job.index("    steps:\n")], "timeout-minutes:")
    assert (step_seconds, job_seconds, dump, kill) == (780, 1500, 60, 15)
    assert step_seconds + dump + kill <= step_limit - 30
    assert job_seconds + dump + kill <= job_limit - 180

    # The collectors the watchdog runs fit in its evidence allowance, and each one is
    # capped by what is left of it.
    watchdog = WATCHDOG.read_text(encoding="utf-8")
    collectors = [int(n) for n in re.findall(r"-CollectorSeconds (\d+)", watchdog)]
    queries = [int(n) for n in re.findall(r"\[math\]::Min\((\d+), \(\$dumpDeadline", watchdog)]
    assert collectors == [10, 15, 10]
    assert queries == [10, 10]
    assert sum(collectors) + sum(queries) <= dump
    helpers = HELPERS.read_text(encoding="utf-8")
    assert "[math]::Floor([math]::Min($CollectorSeconds, $remaining))" in helpers
    assert "[double]$BudgetSeconds = 60," in helpers
    assert "[double]$CollectorSeconds = 10\n" in helpers


def test_the_named_waits_of_the_step_cover_the_limits_inside_them() -> None:
    step = _step(_windows_job(), SMOKE_STEP)
    named = re.findall(r'Set-SmokePhase "([^"]+)" (\d+)', step)
    assert named == [
        ("NSIS installer", "135"),  # 120 s wait + 3 s pause
        ("search for the installed app", "135"),  # 120 s limit
        ("installed smoke test", "495"),  # 480 s wait
        ("NSIS uninstaller", "135"),  # 120 s wait + 3 s pause
        ("evidence and cleanup", "150"),  # 60 s evidence + up to three tree kills
    ]
    assert step.index("$located = Find-SmokeInstalledExe -TimeoutSeconds 120") > step.index(
        'Set-SmokePhase "search for the installed app"'
    )
    # A search that hits its limit fails the step and says so in the evidence label.
    assert "search for the installed app timeout (120 s)" in step
    assert 'throw "The search for the installed app did not finish within 120 s."' in step


def test_calls_that_can_block_run_in_a_child_process() -> None:
    step = _step(_windows_job(), SMOKE_STEP)
    for line in step.splitlines() + _code_lines(SMOKE):
        assert not ("Get-ChildItem" in line and "-Recurse" in line), line
        assert "Get-CimInstance" not in line, line
        assert "Get-NetTCPConnection" not in line, line
        assert "& taskkill" not in line, line
        assert "CopyFromScreen" not in line, line
        assert not line.lstrip().startswith("& $pyExe"), line
    for path in (SMOKE, HELPERS, WATCHDOG, SELFTEST):
        for line in _code_lines(path):
            assert not ("Start-Process" in line and "-Wait" in line), line
            for unbounded in (
                "Wait-Process",
                "Wait-Job",
                "Receive-Job",
                "Start-Job",
                "Start-ThreadJob",
            ):
                assert unbounded not in line, line
    # In the helpers and the watchdog these calls exist only as source for a child.
    for path in (HELPERS, WATCHDOG):
        for line in _code_lines(path):
            for call in ("Get-CimInstance ", "Get-NetTCPConnection ", "CopyFromScreen("):
                if call in line:
                    assert "'" in line[: line.index(call)], line
            assert "& taskkill" not in line, line
    # A recursive file search is either source for a child, or inside the two
    # functions that only a collector child runs.
    helper_lines = _code_lines(HELPERS)
    collectors_start = helper_lines.index("function Get-SmokeLogFilesText {")
    collectors_end = helper_lines.index("function Get-SmokeCollectorScript {")
    for index, line in enumerate(helper_lines + _code_lines(WATCHDOG)):
        if "Get-ChildItem" in line and "-Recurse" in line:
            in_collector = collectors_start < index < collectors_end
            assert in_collector or "'" in line[: line.index("Get-ChildItem")], line
    smoke = SMOKE.read_text(encoding="utf-8")
    assert 'Invoke-SmokeBoundedProcess -Name "bundled Python --version" -FilePath $pyExe' in smoke
    # Requests stay in the smoke script's process, each with both of its limits.
    assert '$PSDefaultParameterValues["Invoke-RestMethod:OperationTimeoutSeconds"] = 10\n' in smoke
    assert 'ContainsKey("OperationTimeoutSeconds")' in SELFTEST.read_text(encoding="utf-8")


def test_a_failed_or_slow_query_fails_the_production_listener_check() -> None:
    smoke = SMOKE.read_text(encoding="utf-8")
    start = smoke.index("$prodSnapshot = Get-SmokeProcessSnapshot")
    block = smoke[start : smoke.index("PROD_LAUNCH_VERIFIED", start)]
    assert "$prodSockets = Get-SmokeListeners" in block
    check = "Resolve-SmokeListenerCheck -Snapshot $prodSnapshot -Listeners $prodSockets"
    assert check + " -RootPid $prodProc.Id" in block
    failed = block.index("if (-not $prodCheck.Passed) {")
    note = block.index('Add-SmokeEvidenceNote "production launch listener check failed: ')
    error = block.index('Write-Error "Security failure: ')
    assert failed < note < error < block.index("exit 8")
    assert "SilentlyContinue" not in block

    helpers = HELPERS.read_text(encoding="utf-8")
    assert "'Get-CimInstance Win32_Process -ErrorAction Stop | Select-Object" in helpers
    assert "'Get-NetTCPConnection -State Listen -ErrorAction Stop | Select-Object" in helpers
    resolve = helpers[helpers.index("function Resolve-SmokeListenerCheck") :]
    resolve = resolve[: resolve.index("\nfunction ")]
    assert resolve.index("-not $Snapshot.Ok") < resolve.index("$check.Passed = $true")
    assert resolve.index("-not $Listeners.Ok") < resolve.index("$check.Passed = $true")
    assert resolve.index("does not list the app") < resolve.index("$check.Passed = $true")
    assert resolve.count("$check.Passed = $true") == 1

    selftest = SELFTEST.read_text(encoding="utf-8")
    for case in (
        "-QueryScript 'throw \"planted query failure\"'",
        "-TimeoutSeconds 2 -QueryScript 'Start-Sleep -Seconds 600'",
        "-QueryScript '\"[]\"'",
        "a failed process query passed the listener check",
        "a timed-out socket query passed the listener check",
        "a listening socket in the tree passed the check",
    ):
        assert case in selftest, case


def test_a_reused_pid_does_not_join_the_process_tree() -> None:
    helpers = HELPERS.read_text(encoding="utf-8")
    # The process query carries each creation time as a plain number.
    assert '@{ Name = "Created"; Expression = {' in helpers
    walk = helpers[helpers.index("function Get-SmokeTreePids") :]
    walk = walk[: walk.index("\nfunction ")]
    # A row joins only when it is no older than its parent; an unknown time never
    # joins and is reported apart, as "cannot tell".
    unknown = walk.index("if ($floor -le 0 -or $childCreated -le 0) {")
    older = walk.index("if ($childCreated -lt $floor) {")
    assert unknown < walk.index("$Unknown.Add(") < older < walk.index("$Refused.Add(")
    assert older < walk.index("[void]$tree.Add($childId)")
    assert "if ($floor -le 0) { $floor = $NotBeforeTicks }" in walk

    # The listener check, the tree stop and the watchdog all use that one walk.
    resolve = helpers[helpers.index("function Resolve-SmokeListenerCheck") :]
    resolve = resolve[: resolve.index("\nfunction ")]
    walk_call = "Get-SmokeTreePids -Processes $Snapshot.Rows -RootPid $RootPid -Refused $refused"
    assert walk_call + " -Unknown $unknown" in resolve
    # "Cannot tell" fails the check before any socket is looked at.
    cannot_tell = resolve.index("if ($unknown.Count -gt 0) {")
    assert cannot_tell < resolve.index("$owned = ") < resolve.index("$check.Passed = $true")
    assert "cannot tell which processes belong to the app" in resolve[cannot_tell:]
    smoke = SMOKE.read_text(encoding="utf-8")
    stop = smoke[smoke.index("function Stop-AppTree {") :]
    stop = stop[: stop.index("\n}\n")]
    assert "Stop-SmokeProcessTree -RootPid $RootPid -NotBeforeTicks $SmokeStartedTicks " in stop
    started = smoke.index("$SmokeStartedTicks = [DateTime]::UtcNow.Ticks")
    assert started < smoke.index("Test-Path $AppExe")
    # The tree text of the watchdog's evidence follows the same rule, so a loop of
    # parent pids cannot hide the step's tree.
    tree_text = helpers[helpers.index("function Format-SmokeProcessTree") :]
    tree_text = tree_text[: tree_text.index("\nfunction ")]
    assert "-and $created.ContainsKey($parentId) -and -not ($created[$id] -gt 0 " in tree_text
    assert "-and $created[$id] -lt $created[$parentId])) { $key = $parentId }" in tree_text
    watchdog = WATCHDOG.read_text(encoding="utf-8")
    assert "Created = [long]$startTime.ToUniversalTime().Ticks" in watchdog
    assert "Get-SmokeTreePids -Processes $treeRows -RootPid $TargetPid" in watchdog

    # The self-test: an older program that only shares a parent pid is left out, a
    # real child's socket still fails the check, and a failure says how it was counted.
    selftest = SELFTEST.read_text(encoding="utf-8")
    for case in (
        'if ($reuseList -ne "100,200") {',
        "sockets of an older program that only shares a parent pid failed the listener check",
        "the refused join was not reported",
        "a listening socket of a real child passed the listener check",
        "a row without a creation time passed the listener check",
        "a row without a creation time outside the tree failed the listener check",
        'if ($orphanList -ne "100,200") {',
        'if ($bareList -ne "100") {',
        "the process tree of a loop of parent pids reads",
    ):
        assert case in selftest, case


def test_no_process_tree_is_ended_as_a_tree() -> None:
    """Only pids of the creation-time-checked stop list are ended, one by one."""
    step = _step(_windows_job(), SMOKE_STEP)
    scripts = (SMOKE, HELPERS, WATCHDOG, SELFTEST)
    for line in step.splitlines() + [line for path in scripts for line in _code_lines(path)]:
        assert "taskkill" not in line.lower(), line
        assert "Kill($true)" not in line, line
        assert "Stop-Process" not in line, line
    helpers = HELPERS.read_text(encoding="utf-8")
    listing = helpers[helpers.index("function Get-SmokeStopList {") :]
    listing = listing[: listing.index("\nfunction ")]
    # The list is the root and rows of the checked walk, nothing else.
    assert "$tree = Get-SmokeTreePids -Processes $Processes -RootPid $RootPid " in listing
    assert "if ($id -ne $RootPid -and $tree.Contains($id)) { $stops += " in listing
    assert listing.count("$stops ") == 2 and listing.count("$stops += ") == 1
    ender = helpers[helpers.index("function Stop-SmokeProcessTree {") :]
    ender = ender[: ender.index("\nfunction ")]
    # The stop takes its pids only from that list, and ends each on its own.
    assert "$stops = @(Get-SmokeStopList -Processes $rows -RootPid $RootPid " in ender
    loop = ender.index("foreach ($stop in $stops) {")
    assert ender.count(".Kill()") == 1 and ender.index("$process.Kill()") > loop
    assert "$process = Get-Process -Id $stop.ProcessId " in ender[loop:]
    # The list is recorded before the first process is ended, each outcome after it.
    assert ender.index('& $record ("ending "') < loop
    assert '& $record "pid $($stop.ProcessId) ($($stop.Name)): $outcome" $failed' in ender[loop:]
    assert 'Add-SmokeEvidenceNote -Text "tree of pid ${RootPid}: $Text" -File "stops.txt"' in ender
    # A pid that went to another process after the list was taken is left alone.
    assert "$process.StartTime.ToUniversalTime().Ticks -gt $listedTicks" in ender[loop:]
    # A bounded child that hits its limit is ended alone.
    bounded = helpers[helpers.index("function Invoke-SmokeBoundedProcess {") :]
    bounded = bounded[: bounded.index("\nfunction ")]
    assert "try { $proc.Kill() } catch { }" in bounded
    # The watchdog ends the processes of its own checked list, then the step.
    watchdog = WATCHDOG.read_text(encoding="utf-8")
    assert watchdog.count(".Kill()") == 2
    assert "$process.StartTime -ne $victim.Started" in watchdog

    selftest = SELFTEST.read_text(encoding="utf-8")
    for case in (
        "stopping a real parent and child reported",
        "the child of the fake hung child (pid $grandPid) survived the stop",
        "was not recorded as ended in stops.txt",
        "the stop list of the made-up app is '$stopList', expected '100,200'",
        "which is not in the checked tree",
        "the stop list with a row without a creation time is '$unknownList', expected '100,200'",
        "the stop list did not report the row without a creation time",
    ):
        assert case in selftest, case


def test_a_bounded_call_that_did_not_answer_cannot_end_as_passed() -> None:
    smoke = SMOKE.read_text(encoding="utf-8")
    passed = smoke.index('Write-Host "Windows Desktop smoke test PASSED successfully."')
    last_check = smoke.rindex("Assert-SmokeBoundsHeld ", 0, passed)
    assert "\n" not in smoke[last_check:passed].strip()
    assert smoke.count("\nAssert-SmokeBoundsHeld ") == 4
    stop = smoke[smoke.index("function Stop-AppTree {") :]
    stop = stop[: stop.index("\n}\n")]
    assert "-Problems $problems" in stop
    assert 'foreach ($problem in $problems) { Add-SmokeBoundProblem "stopping the tree of ' in stop
    helpers = HELPERS.read_text(encoding="utf-8")
    ender = helpers[helpers.index("function Stop-SmokeProcessTree {") :]
    ender = ender[: ender.index("\nfunction ")]
    for problem in ("could not be listed", '"not ended: $line" $true', "still alive $waitMs ms"):
        assert problem in ender, problem
    assert "if ($IsProblem) { $Problems.Add($Text) }" in ender
    capture = smoke[smoke.index("function Capture-ScreenShot(") :]
    capture = capture[: capture.index("\n}\n")]
    assert "if ($shot.TimedOut) {\n        Add-SmokeBoundProblem " in capture


def test_the_planted_never_ending_step_is_reachable_only_from_the_self_test() -> None:
    smoke = SMOKE.read_text(encoding="utf-8")
    params = smoke[smoke.index("param(") : smoke.index("$ErrorActionPreference")]
    assert params.index("[string]$AppExe") < params.index("[switch]$PlantedHang")
    assert smoke.index("if ($PlantedHang) {") < smoke.index("Test-Path $AppExe")
    for workflow in (CI_YML, RELEASE_YML):
        assert "PlantedHang" not in workflow.read_text(encoding="utf-8")
    callers = [
        path.name
        for path in sorted(DESKTOP.iterdir())
        if path.is_file() and path != SMOKE and "PlantedHang" in path.read_text(encoding="utf-8")
    ]
    assert callers == [SELFTEST.name]
    # The release workflow still starts the script with the app as its only argument.
    release = RELEASE_YML.read_text(encoding="utf-8")
    assert "pwsh scripts/desktop/smoke_test_windows.ps1 $installedExe.FullName\n" in release
    step = _step(_windows_job(), SMOKE_STEP)
    assert '"scripts/desktop/smoke_test_windows.ps1", $installedExe.FullName)' in step


def test_the_self_test_runs_first_and_covers_the_watchdog() -> None:
    job = _windows_job()
    selftest_step = _step(job, SELFTEST_STEP)
    assert "pwsh -NoProfile -File scripts/desktop/test_windows_failfast.ps1" in selftest_step
    assert job.index(f"- name: {SELFTEST_STEP}") < job.index(f"- name: {SMOKE_STEP}")
    selftest = SELFTEST.read_text(encoding="utf-8")
    for needed in (
        '" -PlantedHang")',
        "Start-SmokeWatchdog -StepSeconds 4 {WATCHDOG}",
        "'Set-SmokePhase \"planted wait\" 3'",
        "returned 0 after its watchdog fired",
        "outside the watchdog budget",
        "watchdog evidence leaked a token",
        "wrote evidence although the step ended in time",
    ):
        assert needed in selftest, needed


def test_the_evidence_still_leaves_through_the_two_upload_steps() -> None:
    job = _windows_job()
    scan_ev = _step(job, "Stage and scan Windows smoke evidence")
    assert "        if: always()\n" in scan_ev
    evidence = _step(job, "Upload Windows smoke evidence")
    assert (
        "        if: always() && steps.scan_windows_smoke_evidence.outcome == 'success'\n"
        in evidence
    )
    assert "          name: desktop-windows-smoke-evidence\n" in evidence
    assert (
        "          path: ${{ runner.temp }}/evidence/desktop-windows-smoke-evidence\n" in evidence
    )
    scan_shots = _step(job, "Stage and scan Windows screenshots")
    assert "        if: always()\n" in scan_shots
    shots = _step(job, "Upload Windows screenshots")
    assert "        if: always() && steps.scan_windows_screenshots.outcome == 'success'\n" in shots
    assert "          path: ${{ runner.temp }}/evidence/desktop-windows-screenshots\n" in shots
    assert job.index(f"- name: {SMOKE_STEP}") < job.index("- name: Upload Windows smoke evidence")
    # 2 stage+scan steps + 2 scan-gated upload steps.
    assert job.count("if: always()") == 4

    helpers = HELPERS.read_text(encoding="utf-8")
    watchdog = WATCHDOG.read_text(encoding="utf-8")
    # Only .txt files in the evidence folder and .png files in the screenshot folder.
    evidence_names = r'Join-Path \$OutDir \("evidence-" \+ \$stamp \+ "(\.\w+)"\)'
    assert re.findall(evidence_names, helpers) == [".txt"]
    assert '[string]$File = "deadlines.txt"' in helpers
    assert "(Join-Path $dir $File)" in helpers
    assert helpers.count('-File "') == 1 and '-File "stops.txt"' in helpers
    assert 'Join-Path $outDir ("watchdog-" + $stamp + ".txt")' in watchdog
    assert 'Join-Path $ScreenshotDir ("watchdog-" + $stamp + ".png")' in watchdog
    assert 'Join-Path $env:RUNNER_TEMP "windows-smoke-evidence"' in helpers
    assert 'Join-Path $env:RUNNER_TEMP "e2e-shots"' in watchdog
    # A token file is never read, and every section passes through the redactor.
    assert "if ($leaf -match '(?i)^token.*\\.txt$') { return \"<redacted>\" }" in helpers
    assert "(Redact-SmokeText $body)" in helpers
    # The watchdog finishes its file before it ends the step's own process.
    assert watchdog.index("ending the step's own process") < watchdog.index("$target.Kill()")
    assert watchdog.index("foreach ($victim in $victims)") < watchdog.index("$target.Kill()")
    # Ending the step does not depend on the evidence: the dump is inside try/catch.
    dump = watchdog[watchdog.index("\ntry {\n    $outDir = ") : watchdog.index("$killDeadline = ")]
    assert "\n} catch {\n    Add-WatchdogText " in dump
    assert watchdog.count("$target.Kill()") == 1
    assert "if ($childId -eq $PID -or $inTree.Contains($childId)) { continue }" in watchdog


def test_windows_foreground_helper_is_compiled_before_timed_collection() -> None:
    """W1: [SmokeWindows] is compiled once outside the timed 15 s collector and loaded via -Path."""
    helpers = HELPERS.read_text(encoding="utf-8")
    watchdog = WATCHDOG.read_text(encoding="utf-8")
    selftest = SELFTEST.read_text(encoding="utf-8")

    assert "function Initialize-SmokeWindowsHelper {" in helpers
    assert "-OutputAssembly $tmpPath" in helpers
    assert "'Add-Type -Path ' + (ConvertTo-SmokeLiteral $assemblyPath)" in helpers

    # Watchdog precompiles before entering its wait loop and before $dumpDeadline starts.
    init_idx = watchdog.index("$windowsHelperAssembly = Initialize-SmokeWindowsHelper")
    dump_idx = watchdog.index("$dumpDeadline = [DateTime]::UtcNow.AddSeconds($DumpSeconds)")
    assert init_idx < dump_idx
    assert '-Kind "Windows" -HelperAssemblyPath $windowsHelperAssembly' in watchdog

    # Self-test measures compile vs precompiled load and enforces Add-Type -Path.
    assert "SMOKE_WINDOWS_HELPER_TIMING:" in selftest
    assert "Add-Type -Path " in selftest
