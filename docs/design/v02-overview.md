# Coperceive v0.2: mission overview

Engineering overview for the v0.2 work on `release/v0.2.0`, shipped in A1's first PR. It is not user documentation (`docs/design/`
is excluded from the MkDocs build, `mkdocs.yml:40`). Each item has its own design doc, `docs/design/v02-<id>-<topic>.md`.

- **Citations** are `path:line` at base `fb530b8` (symbol or fact on that line); later commits move lines. `coperceive/repro/schema.py` is cited by symbol.
- **Item ids** (A1 to A10, B1 to B10, B12, F4 to F10) are the ones in the v0.2 mission brief; idea 11 is out of scope.
- **`D-nn`** is an entry in the mission's decision log, repeated under "Decisions made" in the PR that applies it. **Unverified**
  means read from code or notes but not run or measured. **Planned** means not decided yet; PR part counts are estimates.

## 1. The items

### 1.1 What each item builds on

| Id | Builds on (`path:line` at `fb530b8`: symbol or fact) |
|---|---|
| A1 | `coperceive/repro/export.py:49` `export_card`; `coperceive/repro/schema.py` `validate_card` (envelope); `coperceive/models/slurm.py:484` `plan_sbatch` |
| A2 | `coperceive/evaluation/config.py:32` `PROTOCOLS`; `coperceive/evaluation/scoring.py:73` config hash; `coperceive/evaluation/commands.py:424` refusal |
| A3 | `coperceive/models/slurm.py:484` `plan_sbatch`; `src-tauri/src/job_submit.rs:919` `submit_saved_plan`; `tests/test_plan_parity.py:373` parity test |
| A4 | `coperceive/models/spec.py:162` `Commands` (batch and live only); `web/src/desktop/JobWatch.tsx:70` job polling |
| A5 | `coperceive/robustness/sweep.py:399` `emit_slurm` (one script per cell, no submit); `src-tauri/src/dataset_jobs.rs:350` `--array` renderer |
| A6 | `coperceive/robustness/spec.py:35` `PerturbationSpec`; `coperceive/robustness/apply.py:103` `decide`; `coperceive/models/inputs.py:170` `build_frame` |
| A7 | `coperceive/models/registry.py:44` `resolve_manifest`; `coperceive/models/runner.py:84` `PYTHONPATH`; `src-tauri/src/run_plan.rs:2872` clone guard |
| A8 | `coperceive/models/protocol.py:147` `Result.artifacts`; `web/src/viewer/predictionLayer.ts:192` builder; `web/src/viewer/frustumImages.ts:27` plane |
| A9 | `coperceive/models/commands.py:129` `--agents`; `coperceive/evaluation/evaluate.py:88` `SOURCE_FUSED`; `web/src/viewer/inspect.ts:36` `toPick` |
| A10 | `coperceive/models/protocol.py:147` `Result.artifacts`; `docs/design/opencood-zoo.md:106` checkpoint pair with and without compression |
| B1 | `web/src/viewer/controls.tsx:230` `Slider`; `web/src/viewer/predictions.tsx:185` perturbation line; `coperceive/robustness/sweep.py:363` `run_sweep` |
| B2 | `coperceive/evaluation/failures.py:194` `mine_failures`; `coperceive/evaluation/commands.py:455` `_failures`; `coperceive/app/server.py:674` route |
| B3 | `coperceive/assoc.py:132` `associate`; `coperceive/validate.py:709` `_agreement`; `coperceive/seen_by.py:36` `_POLICY` |
| B4 | `coperceive/store.py:130` writes `annotations.parquet`; `coperceive/adapters/ingest.py:203` re-prepare `rmtree`; `src-tauri/src/main.rs:1689` Undo |
| B5 | `coperceive/evalview.py:108` `frame_rows`; `coperceive/evaluation/breakdown.py:61` `build_compare`; `coperceive/paper_export.py:380` `comparison_tex` |
| B6 | `web/src/desktop/RunHistory.tsx:392` re-run button; `src-tauri/src/repro.rs:41` `card_from_profile`; `coperceive/paper_export.py:1029` `_repro_ids` |
| B7 | `coperceive/store.py:383` point index `nbytes`; `web/src/viewer/telemetry.ts:37` `sparkPaths` |
| B8 | `coperceive/query.py:47` `query_time`; `web/src/desktop/LibraryScreen.tsx:608` substring filter; `coperceive/cluster_datasets.py:47` `INDEX_SCHEMA` |
| B9 | `coperceive/validate.py:63` `Distribution`; `coperceive/validate.py:142` `validate_root`; `coperceive/cluster_datasets.py:1145` per-scene counts |
| B10 | `docs/adr/0011-live-model-plugin.md:150` live session over SSE (designed, not built); `coperceive/viewdata.py:128` fixed `times_us` list |
| B12 | `coperceive/repro/schema.py` `validate_card`; `.github/workflows/pages.yml:80` deploy condition; `tests/test_landing_page.py:321` site browser test |
| F4 | `src-tauri/src/cluster_datasets.rs:398` `update_command`; `src-tauri/src/ssh.rs:78` `shell_quote`; `docs/guides/cluster.md:60` the documented command |
| F5 | `src-tauri/src/main.rs:2937` `validate_scene`; `coperceive/validate.py:440` `_scene_report` |
| F6 | `web/src/viewer/viewGoals.ts:16` `PoseLog`; `web/src/viewer/telemetry.ts:37` `sparkPaths` (unsigned only); `coperceive/se3.py:125` `from_rpy_deg` |
| F7 | `web/src/viewer/agentPalette.ts:26` `AGENT_PALETTE`; `coperceive/plot.py:218` `color_by`; `coperceive/cli.py:450` `--color` |
| F8 | `web/src/viewer/Viewer.tsx:2687` the one `Raycaster`; `web/src/viewer/inspect.ts:62` `distance`; `web/src/viewer/inspect.ts:115` `followPick` |
| F9 | `web/src/viewer/Viewer.tsx:1190` `hashScene`; `src-tauri/src/main.rs:1050` `present_main_window`; `src-tauri/Cargo.toml:23` Tauri plugins in use |
| F10 | `web/src/desktop/JobWatch.tsx:70` `POLL_MS`; `web/src/desktop/hpc/DatasetView.tsx:701` prepare poll; `web/src/desktop/settingsDefaults.ts:20` defaults |

