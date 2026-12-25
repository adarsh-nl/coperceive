# v0.2 F5: dataset check inside the app (local scenes)

Written on 2026-12-22 against `release/v0.2.0` at `d5ea9b5`; part f5b's sections added on 2026-12-25 against `7384023`. Reference for the command-line side: [Validate](../validate.md#progress-lines-and-findings).

## What the feature is

Library, a local scene, **Check this scene**: the existing validation runs for that scene only, off the UI thread, with progress ("Checking 3 of 6 checks…") and Cancel. The result lists the report's findings grouped by check, each with the report's own level, a one-line explanation and, where the finding has a time, a way to open the viewer there. **Save report** writes the same Markdown and JSON as the command line. The last result per scene is kept until the scene changes on disk. Out of scope: cluster scenes, new checks, changed thresholds, fixing data.

## What existed on the base

- `coperceive validate <root>` (`validate_root`, `write_report`) accepts one scene folder as its root. It had no progress and no way to list findings.
- "Re-check" in the Library called `validate_scene`, a blocking command that ran the same command line with the bundled Python, read `aggregate` from the JSON report, kept one boolean and deleted the report. The Library validates stale scenes the same way in the background.
- That boolean is cached in `state.json` (`validation_cache`), keyed by the scene path and fresh while the modification time of `manifest.json` is unchanged. This answers the specification's "content hash, or mtime if that's what the library uses": it is the modification time.
- A streaming runner with start-up, silence and whole-run limits and a cancel flag (`ssh::run_local_streaming`), a registry of cancel flags by request id, and the `coperceive-progress-1` line format existed for cluster commands.

## What the report can and cannot support

