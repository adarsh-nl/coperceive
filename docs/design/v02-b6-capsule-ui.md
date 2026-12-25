# v0.2 B6: the reproducibility capsule in the app

Design note for item B6 of the v0.2 work. It ships in B6's first part (b6a) and is kept up to date by the later parts. The user-facing contract is `docs/spec/repro-card.md`; the capsule format is item A1's (`docs/design/v02-a1-experiment-model.md`, ADR 0024). Code is cited as `path` and symbol. Written on `c571fa4`. **Unverified** means read but not run or measured.

## 1. What B6 has to deliver

- A1's capsule visible on every run.
- "Rerun on cluster", with the confirmation of the exact command.
- "Export paper table": a table whose cells link to their capsules.

## 2. What exists

| Piece | Where | What it does |
|---|---|---|
| Repro card in Run history | `web/src/desktop/RunHistory.tsx` (base), `reproPreviewLines` in `runPlan.ts`, `preview_repro_card` in `src-tauri/src/main.rs` | "Export repro card": a version 1 card, built on the laptop by the bundled exporter (`repro export <plan> --profile <mirror> --stdout`) from a mirror of the run's small files (`stage_remote_run` in `src-tauri/src/repro.rs`). |
| Capsule exporter | `coperceive/repro/capsule_export.py` `export_capsule` | `repro export --capsule`: reads `run.json`, each scene's `boxes.parquet`, `metrics.json` and `matches.parquet`, the job spec and scenes listing under `.slurm`, and the checkpoint the run loaded. Refuses a run without a job spec. |
| Confirmation dialog | `web/src/desktop/components/ConfirmCommandDialog.tsx` | The one dialog for anything the app runs on a server: the exact text, focus on Cancel, confirm once. |
| Remote coperceive calls | `read_builtin_plugins` in `src-tauri/src/run_plan.rs` | The app already runs the profile's coperceive command on the login node over SSH (`model list --json`). |

What the base gets wrong, checked against the code:

1. **A built-in run's card has no score and no code commit.** The mirror holds no `run.json` and no scene `metrics.json`, and the profile path of `export_card` never reads either, so `metrics` is `null` and `code.git_commit` is unknown for every card the app builds.
2. **The app cannot build a capsule on the laptop.** The exporter hashes binary files (the box files, the checkpoint, up to 64 GiB) and reads the match files. The app's remote reads are text and capped at 256 KiB. Staging them would copy gigabytes or need a second exporter that takes digests from elsewhere.
3. **No run the app submits has a job spec.** The app renders its own job script and writes no `<run_id>.job.json`, so `repro export --capsule` refuses every one of its runs.
4. **Job watch shows no card at all.**

## 3. The parts

| Part | Content |
|---|---|
| **b6a** | `repro export --capsule --allow-no-job-spec` (a capsule with `job` `null`); `capsule_command` and `preview_capsule` in the app: the cluster's own exporter, run over SSH on the run's folder after the exact command is confirmed; `CapsulePanel` in Run history and Job watch with the plain-language summary (`capsuleSummary` in `web/src/desktop/capsule.ts`) and Save; shared command cases; E2E step 5j, a browser test, docs. |
| **b6b** | The capsule in the viewer's predictions panel: `GET /api/predictions/{run_id}/capsule` reads `<run>/capsule.json`, or for the run of an opened bundle its `repro/card.json`, checks it with `check_card` and serves it read only (`coperceive/repro/run_capsule.py`); the fold **Capsule** in the Predictions block shows it with B6a's summary (`CapsuleSummaryView`, moved out of `CapsulePanel`), or the command that writes one, or the reason it is refused. Read only, so no parity case. |
| b6c | Rerun from a capsule: import, bind to a profile, a new plan id, the confirmation dialog, plan parity cases with the app column; repair or retire "Re-run with same plan". |
| b6d | The paper table with links to capsules (opt-in). |

## 4. How b6a works