### 1.2 Done, remaining and planned PR parts

| Id | Already done | Remains | Parts |
|---|---|---|---|
| A1 | card v1: schema, validator, export, scrub, leak check | capsule (card v2), job spec, fingerprints, `repro rerun`, scrub fixes | 3 |
| A2 | `protocol` default or legacy; config hash; mixed protocols refused | preset registry with sources, preset warning, app chooser, mAP-gap findings | 3 |
| A3 | model-run job in CLI and app with parity; submit bound to the preview | `experiment` CLI, chooser, overrides with diff, confirm dialog, GPU class | 5 |
| A4 | nothing for training; job watch and log tail exist | train command around the user's OpenCOOD, curve file, checkpoints, resume, app screen | 4 |
| A5 | grid model, 64-cell cap, per-cell scripts; arrays only for prepare jobs; with part a5a the sweep as one job array from the CLI (task map, limits first, `--submit`, `robustness status` per cell) | grid on experiments (a5b); the app's array renderer with parity, confirm dialog, task status and matrix (a5c); the real 2 × 2 write-up (a5d) | 4 |
| A6 | seeded latency, loss, pose noise, dropout on inputs | spec v2: per agent, offsets, calibration drift, sensor dropout; plugin delay, ego rule | 3 |
| A7 | `--manifest`, `--plugin-python`, registered pipelines, strict weights | register URL and commit, safe clone, plugin package seam, dialog | 3 |
| A8 | artefact list in the protocol, used by feature capture from A8a on | forward hooks in the plugin, capped format, run-linked storage, routes, overlay | 3 |
| A9 | `--agents` can drop an agent, unrecorded | one run per dropped or perturbed agent, box deltas, per-agent metrics, information measure | 2 to 3 |
| A10 | with part a10a, measured feature bytes per agent and frame and a bit width at the transmission point (`transmit_bits` of the OpenCOOD plugin); with part a10b, accuracy against bytes per frame across runs (`coperceive eval budget`), different training runs never joined | the app's screen (b7b) | 2 |
| B1 | fault spec, CLI sweep, one text line in the viewer | studio panel, server-applied preview, cluster recompute, to-sweep, repair hook | 4 |
| B2 | frame ranking with rule tags, CLI, schema | run-wide cause groups, two-run frame delta, routes, viewer lists, export | 2 |
| B3 | same-time pairing, per-scene agreement distributions, "Seen by" mode | per-object records, timing mismatch, score, CLI, route, overlay | 2 |
| B4 | nothing: no edit mode, patch format or native writer | patch file, routes, edit mode with undo, propagation, review queue, exporters | 7 |
| B5 | two-run overlay with box status; CLI breakdowns by range and occlusion | compare route and panel, difference filter, split view, figure | 2 to 3 |
| B6 | Run history: export card, re-run with a tick box; bundles embed the card | capsule on every run, rerun through A3's dialog, paper table with links | 4 |
| B7 | stored LiDAR sweep sizes (storage size, not wire size) | per-agent payload sizes, accuracy against measured bytes, charts, export | 2 |
| B8 | time lookups; Library substring filter; raw-tree index | scene index, query language, CLI, Library search, optional local LLM client | 3 |
| B9 | validate distributions: timing, speed, agreement, coverage | class, range, size and agent-count distributions; dataset compare; HTML report | 2 |
| B10 | nothing ROS-related | converter of recorded bags to schema 1 (poses and point clouds first; images and detections as part b10a2), live provider and routes, growing timeline, docs and verification | 5 |
| B12 | card validator; static site with a Pages build | capsule checks, grouping by preset hash, static page, seed policy | 2 |
| F4 | probe, exact update command, banner with Copy, streaming limits, cancel | Update button via A3's dialog, read-only pre-check, CLI command, parity | 2 |
| F5 | one-scene check from the Library, reduced to a boolean | progress and cancel, stored full report, findings with "Go to", Save report | 2 |
| F6 | `PoseLog` filled per fetched frame | series accessor, SE3 to Euler in TypeScript, signed charts, panel | 1 to 2 |
| F7 | viewer palette; exports colour by agent type or class | colour by agent in exports, palette single source, "type" byte-identical | 1 |
| F8 | box picking with one raycaster; a distance helper | measure mode, point picking within the frame budget, Tab cycle, Escape order | 1 |
| F9 | the URL hash carries only the scene and the run | strict parser, link builder, shared vectors, viewer parameters, deep-link plugin | 2 |
| F10 | front-end job polling, in-app toast, settings system | off-by-default setting, notification plugin, dedupe, click-through (unverified) | 1 |

