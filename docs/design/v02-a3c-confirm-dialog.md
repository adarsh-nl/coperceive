# Confirm-command dialog (v0.2, experiment builder part c)

Status: built in this part. One shared dialog for anything the app runs on a server, first used by the model-run submit in New evaluation.

Rule it implements: anything that runs on the cluster from the app needs an explicit confirmation dialog that shows the exact command, with the default focus on Cancel; nothing runs automatically.

## What exists at the base

- No cluster action has a modal confirmation. Every flow is an inline panel: the script in a `<pre>`, a checkbox, and a button that stays disabled until the box is ticked (the list under "Flows still to convert").
- The modal dialogs that do exist (`DiagnosticsDialog.tsx`, the delete-scene dialog in `LibraryScreen.tsx`, `viewer/ExportDialog.tsx`) are hand-rolled per screen. None sets the initial focus, traps Tab or returns the focus. `web/src/desktop/components/` has no dialog.
- The backend already binds a submission to what was shown (`src-tauri/src/job_submit.rs`, `submit_saved_plan`): it refuses `confirmed == false`, reads the saved plan again, renders the script again and refuses when its hash differs from the hash of the preview. This part does not change it.

## What this part builds

- `web/src/desktop/components/ConfirmCommandDialog.tsx`, styled by the `.c-confirm*` rules in `web/src/index.css` (theme tokens only).
- New evaluation: **Generate submission script** still renders the script in the page. The checkbox is gone; **Submit job…** opens the dialog with the same preview object, and only the dialog's **Submit job** calls `submit_run_plan`, with that preview's hash and `confirmed: true`. An accepted job closes the dialog; a refused one keeps it open with the reason and the focus on Cancel, and the page keeps the reason too.
- The inline checkbox was removed, not kept beside the dialog: two confirmations for one action teach people to click through both, and the dialog is the stronger one (it names the server, starts on Cancel and confirms once).

## Contract for later callers

Mount the component to open it, unmount it to close it. Props:

| Prop | Meaning |
|---|---|
| `title` | The question, sentence case: "Submit this job?" |
| `serverName` | The server's name as the user saved it. |
| `effect` | A clause that completes "On \<server\>, …" without a final full stop. The dialog writes the sentence; it is the dialog's description for screen readers. |
| `command` | `{ state: "loading" }`, `{ state: "ready", text }` or `{ state: "failed", message }`. Confirm and Copy are disabled unless it is ready. `message` says what happened; the dialog adds what to do. |
| `commandLabel` | What the text is, sentence case: "Job script", "Command". In a sentence the dialog writes a small first letter ("the job script") unless the label starts with an initialism ("SSH command"). |
| `confirmLabel`, `busyLabel` | The confirm button names the action ("Submit job", "Submitting…"), never "OK" or "Yes". |
| `details` | Optional short facts to check with the text (resources; for bring-your-own-model the commit and both trust settings). Text, not controls: key presses in the dialog do not reach React key handlers. Above about five lines it scrolls in its own block. |
| `sameRun()` | Optional, for a job submission. Called once per mount; asks whether a job of the same run is queued or running and resolves with the line to show ("" for none), never rejects (`sameRunNote` in `sameRun.ts`). Confirm waits for it and is then enabled whatever it says. Passed by New evaluation, New experiment and both ways to run a job again in Run history. |
| `onConfirm(text)` | Called at most once per mount, with the text that was on screen. Return a promise: both buttons stay disabled until it settles. If it rejects, the dialog stays open, shows the error's message (in a block that scrolls when it is long) and moves the focus to Cancel. The dialog adds "Choose Cancel, then try again." unless the message itself says "Choose Cancel". |
| `onCancel()` | Cancel, Esc, or Enter while Cancel has the focus. Never called while `onConfirm` is running. |

What the dialog guarantees: `role="alertdialog"`, `aria-modal`, labelled by the title and described by the sentence; the text is one text node (markup and escape sequences are never interpreted) in a labelled, keyboard-scrollable region; a note when the text holds characters that take no space on screen; Copy copies exactly that text; focus starts on Cancel, Tab and Shift+Tab go round inside (the dialog moves the focus itself, because which controls Tab visits by default differs between webviews and system settings), stray focus returns to Cancel, the focus goes back to the opener on close (tried once more after the closing render when the opener was disabled); Esc and Enter-on-Cancel cancel; a click outside does nothing; a click on the confirm button that the webview counts as the second or later of a multiple click does nothing; no key press reaches the page behind or a window shortcut; the dialog is drawn over every other layer of the app except the toasts.

Rules for callers:

1. Keep the text and what is sent in one object (New evaluation keeps the `SubmissionPreview`: its `script` is shown, its `preview_hash` is sent). Never render the text a second time for the backend.
2. Build the text with the existing Rust renderers and quoting helpers. The dialog shows text; it never builds or edits it.
3. Close the dialog when the action succeeded and show the outcome in the page. When it failed, throw from `onConfirm` with a message that says what happened and what to do; the dialog shows it and stays open until Cancel. To ask again, mount it again.
4. Callers that fetch the text when the dialog opens (re-submit, cluster update) pass `loading`, then `ready` or `failed`.
5. A caller that streams output after the confirm (cluster update) shows it in its own view; the dialog only asks.
6. The opener must hold the focus when it mounts the dialog, because the focus goes back to whatever held it. Call `event.currentTarget.focus()` in the opener's click handler: some webviews do not focus a button on a mouse click (unverified here for the macOS webview; the call is harmless where the click already focuses).
7. The opener must be able to take the focus in the render that unmounts the dialog. An opener that is disabled while the action runs must be enabled again in that same render (New evaluation clears its busy state and closes the dialog together), or the focus is left on the page body.

