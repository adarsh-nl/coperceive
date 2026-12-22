# v0.2 item A3: experiment builder (app and CLI)

Written on 2026-12-21 against `release/v0.2.0` at `fb530b8`, the commit code is cited from.
This is the plan for the whole item; it lands with the first part and later parts keep it
up to date. Anything neither the code nor a recorded run settles is marked **unverified**.

## What the item is

A person chooses dataset → split → model → checkpoint → fusion method → evaluation preset →
optional faults, may override values of the model's config, sees the exact Slurm job, confirms
it, and gets the results back as a run record. The same thing works from the command line
(`coperceive experiment plan|submit|status|fetch`) and gives the same job script.

## What exists today

- **Job generation on both sides.** `coperceive model run --slurm` renders the job script
  (`coperceive/models/slurm.py` `plan_sbatch`); the app renders its own
  (`src-tauri/src/run_plan.rs`, `job_submit.rs`). ADR 0021 makes the CLI the reference and
  ADR 0018's parity harness fails on any difference that is not listed with a reason.
- **A plan form in the app** (`web/src/desktop/NewEvaluation.tsx`): the model is a free-text
  key (the field starts as a Griffin key), and checkpoint and split are typed paths.
- **The app learns a cluster's models from `coperceive model list --json`**
  (`run_plan.rs` `read_builtin_plugins`), which had no dataset or fusion facts before a3a.
- **Model options**: `--option key=value`, checked against the manifest
  (`coperceive/models/spec.py` `check_options`); the app passes extra options the same way.
- **Scheduler resources**: the job asks for `--gres=gpu:1` and writes a `--constraint` only
  when the manifest has one. Neither side can ask for a GPU type or a constraint for one run.
- **One config override**: `score_threshold`, applied by the OpenCOOD engine to a copy of
  the checkpoint's own config. No general override, no config schema, no diff view.
- **No `experiment` command** (`coperceive/cli.py` `_COMMAND_MODULES`), no status or fetch
  for a model-run job in the CLI, and no confirmation dialog whose default is Cancel.
- **The OpenCOOD plugin** registered one model and its worker carried its own list of model
  keys, so a second model needed a code change.

## Parts

Each part is its own pull request and can merge alone. The new screen stays behind a setting
that is off until the last part turns it on.

| Part | What it adds | Needs |
| --- | --- | --- |
| a3a | The first batch of OpenCOOD models as manifest entries, with dataset, fusion, method and noise facts (`zoo` block); the worker serves whatever the manifest lists; `model list` shows the facts in text and JSON. This document. | nothing |
| a3b | Scheduler resources for one run: GPU type (GRES) and constraint, validated, on the CLI and in the app with parity cases. A guard so the job script does not fail where the shell that runs it has no `module` command. | nothing |
| a3c | One confirm-command dialog (exact command shown, focus starts on Cancel, Escape cancels, keyboard reachable) used by every action that runs something on the cluster, starting with New evaluation's submit. | nothing |
| a3d | `coperceive experiment plan|submit|status|fetch`: an experiment file in the capsule format of item A1 is turned into the same plan `model run --slurm` renders; submit asks for confirmation; status reads the scheduler through the existing adapter; fetch writes the run record. | A1's experiment and run format, a3b |
| a3e | The app's builder: the chooser chain fed by `model list --json` and the dataset index, presets (A2) and faults (A6) as fields, the shared dialog, results fetched into a run record. Turns the setting on. | a3a, a3c, a3d |
| a3f | Config overrides: read the checkpoint's own base config safely, validate each override against it, pass them to the plugin as one option, show a diff against the base in the app and the CLI. | a3d |

## Decisions

- **The CLI renderer stays the reference (ADR 0021).** An experiment is not a third
  renderer. The CLI turns an experiment into `plan_sbatch` inputs; the app turns the same
  experiment into its existing plan request. New parity cases cover what an experiment adds
  (resources, overrides, preset, faults).
- **One manifest entry per shipped checkpoint family**, in the ship order of
  `docs/design/opencood-zoo.md`: first #20, #21, #10, #7, #9 after the already shipped #1.
  One generic entry would give a chooser nothing to list; a user's own model belongs to A7.