Notes that change a row's meaning:

- **A6, B1:** faults reach only plugins that read the frame's poses and sweeps. The Griffin worker answers from its own index, so a
  fault spec does nothing there today; A6 makes such a run refuse (D-22). Every shipped manifest asks for a GPU: B1 recomputes by job.
- **A9:** the evaluator treats only the source named `fused` as the cooperative output, so leave-one-out is one run per dropped agent.
- **A9, B2:** "adding agent k made it worse" needs with-and-without run pairs from A9; B2 ships a generic two-run frame delta first.
- **B5, B2:** occlusion splits are meaningful only where boxes carry visibility, which today is Griffin alone.
- **B8:** `coperceive/query.py` is the time-lookup module, so the query language is a new module that uses it (D-28).

## 2. Shared data model

Existing formats keep their names and version fields. New documents in the repro family use `schema` + `schema_version`; a reader
checks the versions it knows strictly and treats a higher one as an envelope. Additive run facts go into `run.json` `provenance`.

| Entity | Format name and version field | Where it lives | State |
|---|---|---|---|
| Experiment | block of the capsule schema (`schema_version` 2), one schema file with `$defs` (D-14) | planned: user's machine; beside the job spec | new, A1 |
| Run | `run.json`: `coperceive-predictions`, `format_version` 1 (`coperceive/evaluation/predictions.py:29`) | cluster results area; predictions root | exists |
| Job spec | JSON: resolved bindings, a pinned time limit (D-15) | CLI: beside the script in `<out>/.slurm/`; app: in the run's output folder, `<results>/runs/<plan id>/.slurm/`, written as the job is submitted (B6) | new, A1 |
| Capsule | `coperceive-repro-card`, `schema_version` 2; the v1 file stays frozen (D-14) | a user-kept file; a bundle; planned: the run folder | new, A1 |
| Predictions | `boxes.parquet` (Arrow schema, no version field) inside a run | run folder under the predictions root | exists |
| Metrics, scene | `metrics.json`: `coperceive-eval`, `format_version` 1 (`coperceive/evaluation/evaluate.py:78`) | run folder, per scene | exists |
| Metrics, run | `evaluation.json`: `coperceive-evaluation`, `format_version` 1 (`coperceive/evaluation/scoring.py:31`) | run folder | exists |
| Preset | sibling `preset` object {id, hash} beside `config`, optional keys at version 1 (D-20) | in both metrics files | new, A2 |
| Faults | `PerturbationSpec`, no version today; a version is written only for v2 features (D-22) | run folder and `provenance` | A6 extends |
| Sweep | `sweep.json`: `coperceive-robustness-sweep`, `format_version` 1 (`coperceive/robustness/sweep.py:57`) | the sweep's output folder | exists |
| Annotations | ground truth: `annotations.parquet`, scene `schema_version` 1, read-only | inside the scene store | exists |
| Annotation edits | versioned patch file; name and version field fixed in B4's design doc (D-29) | sidecar root `annotation-patches/<scene_id>/` | new, B4 |
| Environment | `environment.json`: `coperceive-environment`, `schema_version` 1 (`coperceive/repro/environment.py:21`) | run folder | exists |
| Saved plan | `coperceive-run-plan-1`, version in the name (`src-tauri/src/run_plan.rs:27`) | cluster results area, `plans/` | exists |