**The app has no capsule writer.** Decided: the app runs the CLI's exporter where the run's files are and keeps the text it prints; TypeScript only reads it. Options were (a) stage more files to the laptop and run the bundled exporter there (point 2 above: binary files and a checkpoint of any size over a capped text channel), (b) a second writer in Rust or TypeScript from remote hashes (two writers of one format drift; the ids hash Python's JSON text, design note A1 section 7), (c) the cluster's exporter over SSH. Chosen (c). It also builds the capsule where the run's files are, so the scrubber knows the cluster's own account and host names.

**The command.** `capsule_argv` in `src-tauri/src/repro.rs`, for a saved built-in plan: the profile's coperceive command (as `model list --json` uses it), then `repro export <plan id> --capsule --root <--scenes of the run line> --predictions <the plan's output folder> [--checkpoint <the run line's checkpoint= option>] [--time-limit <the run's time limit>] --allow-no-job-spec --stdout`. Every value but the time limit comes from the saved plan and the server profile. The time limit comes from the page: in Run history it is sacct's `Timelimit`, in Job watch the walltime the job was submitted with, which is the form's text as typed (`run_walltime` in `src-tauri/src/job_submit.rs` keeps it unchanged). It is accepted only as a Slurm duration of at most 12 characters (digits, `:` and `-`; `UNLIMITED` and zero are left out), then written in sacct's form, `HH:MM:SS` or `D-HH:MM:SS` (`card_time_limit`), so that `240` from Job watch and `04:00:00` from Run history give one run the same `resources.time` and the same capsule id. A value of the plan that is empty, starts with `-` or holds a line break is refused. Quoting is `quote_remote_argv`. The cases in `tests/fixtures/capsule_command/cases.json` (spaces, quotes, `$`, backticks, non-ASCII, a dropped limit, no checkpoint option) are checked on both sides: Rust builds each argv and line exactly, a POSIX shell gives every word back (Unix), Python's parser reads each argv as the export it means and `shlex` splits each line into it.

**Confirmation, then once.** `capsule_command` reads the plan and returns the exact SSH line and runs nothing. The page shows it in `ConfirmCommandDialog` (title "Build the capsule on the cluster?", focus on Cancel, Esc runs nothing). `preview_capsule` gets the text that was on screen, builds the command again from the saved plan and refuses, running nothing, when the two differ. The command runs once with a limit of 120 seconds; it writes nothing on the server.

**What comes back.** Stdout must be one repro card of version 2 (`parse_capsule`); it is kept byte for byte, so Save writes the file `repro export --capsule --out` writes and the ids still match. An older coperceive on the cluster (argparse's "unrecognized arguments") gets a message that names the version to update to; any other refusal shows the last line the command printed on stderr, where argparse and the exporter put their message (a login shell's greeting comes before it). Stdout that is not JSON gets a message that names both causes: text the login shell prints on start, or an older coperceive.

**A custom pipeline** writes no `run.json`, so the capsule exporter has nothing to describe. It keeps the version 1 card from the mirror, built on the laptop, with no command on the cluster and no dialog. Its time limit goes through the same `card_time_limit` before it reaches `--time-limit` (`card_args`), so `240` from Job watch and `04:00:00` from Run history give that card the same `resources.time` too.

**The summary.** `capsuleSummary` turns the document into five sections (What ran, On what data, Which code, Fingerprints, Results), one sentence on whether it can run again, and the unknown fields in words (`REPRO_UNKNOWN_PHRASES`, moved out of `reproPreviewLines`, plus the version 2 fields). Hashes are shown by their first 12 digits. The Results line is the pooled row (no agent, no source) at each threshold.

**Accessibility.** The panel is a region named by its heading ("Capsule" or "Repro card"), every control is a button with a visible name, "Show capsule" is not disabled while the plan is read so the dialog can give the focus back to it, and messages are text with a role (`alert`, `status`), not colour alone. On Job watch's dark panel the panel uses that panel's own message colours in both themes.

## 4b. How b6b works

**Where the file is.** A capsule is a file the user writes (`repro export --capsule --out`); nothing writes one into a run folder by itself. The viewer looks for it at one place, `capsule.json` in the run's folder beside `run.json`, so a capsule that is kept with its run is found and nothing else is searched. For the run of an opened bundle the bundle's own `repro/card.json` is the document instead: the bundle was checked when it was opened, it is the one card the sender meant, and the bundle exporter writes the bundle's run folder anew from the run's boxes, scores and matches, so it does not carry a `capsule.json`. A version 1 card there is shown as a repro card, through the same summary.

**Reading.** `read_run_capsule` checks the run id with the predictions name rule (400), wants `run.json` in the run folder (404, as the other prediction routes), and then refuses, as an answer and never a server error: a run folder that is a link, a folder between the bundle and its card that is a link, a file that is a link (`lstat`), anything but a regular file, a path that resolves out of its folder, more than 4 MiB (from `lstat`, before it is opened), and a file that was swapped after it was looked at (opened with `O_NOFOLLOW` where the platform has it, and `O_NONBLOCK` so that a FIFO swapped in cannot hold the worker until someone writes to it; the opened file must be a regular file with the device and inode `lstat` saw). The bytes are read once, at most the limit plus one. They must be UTF-8 JSON of one object without `NaN` or `Infinity` (`parse_constant` refuses them: the response could not be written as JSON), nested no more than 64 levels (`MAX_DEPTH`, measured without recursion: since Python 3.12 the JSON reader accepts documents deeper than the interpreter's recursion limit, and the leak scan, which recurses, would then fail with a server error), a repro card of version 1 or 2 (the card check checks only the envelope of a higher version, so such a document is refused before it, with "update coperceive"), accepted by `check_card` (the checker `repro check` and opening a bundle use), and the document of this run: a capsule's `run.run_id` must be the run's, and a version 1 card's id must be the one `version_1_card_id` derives from the run's id, its `created_utc` and its `predictions_sha256`. Only then is the document served, with the sha256 and size of the bytes that were read. The route writes nothing.

**Scores are not compared.** The route calls `check_card` without `predictions` and `run_id`, so the capsule's pooled scores are not compared with the scores built again from the run folder: that reads every scene's `metrics.json` on each open, and the run folder of an opened bundle holds only the frames chosen for the bundle, so the comparison would refuse every sound bundle card. The panel's first line says the scores are the file's own and names `repro check --predictions --run-id`, which compares them.

**The answer.** `state` is `present`, `missing` or `refused`, beside `source` (`run` or `bundle`). A missing file is not an error: the body carries the command that writes one, with the run id quoted for a POSIX shell (`shlex.quote`) and after `--` when it starts with `-`, and `missing_reason` says which command it is. The command follows the exporter's rules, read from the run's `run.json` and whether its job spec exists where planning writes it (`<predictions>/.slurm/<run>.job.json`, looked up, never read): `job_spec` gives `coperceive repro export RUN --capsule --root SCENES --predictions PREDICTIONS --out PREDICTIONS/RUN/capsule.json`; `no_job_spec` adds `--allow-no-job-spec`; `no_provenance` (a run not made by `coperceive model run`, which the exporter refuses a capsule) leaves out `--capsule` and writes the version 1 card to the same file, which the route then serves. For a bundle it is the sender's `bundle export ... --capsule` (`bundle`), or without `--capsule` when the bundle's run has no provenance. A run whose `run.json` cannot be read is refused, since no command can be chosen. `SCENES` and `PREDICTIONS` are words, not the server's own folders, so this route gives the page no absolute path of the server (as the export routes answer with paths relative to the server root).

**The panel.** `RunCapsule` in `web/src/viewer/RunCapsule.tsx` is a `<details>` fold at the end of the Predictions block, for every run but the demo one. It fetches when it is opened and again when the run changes while it is open; an answer for an earlier run or request is dropped. `RunCapsuleView` draws an answer: the origin line with the first 12 digits of the sha256 and the sentence that the scores are the file's own, B6a's sentence on what a capsule holds (for a version 1 card, a sentence chosen by where it was read: a bundle exported without its capsule, or a card in the run folder that holds no job), and `CapsuleSummaryView`, the sections, the rerun sentence and the unknown fields, which `CapsulePanel` now draws through the same component. A refusal and a failed request are `role="alert"` sentences that say so in words ("The capsule cannot be shown.", "Could not read the run's capsule:"), a failed request has **Try again**, and the bar beside them is a second cue only.

## 5. Interfaces

- Python: `CapsuleRequest.allow_no_job_spec`, `.time_limit`, `.gpus`, `.memory`; `repro export --allow-no-job-spec`.
- Rust (`src-tauri/src/repro.rs`): `CAPSULE_TIMEOUT`, `CapsuleCommand { builtin, command }`, `CapsulePreview { text, schema_version }`, `capsule_argv`, `capsule_command`, `capsule_from_cluster`, `parse_capsule`. Tauri commands `capsule_command(profile_id, plan_id, time_limit)` and `preview_capsule(profile_id, plan_id, time_limit, command)` in `main.rs`.
- b6b, Python: `coperceive/repro/run_capsule.py` `read_run_capsule(root, run_id, bundle)`, `bundle_card(open_report, info)`, `make_command(run_id, reason, bundle=False)`, `MissingReason`, `capsule_bytes`, `SERVE_LIMIT`, `MAX_DEPTH`, `CapsuleRouteError`; `version_1_card_id` in `coperceive/repro/export.py` (the former private `_card_id`, now public so the route can check a version 1 card's id); the response model `RunCapsule` (with `missing_reason`) in `coperceive/app/capsule_models.py`; the route `GET /api/predictions/{run_id}/capsule`.
- b6b, TypeScript: `RunCapsuleBody`, `CapsuleLoad`, `capsulePath`, `isRunCapsule`, `capsuleOrigin`, `documentWords`, `missingWords` in `web/src/viewer/runCapsuleData.ts`; `RunCapsule` and `RunCapsuleView` in `RunCapsule.tsx`; `CapsuleSummaryView` in `web/src/desktop/CapsuleSummaryView.tsx`; `PredictionsBlock` gains `token`.
- TypeScript: `capsuleCommand`, `previewCapsule` in `local.ts`; `capsuleSummary`, `capsuleFileName` in `capsule.ts`; `CapsulePanel` (`profileId`, `planId`, `timeLimit`, `serverName`, `onDark`); `JobWatch` gains `serverName` and `timeLimit`.

## 6. Risks

- **Work on the login node.** Hashing a checkpoint reads it once. The limit is 120 seconds; when it passes, the message says to run the same command in a short batch job with `--out` for a larger file (any other failure keeps its own message and points to Test connection). How long a real checkpoint takes on a given cluster is **unverified**.
- **The cluster's coperceive must be 0.2.0 or later.** An older one is detected by argparse's message and named; a newer app against an older cluster cannot show a capsule.
- **The profile's coperceive command must work in a plain SSH shell**, as for `model list --json`. A profile whose coperceive lives only inside a container image has no command on the login node; the capsule then fails with the shell's message (**unverified** on a container profile).
- **The run's files must still be where the plan says.** A moved or cleaned results folder gives the exporter's own refusal.
- **Capsule of an app run cannot run again** (`job` `null`) until the app records its job (part b6c and the app column of the plan parity fixtures).
- **b6b: the leak scan reads the viewing machine.** `check_card` looks for this machine's account, host names and home folder as substrings. A capsule from another site passes, but an account name of two or three letters that happens to occur in a capsule's text would refuse it on that machine only; the same holds for opening a bundle today. Not seen; **unverified** on a real account.
- **b6b: a capsule kept elsewhere is not found.** The viewer looks only at `capsule.json` in the run folder; a capsule saved under another name or folder (the docs' examples wrote `capsule.json` in the working folder) is not shown until it is copied there.
- **Two parts change `capsule_export.py` at once.** Part a3d of item A3 adds `run.loaded_model` there; the two edits touch different lines but must be merged with care.

## 7. Decisions

| Part | Decision |
|---|---|
| b6a | The app runs the cluster's exporter over SSH and keeps its text; no capsule writer in Rust or TypeScript. |
| b6a | A run without a job spec gets a capsule only with `--allow-no-job-spec`, with `job` `null`, listed in `unknown` with `experiment.split.listing_sha256`; a job spec that is there still wins. |
| b6a | Reading the plan runs nothing; the exporter runs once, after the confirmation dialog, and only when the command built again is the one that was shown. |
| b6a | A custom pipeline's run keeps its version 1 card, built on the laptop, with no dialog. |
| b6a | "Export repro card" is replaced by "Show capsule" in Run history; Job watch gets the same panel. The E2E step 5j follows the new name. |
| b6a | The time limit is passed only when it is a Slurm duration, and always in sacct's form, so Run history and Job watch give one run the same capsule, and a custom pipeline's run the same version 1 card (one function for both); the GPU request and memory are not passed (the app does not store what it submitted), so they stay unknown. |
| b6b | The viewer reads one place, `capsule.json` in the run folder, and for the run of an opened bundle the bundle's `repro/card.json`; no search, no second name. |
| b6b | A missing file and a refused file are answers (200 with `state`), not HTTP errors; only a bad run id (400) and an unknown run or no predictions root (404) are, as on the other prediction routes. |
| b6b | Served only after `check_card` accepts it and, for a capsule, its run id is the run's; links anywhere on the way, non-regular files and files over 4 MiB are refused before they are read. |
| b6b | The command for a missing capsule names `SCENES` and `PREDICTIONS` in words, not the server's folders. |
| b6b | The command for a missing capsule is the one the exporter accepts for that run (`missing_reason`): `--allow-no-job-spec` for a model run without its job spec, and for a run without provenance the version 1 card command, since such a run cannot have a capsule. |
| b6b | Only repro card versions 1 and 2 are served; a version 1 card in a run folder must have the id derived from the run's id. |
| b6b | The capsule's scores are not compared with the run folder's; the panel and the docs say so and name `repro check --predictions --run-id`. |
| b6b | Documents nested more than 64 levels are refused before any check, measured without recursion. |
| b6b | One summary: `CapsuleSummaryView` is moved out of `CapsulePanel` and used by both; the viewer imports `capsuleSummary` from the desktop module as the Predictions block already imports `runPlan`. |
