# Confirm-command dialog (v0.2, experiment builder part c)

Status: built in this part. One shared dialog for anything the app runs on a server, first used by the model-run submit in New evaluation.

Rule it implements: anything that runs on the cluster from the app needs an explicit confirmation dialog that shows the exact command, with the default focus on Cancel; nothing runs automatically.

## What exists at the base

- No cluster action has a modal confirmation. Every flow is an inline panel: the script in a `<pre>`, a checkbox, and a button that stays disabled until the box is ticked (see "Flows still to convert").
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
| `onConfirm(text)` | Called at most once per mount, with the text that was on screen. Return a promise: both buttons stay disabled until it settles. If it rejects, the dialog stays open, shows the error's message (in a block that scrolls when it is long) and moves the focus to Cancel. |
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

## Flows still to convert (not in this part)

Lines are at the base of this part. The owning part is a proposal for the plan, not a decision made here.

| Flow | Where | Proposed part |
|---|---|---|
| Re-submit a saved plan from run history (checkbox "I reviewed the script and want to submit it") | `web/src/desktop/RunHistory.tsx:481-496` | Capsule in the UI ("Rerun on cluster", B6) |
| Cancel a job from job watch (checkbox "I want to cancel this job") | `web/src/desktop/JobWatch.tsx:305-324` | Experiment builder, the tracking part (A3) |
| Cancel a job from run history ("Cancel job" then "Confirm cancel") | `web/src/desktop/RunHistory.tsx:401-411` | Same part as job watch |
| Remove previews on the server (inline `role="alertdialog"` row, destructive button first) | `web/src/desktop/ClusterDatasetSettings.tsx:167-184` | Cluster update (F4), which adds its own dialog on the same screens |
| Prepare a whole split as a job array (checkbox) | `web/src/desktop/hpc/DatasetView.tsx:1380-1392` | Ablation grids (A5), which adds the array limits to the dialog |
| Prepare one scene (checkbox "Confirm preparing scene …") | `web/src/desktop/hpc/DatasetView.tsx:1436-1449` | Same part as the whole split |

Not a cluster action, so not this dialog's job: removing a saved server from the app uses `window.confirm` (`web/src/desktop/HpcServers.tsx:335`).

The backend's refusal for an unconfirmed submission still says "tick the confirmation" (`src-tauri/src/job_submit.rs:929`). The app never sends an unconfirmed submission, and run history still has a tick box, so the text changes when that flow is converted.

## Risks and limits

- **Pointer double click on the opener.** The second click of a double click on **Submit job…** lands wherever the pointer is once the dialog is up. Focus on Cancel does not protect against the pointer, so the confirm button ignores a click whose click count is 2 or more (a first click has 1, a key press 0); a deliberate double click on the confirm button still confirms on its first click. Measured in headless Chromium with the count set by the test driver; that each operating system's webview reports the count the same way when the element under the pointer has changed is unverified. An arming delay was considered and left out (timing-dependent tests).
- **Events that are not key presses in the page.** The menu bar's items and their shortcuts (Quit, the navigation items) are handled outside the page and still work while the dialog is open. A navigation item changes the screen underneath, and because the workspace keeps New evaluation mounted when its tab is hidden, the dialog stays on top of another screen until it is answered. It still names the server and shows the script; nothing is confirmed without the confirm button.
- **Invisible characters.** The text is shown literally, so a control or text-direction character is on screen but takes no space. The dialog counts them and says so; it does not refuse. The count uses a fixed list (control characters, soft hyphen, zero-width and joiner characters, line and paragraph separators, text-direction marks, tag characters), not every such character in Unicode: variation selectors and look-alike letters are not counted.
- **Background content.** `aria-modal` plus the focus trap is what keeps keyboard and screen-reader users inside; the page behind is not marked inert. Unverified with a real screen reader.
- **Long text.** Lines wrap (`pre-wrap`, `overflow-wrap: anywhere`) so nothing is hidden to the right; a wrapped line can look like two. The label states the line count and Copy gives the exact text.
- **Tests.** Behaviour is tested in jsdom, which has no layout; size, wrapping and contrast are asserted on the style sheet there and measured in headless Chromium by one browser test that continuous integration does not run. Real focus rings, a screen reader and a real submission from the packaged app are checked by hand (steps in the pull request).