- **Capsule content (D-14):** no URL-like or absolute-path strings; repositories are structured references. This keeps the leak scan of
  v0.1.x readers passing on the envelope. A capsule holds spec, environment, fingerprints and results, never data or weights.
- **Never copied into a capsule as they stand:** node name, checkpoint path, interpreter path and path-valued options in `provenance`.
- **Closed schemas:** `failures.json` (`coperceive-failures` v1) and the compare document (`coperceive-compare` v1) refuse unknown
  keys. B2's cause groups are therefore format version 2 of `failures.json`, written only when `eval failures` is run with
  `--group-by`, `--list` or `--against`; version 1 and the default output are unchanged and the readers accept both (reasons in
  `v02-b2-failure-miner.md`). Formats of A8 to A10 sidecars are fixed in those items' design docs.
- **Sidecar roots:** predictions and patches sit beside the scenes, because re-preparing a scene removes its folder. Evaluation
  stays unpatched in v0.2 (D-29). Where A8 to A10 sidecars live is planned as the run folder.

| Key | Form today | v0.2 use |
|---|---|---|
| Run id | directory-safe name (`coperceive/evaluation/predictions.py:64`); `[A-Za-z0-9._-]+` in job scripts | names the run folder; a rerun gets a new one |
| Plan id | `plan-<digits>-<hex>`, app only (`src-tauri/src/run_plan.rs:3186`) | for an app run the plan id is the run id |
| Scheduler job id | digits; `provenance.slurm_job_id` (`coperceive/models/batch.py:281`) | in the capsule's job block; one run can have several |
| Card id | `card-<12 hex>` over run id, export time and a hash (`coperceive/repro/export.py:898`): changes per export | v2 ids are content-derived (D-18) |
| Experiment id | none | content-derived (D-18); form fixed in A1's design doc |
| Sweep cell id | `<run-id>-<10 hex>` (`coperceive/robustness/sweep.py:442`); hashes absolute paths | planned: A5 grid cells point at experiment ids |
| Preset id and hash | none | a mixed-preset comparison warns (A2); the leaderboard ranks only within one preset hash (B12) |