Planned callers: training runs, ablation grids (pass the cell count, throttle and GPU-hour bound as `details`), bring-your-own-model, "Rerun on cluster" from a capsule, the fault studio's cluster runs, and the cluster update.

## Which actions need the dialog

**A dialog** is needed when the command changes files or jobs on the server, or when the user starts a computation there beyond reading and listing. So the capsule build and the config override check have one although they change nothing: each starts a program that works through the run's files or loads the model plugin.

**No dialog** for these:

- **Bounded reads.** The connection test, the version check, detecting and indexing a dataset, the state of its scenes, the disk use of the previews, browsing folders, the checks and option lists of a plan, job states, logs, metrics and curves, run history, the summary a capsule build starts from, and the stream a dataset or run is viewed through. None of them writes on the server. Opening a built-in run or a sweep's cell copies files to this computer and is a read too.
- **Saving a plan.** It writes one small JSON file, `<results_root>/plans/<plan id>.json`, in the user's results folder and starts nothing. New evaluation saves on a click; New experiment and "Run again from a capsule" save on their own before they show the script. Read strictly, the rule at the top covers this file; leaving it without a dialog is a decision, made because the job that uses the plan is confirmed in full.
- **What happens only on this computer**: the library, maps, the viewing cache, the saved servers.

A confirmed submission also makes the run's log folder and writes its job spec file before it calls `sbatch`. The dialog shows the job script and the job spec, but not the `mkdir` of the log folder.

## Flows still to convert

None. The flows that asked in another way at the base of this part, and one that did not ask, were converted in v0.2:

| Flow | Where | What is shown, and what holds the run to it |
|---|---|---|
| Re-submit a saved plan, and run again from a capsule | Run history | The job script; the backend renders it again and compares the hash. |
| Cancel a job (was a tick box in Job watch and two buttons in Run history) | Job watch, Run history | `scancel <job id>` from `cancel_run_job_command`; `cancel_run_job` takes that text and refuses any other before it asks the server anything. |
| Remove previews on the server (was an inline row, destructive button first) | Settings, Cluster datasets | The `coperceive dataset previews ... --remove` command from `dataset_previews_command`; `dataset_previews` removes only when it gets that text, and only reads without one. |
| Prepare a whole split or the rest of it, and prepare one scene (were tick boxes) | Dataset view | The job script of the preview; `dataset_prepare_submit` takes the preview's hash and sends the stored script. |
| Open predictions of a custom pipeline's run (did not ask) | Job watch, Run history | The `coperceive predictions import ... --force` command from `open_predictions_command`, which replaces an earlier import of the run. `open_predictions` refuses such a run without that text. A built-in run is only read, so it opens at once. |

For a command that is not a job, one Rust function writes the text. The dialog shows it, the confirm sends it back, and the backend writes it again and compares before it runs anything that changes the server. An edit of the server profile in between that changes the command (the results folder, the coperceive command) is therefore refused, not run with other words. An edit of only the SSH destination is not noticed, because the text does not name it: the command then runs on the new destination. There a cancel still asks Slurm first whether the job is this plan's, and an import still reads the run's saved plan first; the removal of the previews has no such check. The command line has the same actions (`coperceive experiment cancel`, `coperceive dataset previews --remove`, `coperceive predictions import`), and `tests/fixtures/plan_parity/cluster_actions.json` holds both sides to one text.

The Training and Sweeps pages have no button that cancels a job. `cancel_run_job` finds a job by the name the app gave its plan, which those jobs do not have; cancel them on the cluster with `scancel <job id>`, or a training with `coperceive experiment cancel`.

Not a cluster action, so not this dialog's job: removing a saved server from the app uses `window.confirm` (`web/src/desktop/HpcServers.tsx`).

## Risks and limits

- **Pointer double click on the opener.** The second click of a double click on **Submit job…** lands wherever the pointer is once the dialog is up. Focus on Cancel does not protect against the pointer, so the confirm button ignores a click whose click count is 2 or more (a first click has 1, a key press 0); a deliberate double click on the confirm button still confirms on its first click. Measured in headless Chromium with the count set by the test driver; that each operating system's webview reports the count the same way when the element under the pointer has changed is unverified. An arming delay was considered and left out (timing-dependent tests).
- **Events that are not key presses in the page.** The menu bar's items and their shortcuts (Quit, the navigation items) are handled outside the page and still work while the dialog is open. A navigation item changes the screen underneath, and because the workspace keeps New evaluation mounted when its tab is hidden, the dialog stays on top of another screen until it is answered. It still names the server and shows the script; nothing is confirmed without the confirm button.
- **Invisible characters.** The text is shown literally, so a control or text-direction character is on screen but takes no space. The dialog counts them and says so; it does not refuse. The count uses a fixed list (control characters, soft hyphen, zero-width and joiner characters, line and paragraph separators, text-direction marks, tag characters), not every such character in Unicode: variation selectors and look-alike letters are not counted.
- **Background content.** `aria-modal` plus the focus trap is what keeps keyboard and screen-reader users inside; the page behind is not marked inert. Unverified with a real screen reader.
- **Long text.** Lines wrap (`pre-wrap`, `overflow-wrap: anywhere`) so nothing is hidden to the right; a wrapped line can look like two. The label states the line count and Copy gives the exact text.
- **Tests.** Behaviour is tested in jsdom, which has no layout; size, wrapping and contrast are asserted on the style sheet there and measured in headless Chromium by one browser test that continuous integration does not run. Real focus rings, a screen reader and a real submission from the packaged app are checked by hand (steps in the pull request).