- **Zoo facts are statements, not checks.** The `zoo` block says what a model is so it can
  be listed and filtered. The checkpoint a run loads stays the authority. The plugin does
  not refuse an archive that disagrees with the key it was run under: today a user's own
  checkpoint of an unregistered architecture runs under an existing key, and refusing it
  before A7 gives it an entry would take that away. What was loaded shows in the run's
  `plugin.log` (the loaded config's `model.core_method` and fusion class); `run.json` has
  the key, options, archive MD5 and noise record, not the loaded model's name (see Risks).
- **A plugin with several models needs `--model`** (the plugin spec's existing rule). A
  default key was left out: it would silently label a run with the first model's name.
- **Member hints are option defaults.** Where one archive holds two models, the entry sets
  defaults for the two existing options that name the config and weights inside the archive.
  No new mechanism, and the user can still override or clear them.
- **Evaluation noise follows the decided option B** of the zoo note: runs are noise-free and
  say so. A zoo entry states `eval_noise` and what the checkpoint's config says about
  training noise, in the shape `run.json` uses.
- **Scheduler resources belong to the experiment, not to the public manifest.** A GPU type
  or feature name is a site's own; writing one into a shipped manifest would make the job
  invalid elsewhere. a3b adds the two fields with the manifest's existing constraint grammar.
- **Config overrides are validated against the checkpoint's own config** (a3f), because no
  schema of an OpenCOOD config exists: the key must exist in the base config, the value's
  type must match the base value's, and a deny-list refuses keys that name code (the model,
  dataset, pre- and post-processor classes, and the parser function). The overrides travel
  as one plugin option holding canonical JSON, are applied where `score_threshold` is applied
  today, and are recorded in the run. The diff shown is base value against override.
- **Every cluster action is confirmed** in the shared dialog (a3c) or, on the CLI, by a
  prompt on a terminal and an explicit flag elsewhere (a3d). Nothing is submitted by `plan`.

## Formats

- **`model list --json`** (format version 1, keys only added): a model with a `zoo` block has
  `zoo: {title, dataset, fusion, method, modalities, eval_noise, trained_with_noise}`
  (`docs/spec/model-plugin.md`, CLI section). The chooser filters on `dataset` (the built-in
  adapter name, as prepared scenes are indexed) and `fusion`. Keys are written sorted, so the
  order of the models carries no meaning: the chooser groups by dataset and sorts by title.
- **Experiment and run** are the capsule format of item A1; A3 adds no format of its own.
  A3 fills the experiment's model, checkpoint, options, preset, faults and resources.
- **Overrides** (a3f): one option value, canonical JSON (sorted keys, no spaces), so the
  cache key and the parity comparison are stable.

## a3a in detail

- `coperceive/models/spec.py`: optional `zoo` block per model, every key required once
  present. `coperceive model list`: model rows under each plugin; `--json` gains `zoo`.
- `plugins/opencood/.../model.yaml`: six entries sharing inputs, resources and options
  through YAML anchors. The attentive-fusion entry carries member hints.
- `plugins/opencood/.../worker.py`: `hello.models` is read from the `model.yaml` beside the
  worker (PyYAML, imported only for this); if it cannot be read the worker serves the one
  key it was started for and says why. The engine's `loaded:` log line gains `model=`.
- `coperceive/models/slurm.py`: the "only one checkpoint is staged" refusal now looks at the
  models the job would start, not at every model of the manifest.

## Risks

- **No run of a registered model is recorded in this repository.** Strict loading of the
  weights is recorded; a forward pass is not, and for the five OPV2V models none has been
  attempted. A first run can fail in its forward pass (a model that reads a field the plugin
  does not send) or on the number of agents (two configs reportedly lack `train_params.max_cav`).
  The attentive-fusion entry's config member path is inferred from the weights path.
- **A run record carries the model key, not the loaded model's name.** A run under the wrong
  key shows only in `plugin.log`. a3d is the place to close this: the plugin reports the
  name beside its noise record and fetch writes it into the run record.
- **The manifest hash is of the whole file.** `provenance.manifest_sha256` hashes the file's
  bytes, so an edit of any entry (a corrected member hint, the next batch) makes a resume of
  every OpenCOOD run need `--force` and ends cache reuse in those runs, not only the edited
  model's. a3d must not turn that into a refusal to rerun: `experiment submit` always starts
  a new run directory, and where it compares a plan with an old run it compares the chosen
  model's resolved entry (after anchors, with the manifest's environment and commands) and
  reports a file-hash difference as a note. A1's capsule holds the hash (its experiment's
  `model.manifest_sha256`); whether A1's rerun, not written yet, refuses on it is **unverified**.
- **A site's OpenCOOD environment may need a particular GPU generation** (until a3b, passed
  on the `sbatch` command line) **and, on an old torch, the pickle opt-in**; the builder
  must show that option in the confirmation and never set it silently.
- **Reading many scenes to plan a job is slow on a login node**; `experiment plan` should
  take scene ids, and the app plans against the index.
- **The app's job runs in place and the CLI's stages into scratch** (ADR 0021's listed
  differences); "the same command" means the same parsed `model run` arguments and header.

## Real verification

In general terms; job ids, dates, hardware and measured values go into the pull requests.

1. a3a: a strict-load check of each new entry through the plugin (configure only), comparing
   the logged model name and fusion class with its `zoo` block; then one small end-to-end
   evaluation of one new entry. In-domain that needs OPV2V test scenes prepared in the job's
   scratch first; a path check may use prepared V2XSet scenes and is not a benchmark number.
2. a3d: plan, submit, status and fetch of the registered V2XSet LiDAR model on a two-scene
   subset of prepared test scenes, on one GPU, scored in the same job. It is the item's first
   real target: prepared scenes for it exist and A1's smoke runs used the same model and subset.
3. a3e: the same experiment through the app's code path (the test-mode controller or the
   CLI on the same request), compared with the CLI's script by the parity harness. A submit
   from the desktop app on a Mac stays **unverified** here, with steps for the maintainer.
4. a3f: one override (for example the score threshold through the general mechanism) on the
   same subset, with the diff shown and the changed value visible in the run record.