"Same job command" (D-15): the CLI renderer is the reference (ADR 0021). With the same bindings and run id a rerun renders a
byte-identical script; by default a rerun gets a new run id and only run-id tokens differ. Missing bindings and fingerprint
mismatches refuse unless explicitly overridden, and the override is recorded (D-16).

## 3. OpenCOOD

**Licences (D-30), read from each `LICENSE` file at the pinned commit in the checkouts on the cluster:**

- OpenCOOD `31ba160` and CoSDH `b270b69`: the UCLA Mobility Lab "Academic Software License". Academic use only, no transfer. The
  plugin manifest says the same (`plugins/opencood/coperceive_opencood_model/model.yaml:15`).
- v2x-vit `f0e6c13`: `LICENSE` is MIT, although `setup.py` has a non-commercial header. It is A7's external codebase (D-27); CoSDH is not used.
- No code from the three is copied into this repository, tests and fixtures included; OpenCOOD and v2x-vit are called in the user's own installation.
- Checkpoint archives, OPV2V and V2XSet: licence unknown (`docs/design/opencood-zoo.md:125`). No checkpoint bytes, configs, frames,
  feature dumps or figures from them enter the repository or a PR.
- `THIRD_PARTY_NOTICES.md` has no entry for these projects, and `docs/datasets/opencood.md:29` calls the OpenCOOD code MIT. That
  line is corrected in the first PR that touches the page (D-30).

**Checkpoints:**

- 24 weights files were classified by strict-load job 858174; 15 load strictly at OpenCOOD `31ba160` (`docs/design/opencood-zoo.md:20`).
- Only one model key is registered: `cobevt-lidar-v2xset` (`plugins/opencood/coperceive_opencood_model/model.yaml:35`). The plugin
  reads `.zip` archives only (`plugins/opencood/coperceive_opencood_model/opencood_checkpoint.py:110`).
- The decided first batch (`docs/design/opencood-zoo.md:89`) is not in the manifest, and its checkpoints were trained on OPV2V.
- **First verification target (D-24):** the registered CoBEVT LiDAR V2XSet checkpoint on a two-scene subset of prepared test scenes.

**GPU environment:** torch 1.12.1+cu113, spconv-cu113 2.3.6 (`docs/design/opencood-zoo.md:5`), OpenCOOD `31ba160`
(`docs/design/opencood-zoo.md:6`). The environment on the cluster is Python 3.7 (from the audit, not in the zoo doc).

- That torch build has no kernels for `sm_89` GPUs (`scripts/hpc/zoo_strict_load.sbatch:16`), so jobs need Ampere-class GPUs.
- torch is older than 2.6.0, so every weights load needs `trust_checkpoint_pickle=true`
  (`plugins/opencood/coperceive_opencood_model/opencood_engine.py:345`). Weights still load strictly.
- The job emitter writes a plain one-GPU request (`coperceive/models/slurm.py:591`) and the manifest names no GPU class. A3 adds a
  validated experiment-level resource override on both the app and CLI sides; no site names go into the public manifest (D-06).