| In the report | Level of its own | Agent | Time | Listed as a finding |
| --- | --- | --- | --- | --- |
| Pose warnings (`speed`, `acceleration`, `smoothed_acceleration`), top 20 per scene by value | `"severity": "warning"` | yes | yes | yes |
| Hard failure `missing_frames` (a count per scene; per agent in `time_sync`) | none; the report groups it under `hard_failures` | in the message | no | yes |
| Hard failure `cross_agent_sync_miss` | as above | the agent without a pose | no | yes |
| Hard failure `unreadable_scene` (the read error's text) | as above | no | no | yes |
| `altitude`, `agreement`, `coverage`, `centreline` | none: counts and distributions | no | no | no |

Consequences, stated rather than papered over:

- Only pose warnings can offer "Go to": a gap has a count and no time.
- The report lists at most 20 pose warnings per scene. The findings document carries the full count beside the listed count, so the result view can say "20 of 57".
- No check looks at sensors (the specification's "cross-sensor sync" is cross-agent pose sync). A fixture with a missing sensor therefore has no finding to expect, and adding a sensor check is out of scope. The nearest thing the report does detect is a scene whose table is missing: it is `unreadable_scene`. The tests use that and say so.

## The findings model

`coperceive.validate.findings(report)` is a pure function of the report. It returns one flat list: scenes in report order and, within a scene, in the order of the checks (`read` for a scene that could not be read, then `time_sync`, `cross_sync`, `pose`). There is one finding per row the report itself calls a finding, so the number of `hard_failure` findings equals `hard_failure_count`.

```json
{"check": "pose", "level": "warning", "kind": "speed", "scene_id": "Town03-000",
 "message": "Speed of 52.3 m/s is above the limit of 40.0 m/s.", "agent_id": "vehicle", "time_us": 3700000}
```

`level` is `hard_failure` (the report's name for that group) or the warning row's own `severity`; nothing finer is invented. A warning row without a `severity` takes the name of the list it stands in (`pose.warnings`, so `warning`), as a hard failure takes its group's name, and a row of an unknown kind gets a message of only its kind, value and threshold. `agent_id` and `time_us` are absent, not null, where the report has none. `findings_document(report)` wraps the list with the six check names and the counts of the command's summary line (`coperceive-validate-findings-1`).

## The progress protocol

`validate_root` and `_scene_report` take an optional callback (default none; the report is byte for byte the same with it). `validate --progress-json` prints its events as `coperceive-progress-1` lines:

`started`, `loading`…, `scenes {total}`, then per scene `reading {folder, done, total}`, six times `check {folder, check, index, total: 6}`, `scene {folder, done, total}`, then `written {json, markdown}` and `result {document}`. A `working {elapsed_s}` line is printed every five seconds while scenes are read and checked.

- **The count is six** because `_scene_report` has six parts. Two steps are outside it on purpose. Reading the scene loads every point sweep and can be the slowest step, so it has its own event and its own words ("Reading the scene…"). The centreline block does nothing without a maps folder, so it runs under the sixth `check` event and the `scene` event marks its end.
- **Plain lines.** With the flag, stdout carries progress lines only. The two "wrote" lines become the `written` event and the summary line becomes `summary` in the `result` document. Without the flag stdout is unchanged. Exit codes are the same in both modes.
- **Heartbeat.** The `working` lines let the app tell a long read from a frozen process without guessing how long a scene may take.
- **`folder`, not `scene_id`.** Progress names the scene folder, which is known before the scene is read. The report and the findings carry the manifest's scene id as `scene_id`; the two differ when a folder is not named after its scene, so they have different keys.

## Where the result is kept, and why

```text
<app data folder>/scene-checks/<SHA-1 of the scene path>/
    report.json   the command's JSON report, byte for byte
    report.md     the command's Markdown report, byte for byte
    check.json    {schema: "coperceive-scene-check-1", scene_path, manifest_mtime_ms, valid, document}
```

- **Not in `state.json`:** that file is rewritten whole on every save, and it would grow by one full report per scene.
- **Not in the scene folder:** the app never writes into a scene. A store that would lie inside the scene folder is refused before anything is created.
- **The command's own files:** the child writes both reports into a working folder inside the store, and that folder is renamed into place. "Save report" (part f5b) is then a copy, and equality with the command line holds by construction.
- **Keyed like the cache:** the folder name comes from the scene path; `check.json` records the manifest's modification time, read before the run. If it differs when the run ends, nothing is kept.
- **One run, two records.** The same function writes the report folder and then the cache record under one lock. The record has the fields the Library already reads: `valid`, the same manifest time, and the frame count and pose time range from `report.json` (the most samples any agent has, and `time_range_us`), from which the Library shows a scene's sample count and duration when `COMPLETE.json` does not record them. The background validation and "Check this scene" (`check_scene`) both go through it, so there is no second validation path. Reading a kept check also requires the cache record to carry the same manifest time and the same `valid`; otherwise there is no kept check. The two can therefore not be shown disagreeing.
- **Through the app's state writer.** The record is saved through the app's one coalesced state writer, as every other change to `state.json` is, and the engine waits for that write; a direct write of the file would be overwritten by the writer's next save of anything else. Because of that wait, every caller runs off the UI thread (`check_scene` is an async command). If the write fails, the earlier record is put back in the writer's state as well, so the app's state matches the folder.
- **Stopped or failed:** the working folder is removed and the earlier kept check, if any, stays.
- **Replacing a kept check** is done by renames only: the earlier folder moves aside, the new one moves in, then the earlier one is deleted. If the new folder cannot be moved in or its record cannot be written, the earlier one is put back, so a scene's folder always holds the three files of one run.
- **Scenes validated by an earlier version** have a flag in the cache and no kept check until they are checked again; `read_scene_check` answers "none" for them.

## Parity with the command line

`document` in `check.json` is the `result` line's document, passed through unchanged, and `findings_document` is the only code that builds it. One committed file, `tests/fixtures/scene_check/pose_jump.ndjson`, holds both sides: a Python test compares the real command's output for a synthetic scene with it, and a Rust test feeds the same lines through the app's engine and compares what it keeps and returns.

## The app's side (part f5a)

- `scene_check::check` (Rust): runs `validate <scene> --progress-json` through `platform::python_command` under `ssh::run_command_streaming` (the existing runner, now also usable with a prepared command). Limits: 120 s to the first line, 120 s of silence, 30 minutes in all.
- Commands: `check_scene(scene_path, request_id)` (async; emits `scene-check-progress`) and `read_scene_check(scene_path)`. No new permission or capability: they are app commands of the main window, like the existing ones.
- Cancel is the existing `cancel_cluster_command(request_id)`: a scene check registers its request id in the registry the cluster commands use, so one command stops either kind and the two share one space of ids (the web makes a fresh id per request).
- The engine forwards every progress line except `written` and `result`. The two paths of `written` are inside the run's working folder, which is renamed or removed before the command returns; `result` is the command's return value.
- Web: `checkScene`, `cancelSceneCheck`, `readSceneCheck`, `onSceneCheckProgress` and `sceneCheckProgressText` in `web/src/desktop/local.ts`, used by the result view of part f5b.
- "Runs in the sidecar" is read as "in the bundled Python, as a child process": it reuses the command line byte for byte, adds no HTTP route, and works when no local session is running.

## Parts

| Part | What | State |
| --- | --- | --- |
| f5a | Findings model, progress lines, `--progress-json`, the app's engine and commands, the kept check, web wrappers | merged |
| f5b | The result view in the Library, "Go to", "Save report", pruning kept checks of removed scenes, the guide page | this part |

Cluster scenes may follow as jobs with a confirmation dialog; they are not part of F5's acceptance.

## The result view (part f5b)

A "Dataset check" section in the Library's inspector (`SceneCheckSection.tsx`), shown in the desktop app only (the check runs the bundled Python; a page served by `coperceive serve` has none). Its data model is `sceneCheckView.ts`, pure functions of the findings document:

- **Grouping.** One group per check that has findings, in the order the checks run: `read` first, then the document's `checks`, then any check name the document does not list, in the order it first appears. Within a group the document's order is kept (pose warnings: largest value first). The checks of the document that listed nothing are named in one line, "No findings from …"; for a scene that could not be read that line is left out, because no check ran.
- **Words.** A level is shown as the report's word made into a label (`hard_failure` is "Hard failure", `warning` is "Warning", an unknown word is shown as it is). A hard failure also has a heavier, solid outline, so colour is never the only sign. Check names have labels that follow the words of the validate page's "What the report contains" ("Time sync and gaps", "Cross-agent sync", "Pose sanity", "Altitude", "Cross-agent boxes", "Coverage", and "Reading the scene" for `read`); an unknown check shows its name.
- **Capped pose warnings.** When `warnings_listed` is below `warning_count`, the pose group says "20 of 57 pose warnings are listed, the largest first."
- **Go to.** A finding with `time_us` has a "Go to 3.7 s" button, with the time in the viewer's own clock (`formatClock`). It calls the Library's `onOpenScene(path, {timeUs})`, the shared open-at-a-place action: the desktop shell opens the viewer window on that one scene at that time, so the place carries no scene id (as the scene search's hits do for a Library row).
- **One button for Check and Cancel.** The same button reads "Check this scene" and, while a check runs, "Cancel", so the keyboard stays on it. The listener for progress is in place before the check is asked for. A stopped check is a note, not an alert; a failed one is an alert. In both cases an earlier result stays as it was, as the engine keeps it.
- **State per scene.** The section keeps what it knows per scene path while the Library is open, so a check that runs on while another scene is selected is shown again when its scene is selected. The kept check is read with `read_scene_check` the first time a scene is shown, and again when the Library's cached answer for the scene changes (for example when the background validation of a changed scene ends), so the section never keeps showing an answer the Library has replaced.
- "Re-check" and the `validate_scene` command are gone: "Check this scene" is the same run (the engine), with progress and Cancel.

## Save report (part f5b)

`save_scene_check_report(scene_path)` (Tauri) asks for the folder in the native dialog itself, so the page never names a folder to write into, and `scene_check::save_report` copies the kept `report.json` and `report.md`:

- **Names:** `coperceive-validate.json` and `coperceive-validate.md`, the CLI's defaults. The bytes are the kept files, which are the CLI's own; so the saved files equal what `coperceive validate <full path of the scene folder>` writes for the scene as it was checked (the reports name the scene by the path the command was given, so a relative path gives other bytes).
- **Folder checks:** a full path to a folder that exists; not the checked scene's folder or inside it, and not the app's store or inside it, both as written and with links resolved. Only the checked scene is refused: a folder of another scene is not recognised as one.
- **No overwrite:** if either name exists in the folder (a link counts, even a dangling one), nothing is written. Each file is created with "create new", so a file or link that appears after that check is never written through. If the second file cannot be written, the first is removed: both or neither.
- **Current only:** only a check that `read` returns (the scene unchanged since) is saved; the two files are read under the engine's lock, so a check that ends at the same moment cannot mix two runs.
- The saved files have the folder's normal permissions (the user chose where they go); the reports name the scene by its full path, which the guide says.

## Pruning kept checks (part f5b)

"Remove…" in the Library (`delete_library_scene`) removes the scene's kept check (`scene_check::forget`) once the scene is in the Trash, under the engine's lock. A check of that scene that ends later keeps nothing, because its manifest is gone. Kept checks of scenes removed outside the app, or of a library folder that was moved, stay in the store: each is small, nothing reads them again, and deciding that a scene is gone from a folder that may only be unmounted is not safe.

## Risks and limits

- The time a check takes on a long real scene is not known yet; the 30 minute cap is a guess until measured. A scene above it must be checked from a terminal, and the error says so.
- A report with a non-finite number (two samples with the same time give an infinite speed) is not JSON to a strict reader; on the base such a scene could not be validated in the app at all. The engine does not need to parse the report: the flag comes from the findings document, whose messages spell such a value as a word, and the report is kept as the command wrote it. Only the frame count and time range that the Library takes from the report are then left unset: unless the scene's `COMPLETE.json` records them, the Library row of such a scene shows its flag without a sample count and a duration, and the Library's existing fill-in of a missing duration validates the scene once more each time the app is started, with the same result.
- The findings document holds none of the report's paths (the `written` line carries the two output paths), but the message of an unreadable scene repeats the read error's text, which can name a file inside the scene folder by its full path. `check.json` and whatever part f5b shows or saves from it can therefore hold such a path. The text is kept, because the user needs it to see what is wrong.
- Kept checks of scenes removed outside the app stay in the store until the user clears the app's data; each is small. "Remove…" in the Library removes the scene's kept check (part f5b).
- An app that is killed mid-run leaves one working folder (`.run-…`) in the store, and nothing removes it later. The same holds for a moved-aside folder (`.old-…`) that could not be deleted, for example while one of its files is open on Windows. Both are small and neither is ever read.
- The reports hold full paths, so the store is readable by the user only (0700 on Unix, and the app's data folder too when a check is the first thing that creates it) and nothing from it goes into documentation or tests.
