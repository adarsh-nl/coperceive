# v0.2: blocked items and failures outside the parts

Each entry is a failure whose cause lies outside the pull request it showed up on, recorded as
the v0.2 mission brief asks: what fails, where it was seen, the evidence that the change did not
cause it, and what would unblock it. Nothing here is fixed by this note. An entry is removed by the
change that fixes its cause or, where only CI can show that the fix works, once CI has shown it.

## 1. Desktop end-to-end test: frame gap over 300 ms during playback

**What fails.** The real-app end-to-end test, step 2 (relaunch and playback), requirement (c):
`run_playback_requirement_c` in `scripts/desktop/e2e_desktop.py` records the time between frame
changes while the viewer plays a recording for about 15 seconds, and asserts that the largest
steady-state gap is at most 300 ms:

```text
AssertionError: Frame change gap exceeded 300ms: <n>ms
```

**Where it was seen.** On GitHub-hosted runners, in the `desktop-linux` and `desktop-macos` jobs
(step "Run Real-App Linux UI E2E Test" or "Run Real-App macOS UI E2E Test"), each time on the
first attempt of the run:

| Run | Commit | Job | Largest gap |
|---|---|---|---|
| 51442297414 | `1886512` on `release/v0.2.0` (the merge of #322) | desktop-macos | 368.0 ms |
| 51244331763 | `526c617`, a branch of the v0.1.4 work (#332, into `release/v0.1.4`), not part of v0.2 | desktop-linux | 305.0 ms |
| 51417417836 | #338, head `126072e` of the A7a part | desktop-linux | 302.0 ms |
| 51620469496 | #352, head `1a96c75` of the B12a part | desktop-linux | 325.0 ms |
| 51699611464 | #354, head `732c78f` of the A5a part | desktop-macos | 416.0 ms |
| 52067071189 | #391, commit `903c075` of the fix for `--agents` | desktop-linux | 312.0 ms |

**Why the cause is outside those changes.**

- The same assertion fails on `release/v0.2.0` itself (run 51442297414) and on a commit with none
  of the v0.2 parts (run 51244331763: its history since the point where `release/v0.2.0` began
  holds only v0.1.4 work).
- #352, #354 and #391 change no file under `web/`, `src-tauri/` or `scripts/desktop/`, where the
  viewer, the desktop shell and the end-to-end test live; this holds for the heads that failed and
  for the heads that were merged. #338 changes two Rust files under `src-tauri/` (`lib.rs` and
  `model_code.rs`, for registering a model's code) and nothing under `web/` or `scripts/desktop/`.
- The same job passes on a re-run of the same commit and on neighbouring commits: the second
  attempts of runs 51699611464 (#354) and 51417417836 (#338) passed it, and on `release/v0.2.0`
  the runs on the commits just before and after `1886512` (51407759356 on `67ea57f`, 51444814814
  on `f926702` and 51445427149 on `c571fa4`) passed both the Linux and the macOS end-to-end steps.

**Likely cause (not measured).** The limit is a wall-clock bound on a shared, virtualised runner;
the gaps seen are 2 to 116 ms over it (about 1 to 39 percent). Nothing here measures the runners'
load.

**What would unblock it.** A decision by the maintainer on requirement (c), for example: keep the
limit and accept a re-run of the job when it fails this way; measure the gap distribution over many
runs and set the limit from it; or make the test count frames shown per second instead of the
single largest gap. Changing the limit or the measure changes what the test promises, so it is not
done in a part.

## 2. Desktop end-to-end self-test on Windows: an evidence collector times out

**What fails.** The `desktop-windows` job's step "Run Windows fail-fast self-test"
(`scripts/desktop/test_windows_failfast.ps1`) starts a stand-in step that hangs on purpose
(`planted-hang`) and one that waits too long (`planted-wait`), and checks that the watchdog's
evidence file for each holds every expected line. In the runs below one evidence collector did not
answer within its time limit, so a line was missing and the self-test threw
`watchdog evidence (<stand-in>) lacks '<line>'`: for `planted-wait` in the last run, for
`planted-hang` in the others.

**Where it was seen.** Each time on the first attempt of the run:

| Run | Commit | Missing line | What the evidence file holds instead |
|---|---|---|---|
| 51136938602 | `f55a6b4` on `release/v0.1.4` | `foreground window: hwnd=` | foreground window and hung-window flags: `<not collected: timed out after 15 s>` |
| 51122454383 | #322, head `5ae52cd` of the F10 part | `foreground window: hwnd=` | foreground window and hung-window flags: `<not collected: timed out after 15 s>` |
| 51413349089 | #337, head `cdd6d8e` of the B3b part | `saved as ` | screenshot: `<not collected: timed out after 10 s>` |
| 52268896165 | #405, head `a589f4b` of the B6d part | `saved as ` | screenshot: `<not collected: timed out after 10 s>` |

**Why the cause is outside those changes.**

- The same step fails in the same way (the foreground-window collector timing out after 15 s) on
  `release/v0.1.4` (run 51136938602 on `f55a6b4`), whose history since the point where
  `release/v0.2.0` began holds none of the v0.2 parts.
- The self-test and the helpers it loads live under `scripts/desktop/`. None of #322, #337 and
  #405 changes any file under `scripts/`.
- The job passed on the second attempts of runs 51122454383 (#322) and 51413349089 (#337).
- The screenshot collector's 10 s timeout (the runs of #337 and #405) has not been seen on a commit without a v0.2
  part; it is a different collector in the same evidence file and the same step.

**What would unblock it.** Since these runs, #350 ("precompile SmokeWindows helper outside timed
15s Windows evidence collector", merged into `release/v0.1.4`) has reached `release/v0.2.0`; it
targets the 15 s foreground-window timeouts. The 10 s screenshot timeout has recurred with it (#405's run). It
needs a maintainer's decision on the collectors' time limits on hosted Windows runners, or a
measure of how long each collector takes there.