**Install and call (the boundary is the user's own installation, reached through the plugin worker):**

- The plugin is its own package and registers the entry point `coperceive.models` (`plugins/opencood/pyproject.toml:14`).
- The user builds an OpenCOOD environment once (`docs/models/opencood.md:137`). The parent starts the worker in that interpreter as
  a subprocess, with only the plugin folder on `PYTHONPATH` (`coperceive/models/runner.py:84`), and talks JSON lines to it.
- The worker imports `opencood` from that environment (`plugins/opencood/coperceive_opencood_model/opencood_engine.py:469`).
- Call: `coperceive model run opencood --scenes <dir> --out <dir> --run-id <id> --option checkpoint=<archive.zip>` with
  `--option trust_checkpoint_pickle=true` in this environment. `--slurm` writes the job script (a scratch template is required);
  `--slurm --submit` also submits it. Add `--plugin-python <interpreter>` when the environment is not named `opencood`.
- Faults are applied by the parent to the frames it sends. The worker still sends `time_delay` 0.0
  (`plugins/opencood/coperceive_opencood_model/opencood_batch.py:198`) and reports `eval_noise` "none"
  (`plugins/opencood/coperceive_opencood_model/worker.py:284`); A6 changes both. Zoo decision B (noise-free by default) stays.

**State before this mission:** no Coperceive OpenCOOD plugin run had completed on the cluster. Earlier attempts failed before producing boxes. Every AP,
forward pass, feature shape, timing and memory figure for these models was unmeasured, and the manifest's timings are estimates. The first smoke pair of this
mission is the first measurement; its result is in A1's PR body (D-17). Determinism across different GPU models is still unmeasured.

## 4. GPU use

- One GPU per job, at most 8 CPUs and 64 GB memory; at most 8 hours for training and verification runs and 2 hours for evaluation
  and smoke runs. All of these are set explicitly on every job.
- At most two GPU jobs queued or running at once, preferably one. The per-user job limit is shared with other sessions.
- A smoke run (a few samples) passes before any long run. No interactive GPU shells. A job with no log progress for 20 minutes is
  cancelled, and after every round the queue is checked and recorded.
- OpenCOOD jobs ask for an Ampere-class GPU. Until A3 lands the class is passed at submission, never by editing a script (D-06).
- A job array counts one job per task: the real 2 × 2 grid of A5 runs as two 2-task arrays, one after the other (D-26).
- Bulk outputs stay in per-job scratch; only small results (metrics, run records, capsules, logs) are kept (D-04).
- A maintenance day covers the compute nodes from 5 January 2027, 08:00, for 24 hours. Nothing is planned across it.

## 5. Order of work

The brief's order, with the recorded changes in bold:

1. This overview, then **A1**. **A smoke run of the first verification target runs alongside**, because A1's rerun tolerance is
   stated from the first measured pair (D-17). A2's and F6's first parts start in the same round: they do not depend on A1.
2. **A2**, then **A6**, then **A3**. F6, F7 and F8 fill gaps. **Before A3's chooser: a small "zoo first-batch entries" PR and an OPV2V
   ingest inside job scratch (D-24)**, because the first batch is not in the manifest and prepared OPV2V test scenes are missing.
3. **The "open viewer at scene, time, run and output" action as its own small PR (D-07)**, then B2, B5, B6; then A4, A5 and B1.
4. A8, A9, A10, then B7.
5. B3, then B4 (split into about seven parts).
6. B8, B9, A7, F4, F5, F9, F10.
7. B10 and B12 last.

Shared pieces have one owner each (D-07), so nothing is built twice:

| Shared piece | Owner | Reused by |
|---|---|---|
| Confirm-command dialog, default focus on Cancel, exact command shown | A3 | A4, A5, A7, B1, B6, F4 |
| "Open viewer at scene, time, run and output" action | its own PR before B2 | B3, B5, B8, F5, F9, F10 |
| Hand-drawn SVG chart module | F6 (first user) | A4, A5, B7, B9 |
| Palette single source | F7 | B5 |

Consequences: F4's UI part waits for A3's dialog; B2 and B5 app parts go one after the other (both edit the viewer); B1's last part needs A3 and A5; B6 needs
A1 and A3; B12 needs A1 and A2. B2 and B5 need two evaluated runs on the same scenes under one protocol. Evaluated Griffin runs exist on the cluster and need
a re-evaluation job; for OpenCOOD the first pair that differs is A6's clean and faulted runs (A1's run and rerun are expected to be identical).

## 6. Rules for every PR

- **Size (D-08):** about 1,500 hand-written non-test lines at most, docs and design docs included. Generated files (OpenAPI, the
  typed schema, the CLI reference, locks) and tests with fixtures are reported separately; Rust inline test lines are stated by hand.
- **No workflow edits (D-09):** nothing under `.github/workflows/` changes. A need for one is named in the PR body.
- **Browser tests (D-09):** viewer tests go into the three files CI's e2e job runs (`.github/workflows/ci.yml:271`); site tests into
  `tests/test_landing_page.py` (`.github/workflows/ci.yml:319`). Desktop-screen browser tests are job-only proof: "not run in CI".
- **Pre-push hook (D-10):** the hook is not active in the mission clone and git config is not changed, so the push job runs
  `scripts/hooks/pre-push` explicitly and stops on failure.
- **No new Python runtime dependency (D-11):** `jsonschema` stays test-only (`tests/test_bundle_decisions.py:294`); every new schema
  gets the hand-written validator. The desktop app's hash-pinned requirement locks are not regenerated.
- **ADR numbers (D-12):** 0024 capsule and job spec (A1), 0025 evaluation presets (A2), 0026 fault spec v2 and plugin contract (A6),
  0027 repair extension point (B1). New ADRs start as `proposed`; the base is re-checked before each push; accepted ADRs are not edited.
- **Parity:** every operation that builds a cluster command exists in the app and the CLI, with a case in the ADR 0018 harness.
  Anything the app runs on a cluster goes through the confirm dialog.
- **Identifiers:** the CI guard reads `docs/` including this folder (`scripts/ci/check_identifiers.sh:19`) but not `tests/`, and
  it knows few patterns. Each diff and PR body is also checked by hand for node names, cluster paths and account names.
- **Data and tests:** fixtures are synthetic; real-run numbers appear only in PR bodies, labelled measured; tests use fake schedulers.
- **Feature flags:** a large feature may land behind an off setting; its last part turns it on. The ROS 2 bridge stays opt-in.

## 7. Hard-stop candidates and missing resources

None of these stops the mission; each limits what one item can verify on real data.

- **DAIR-V2X-C** has no raw data on the cluster, and downloading is not allowed. Its parts of B3, B4 and B9 stay unverified on real
  data. V2X-Real has an adapter but no data was found. V2V4Real has only its test split extracted.
- **OPV2V** test scenes are mostly not prepared, so every OPV2V-trained checkpoint needs an ingest step first (D-24).
- **Compression (A10):** no checkpoint offers one model at several ratios. Existing pairs are different training runs and are
  labelled so; a true sweep stays unverified unless A4 trains more models.
- **ROS 2 (B10):** no ROS 2 system is known on the cluster (unverified). Live use stays unverified; tests use synthetic messages.
- **Local LLM (B8):** no local model weights are known on the cluster (unverified) and none may be downloaded. Tests use a fake
  loopback endpoint; live use stays unverified.
- **Leaderboard (B12):** the live GitHub Pages site cannot be checked from a release branch, because deploys run only from `main`
  or a manual dispatch (`.github/workflows/pages.yml:80`). The built site is checked in a job. Seeding with capsules from datasets
  whose licence is unknown needs a recorded decision in B12's PR; a synthetic example is the fallback.
- **Paper figures (B5):** the exporter refuses OPV2V, V2XSet and V2V4Real scenes (`coperceive/paper_export.py:46`), so the two-run
  figure is verified on fixtures and opted-in data only. No real-scene screenshot goes into a PR.
- **Desktop behaviour (F6, F8, F9, F10):** no desktop session on the cluster, so it rests on CI and the maintainer's Mac check. Whether
  a notification click is reported (F10) and whether a link reaches a running app without a further plugin (F9) are unverified.
- **F7:** whether figure bytes are reproducible base against base is unverified. **F5:** the validator has no sensor-level check, so
  the spec's "missing sensor" fixture has no finding to expect. A scene that cannot be read is still reported, as a hard failure.
- **A7:** a C compiler on compute nodes and their access to the code forge are unverified; A7's design doc decides where the clone runs.
- **Browser tests on the cluster** need a cached browser build that matches the locked Playwright version; otherwise CI is the proof.
