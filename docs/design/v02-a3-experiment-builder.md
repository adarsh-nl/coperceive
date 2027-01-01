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

Each part is its own pull request and can merge alone. The new screen stayed behind a setting
that was off until a3g, which removed the setting.

| Part | What it adds | Needs |
| --- | --- | --- |
| a3a | The first batch of OpenCOOD models as manifest entries, with dataset, fusion, method and noise facts (`zoo` block); the worker serves whatever the manifest lists; `model list` shows the facts in text and JSON. This document. | nothing |
| a3b | Scheduler resources for one run: GPU type (GRES) and constraint, validated, on the CLI and in the app with parity cases. A guard so the job script does not fail where the shell that runs it has no `module` command. | nothing |
| a3c | One confirm-command dialog (exact command shown, focus starts on Cancel, Escape cancels, keyboard reachable) used by every action that runs something on the cluster, starting with New evaluation's submit. | nothing |
| a3d | `coperceive experiment plan|submit|status|fetch`: an experiment file in the capsule format of item A1 is turned into the same plan `model run --slurm` renders; submit asks for confirmation; status reads the scheduler through the existing adapter; fetch writes the run record. Done: see "a3d in detail". | A1's experiment and run format, a3b |
| a3e | The app's side of an experiment, without a screen: an experiment (or a capsule) and its bindings mapped onto the plan request New evaluation sends (`src-tauri/src/experiment_plan.rs`), the scene selection, fault spec text and named protocol in the app's plans, parity cases for experiment-derived plans, and the setting, off. Done: see "a3e in detail". | a3a, a3c, a3d |
| a3e2 | The builder's screen: the chooser data (the zoo models of the cluster's model list grouped by the dataset they were trained on, the prepared scenes of one of the scene indexes the HPC dataset view keeps for a server; not the Library's scene search index) and the chooser chain on it (dataset, split, model, checkpoint, preset, faults), the plan's notes and the shared dialog before submit, results fetched into a run record. Done: see "a3e2 in detail". | a3e |
| a3f | Config overrides, plugin and CLI side: the plugin reads the checkpoint's own base config safely, checks each override against it and applies it; one canonical-JSON option on `model run` and from an experiment's `config.overrides`, unchanged in both renderers' job line (a parity case and its rerun entry), in `run.json` and the cache key; `coperceive model overrides` and `experiment plan` print the diff against the base config before a job is written. Done: see "a3f in detail". | a3d |
| a3f2 | Config overrides in the app: the form that edits them, the CLI's check run on the cluster from its own dialog, and its diff in the job's confirmation; the app's mapping takes an experiment with overrides only with a passed check of exactly that run, with a parity case. Done: see "a3f2 in detail". | a3e2, a3f |
| a3f3 | An experiment file (or a capsule) opened in the builder fills the overrides form and states the config they were written for (`config.base_sha256`), which the app holds against the check; the scratch check on the login node looks at the part of the path that is known there. Done: see "a3f3 in detail". | a3f2 |
| a3g | The screen is there for everybody and its setting is gone, with every refusal that existed only because of it. Done: see "a3g in detail". | a3e2, a3f2 |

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
  as one plugin option holding canonical JSON and are recorded in the run. The diff shown is
  base value against override. a3f sets them before the config's parser runs, not where
  `score_threshold` is applied (after it): see "a3f in detail".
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
  cache key and the parity comparison are stable. The rows are a capsule experiment's
  `config.overrides`, sorted by path, with non-ASCII letters written as themselves; the text
  fits one job spec option value (no backslash, so no double quote in a text value; at most
  2048 characters). Because the text is sorted by path and refuses a path given twice or one
  inside another, the order of a capsule's `config.overrides` rows carries no meaning. The
  version 2 capsule schema still describes them as "in the order they are applied"; that
  description is left for a revision of the schema file, which this part does not change.

## a3a in detail

- `coperceive/models/spec.py`: optional `zoo` block per model, every key required once
  present. `coperceive model list`: model rows under each plugin; `--json` gains `zoo`.
- `plugins/opencood/.../model.yaml`: six entries (more since) sharing inputs, resources and options
  through YAML anchors. The attentive-fusion entry carries member hints.
- `plugins/opencood/.../worker.py`: `hello.models` is read from the `model.yaml` beside the
  worker (PyYAML, imported only for this); if it cannot be read the worker serves the one
  key it was started for and says why. The engine's `loaded:` log line gains `model=`.
- `coperceive/models/slurm.py`: the "only one checkpoint is staged" refusal now looks at the
  models the job would start, not at every model of the manifest.

## a3d in detail

Written on `2a31511`, which contains A1a, A1b, A2a, A3a, A3b, A3c and A6a, and merged with
`b492a0c`, which adds A2b (`model run --eval-preset`) among others.

- **One code path.** `coperceive/models/experiment_commands.py` turns the experiment block and
  the `--bind NAME=PATH` values into a `model run` argument list (`model_run_argv`), parses it
  with `model run`'s own parser (`run_arguments` in `coperceive/models/commands.py`), and
  plans it with the functions `model run --slurm` itself calls (`prepare_run`, `plan_slurm`,
  split out of the old `_emit_slurm` without a change to its output; `plan_slurm` reads the
  scratch template, partition, GPU request and node features through `_slurm_site`, which
  `model train --slurm` shares). The list is printed as
  `same job as: coperceive model run ...`. Every value is passed as `--flag=value`, so a value
  that starts with `-` stays a value. Tests plan several experiments both ways and compare
  the script, the job spec and the scenes list byte for byte, and the printed line run again
  gives the same files.
- **Paths are bindings, with the job spec's names.** `scenes` and `out` are required;
  `coperceive` cannot be bound (the job runs the coperceive that plans it). The experiment's
  model options that name no path, the partition, the run's own GPU request and node
  features and the scratch template are `model run`'s own flags. The job is always scored
  (`--evaluate`), with `eval.protocol` as `--protocol`.
- **Facts are checked against the bound files before anything is written**: plugin and
  key, scene count and scene id hash, `dataset.json`'s hash, the checkpoint's file name and
  size, the evaluation config's hash, the fault seed. A different manifest hash or plugin
  version is a note, not a refusal (the risk below). The checkpoint's sha256 and md5 are
  not computed at plan time; fetch compares the md5 the run recorded. `split.listing_sha256`,
  `checkpoint.sha256`, `config.base_sha256` and `model.code` are notes too (nothing at plan
  time can check them); fetch warns when the plugin reports a code commit that is not `model.code`'s.
  An experiment file the format refuses is refused with every problem, one per line.
- **What a job cannot honour is refused, not dropped**: config overrides (until a3f; since
  a3f only for a model whose manifest has no `config_overrides` option). An
  evaluation preset becomes `--eval-preset=<id>`; a preset whose sha256 is not the built-in
  preset's is refused naming both hashes, and one that disagrees with `eval.protocol` is
  refused by `model run`'s own rule.
- **Submit** writes the same files as plan, then shows `sbatch <absolute script path>` and
  submits after `y` or `yes` on a terminal (default no; the end of input is no) or with
  `--yes` elsewhere. It refuses a run id that was submitted (a submission record exists)
  or that has a run folder under `out`, before it writes anything; plan refuses the first
  too, so a submitted job's script is never planned over. It never adds `--force`. Without
  `--run-id` the id is the experiment id and the UTC time.
- **The submission record** `<out>/.slurm/<run_id>.submission.json` (format
  `coperceive-experiment-submission`, version 1) holds the job id and name, the script and
  its sha256, the logs and results folders, the manifest's `zoo.method` for the key, and
  the experiment. It holds paths of the cluster, as the job script beside it does, and is
  not part of a capsule.
- **Status** goes through `SlurmAdapter` in `coperceive/hpc/scheduler.py`, which gains
  `job_state` (state and Slurm's own word) with a `sacct` fallback once `squeue` no longer
  knows the job. Its state words map as the desktop app's Slurm adapter maps them (a test
  holds the two equal), so `COMPLETING` is running and `CONFIGURING` pending (neither has
  ended) and `OUT_OF_MEMORY` failed. Any other word is `unknown`, shown with the word. On a
  cluster without job accounting `sacct` fails once `squeue` has forgotten a job: status and
  fetch then stop with a message that says the state is not known and what to
  look at; such a run cannot be fetched by this command.
- **Fetch** refuses a job that has not ended, copies regular files of the run's own kinds
  up to 256 MiB each from `<results>/<job id>/<run_id>/` (links and other files are listed,
  not copied), never writes over files, and writes `run-record.json` (`RunRecord`, checked
  by the schema), `experiment.json` and `job.json`. It reads `run.json` and the box files
  and builds the run record before it writes anything, so a refused fetch leaves no folder;
  a fetch that stops while writing says that its folder must be removed. `--out` and `--to`
  expand a leading `~` as `--bind` does.
- **The loaded model** (the risk below): the `configured` message gains an optional
  `loaded_model`; the OpenCOOD worker sends the model its checkpoint's config names (the
  value of its `loaded:` log line); `run.json` records it as `provenance.loaded_model`; the
  capsule's `run` block gains a required `loaded_model` (label or null, both schema copies);
  fetch writes it and warns when it is not the key's `zoo.method`; `repro export --capsule`
  copies it from `provenance.loaded_model` when it fits a label, else `null`, listed in
  `unknown`.
- **The app has no experiment screen yet.** Its builder (a3e) maps an experiment to its
  plan request; the app-side parity cases for experiments come with it. The CLI renderer
  stays the reference (ADR 0021). a3e changed one thing here: the options that name a path
  (the `option-<name>` bindings) now come before the other `--option` values, in one fixed
  order (the checkpoint, then `ckpt_root`, then the others by name) whatever the binding
  order, the order the app writes them in.

## a3e in detail

Written on `2916ccf`, which contains, among others, A1a and A1b, A2a to A2c, A3a to A3d, A6a and A6b.

- **One mapping, no third renderer.** `experiment_plan_request` (in
  `src-tauri/src/experiment_plan.rs`) takes the experiment block with its recorded fault spec
  text, or a capsule (it then uses the capsule's experiment block and `job.perturbation`),
  the bindings by the job spec's names (`scenes`, `raw`, `media-1`, `plugin_python`,
  `option-<name>`), the options that name no path, the run's own GPU request and node
  features, the cluster's built-in plugin entry and its evaluation presets, and returns the
  `RunPlanRequest` New evaluation would send, the two resources for the submission and one
  note per fact it does not check. `build_run_plan`, `save_run_plan` and `render_run_script`
  then do what they do for any plan.
- **What maps where.** `model.plugin` and `model.key` choose the plugin entry and its model
  (the cluster's listing is the authority); `option-checkpoint` and `option-ckpt_root` are
  the request's checkpoint and `ckpt_root`; the other path options by name and then the other
  options are its extras; `eval.preset` is `eval_preset` once the cluster lists a preset of
  that id and sha256; `eval.protocol` is `eval_protocol`, and a named one sets
  `record_protocol` so the run line writes `--protocol` for the default too, as the CLI does;
  `split.scene_ids` is the new `scene_ids` (`--scene-ids`); the job is always scored. The
  partition is the server profile's, as for New evaluation; on the CLI it is
  `--slurm-partition` with the same value. The app passes a checkpoint only as the model
  option named `checkpoint` (the cluster's model listing does not say which option a
  manifest's checkpoint is), so it plans only models whose checkpoint option has that name;
  for any other model an experiment that names a checkpoint file or size is refused.
- **The selected scenes.** The plan's facts probe (the run's python on the login node) is
  given the selection: the `--time` estimate counts only those scenes' samples, and an id
  that names no scene folder is refused when the plan is built, as `coperceive experiment
  plan` refuses it. The probe reports such ids by their position in the selection, so no id
  has to survive the cluster's output encoding. Where the probe does not run (a container
  environment, or an interpreter the app cannot know before the job), the app does not read
  the scenes folder: there is no estimate, and `coperceive model run` refuses a missing scene
  in the job before any model runs.
- **The fault spec is text the app does not write.** A fault spec travels as the text
  coperceive wrote for it: a capsule's `job.perturbation`, the canonical text of a6a. The
  app reads that text (version 2 JSON, or the version 1 `key=value` pairs) without writing
  anything. It takes only coperceive's canonical layout (no spaces, the keys of every JSON
  object sorted and so each written once; version 1 keys in coperceive's order with the seed
  last) and holds the values against the experiment's `fault` object, with null fields left
  out and numbers compared by value. When they agree the text goes into the request's new
  `perturb` field unchanged, and the job script quotes it as one word with the app's quoting
  helper. An experiment with a fault spec and no text, a text without a fault spec, a text
  that is not the canonical one or that says something else is refused. A fault on a model
  that reads nothing from its frames (Griffin) is refused by `model run` in the job, with
  the CLI's message: the cluster's model listing does not say which models read their frames
  (noticed, for a3e2).
- **The evaluation config's hash.** An exported capsule always names the protocol its run
  was scored under and the hash of that config (`eval.config_sha256`). With a preset, the job
  scores under the preset's own config, whose hash the cluster's preset list states: a
  different hash is refused, as the CLI refuses it. With only a protocol, the app cannot read
  that config's hash, so the hash is a note and `coperceive experiment plan` checks it. A
  hash with neither a preset nor a protocol (an experiment scored under a config file) is
  refused: the app does not take the `eval_config` binding.
- **Refused, with the CLI's reason where the CLI has one:** config overrides (until a3f2; since
  then only without a passed check of the run), an
  evaluation config named only by its hash, a preset the cluster does not list or lists with
  another hash or another config hash, an unknown protocol, an empty scene list, a scene id
  with a comma, a scene count that is not the list's, a selected scene with no folder,
  `seeds.fault` that is not the fault spec's seed, a checkpoint file name that is not the
  bound file's, a checkpoint file or size for a model without a `checkpoint` option, a path
  option given as a plain option, an option given twice, and the bindings the app takes from
  the server profile (`out`, `manifest`, `python`, `logs`, `results`) or does not take
  (`artifacts`, `eval_config`, a second media root).
- **Notes, not refusals:** `dataset.manifest_sha256`, `split.scene_count` without a scene
  list, `split.scene_ids_sha256`, `split.listing_sha256`, the checkpoint's size and hashes,
  `config.base_sha256`, `eval.config_sha256` when it is not held against a preset,
  `model.plugin_version`, `model.manifest_sha256` and `model.code`. The app does not read the
  bound files to check them; `coperceive experiment plan` does, or notes them. a3e2 shows the
  notes in the confirmation.
- **A saved plan is checked again.** `render_run_script` refuses a saved plan whose scene
  ids or fault text the app would not write, and one whose run line does not carry exactly
  the plan's `--scene-ids`, `--perturb` and `--protocol` words (each at most once, the plan's
  value, absent when the plan records none), because the scoring step is built from the
  plan's fields.
- **Parity.** Two cases, `experiment_preset_own_request` (two of the scenes, the preset
  `coperceive-default-v1` with the default protocol and the preset's config hash named, as
  an exported capsule names them, a path option beside a plain option, the run's own GPU
  request and node features) and `experiment_fault_v2` (a version 2 fault spec on an agent
  whose id has single quotes, spaces, `$`, a backtick and a leading `-`; no double quote or
  non-ASCII letter, because the canonical fault text escapes those with a backslash, a job
  spec cannot hold one, and a job without a job spec has no capsule to be run again from;
  the mapping's unit tests keep both in the fault text). Both cases are also rerun parity
  cases: a capsule of each is run again into the same script. The CLI side
  is `coperceive experiment plan` with the same bindings (`tests/test_plan_parity.py`), the
  app side the mapping (`src-tauri/tests/plan_parity.rs`, whose fake cluster also checks that
  the facts probe was asked about exactly the selected scenes). The run lines are equal field
  by field. The scoring step differs by one listed row: the app names the selected scenes,
  because it scores the scenes folder in place and the CLI scores the staged copy
  ([ADR 0029](../adr/0029-experiment-plans-score-their-selected-scenes.md)). The cases' fault
  text and preset hashes are held equal to the CLI's own values.
- **The setting.** Until a3g the plan commands refused an experiment, and a request that
  selects scenes, carries a fault spec or records its protocol, while the setting
  `experiment_builder` was off. New evaluation's requests carry none of these.
- **Chooser data (a3e2).** Moved from a3e to a3e2, where the screen that uses it is, so that
  a3e ships no code without a caller; see "a3e2 in detail".

## a3e2 in detail

Written on `9eacccc`, which contains A3e and everything it was written on.

- **Where it is.** `web/src/desktop/NewExperiment.tsx`, **New experiment** in the HPC
  workspace, listed below New evaluation (behind a setting until a3g).
- **The chooser data** (`web/src/desktop/experimentChoices.ts`). Datasets: the scene indexes
  the HPC dataset view keeps for a server (one per dataset and split; `cachedIndexesOf` in
  `indexCache.ts`); the screen indexes nothing. They are not the Library's scene search index
  ([scene search](v02-b8-scene-search.md)), which would need an index run on the cluster, a
  new remote read and its own parity. Scenes: the split's ready scenes (read-only `dataset
  status`) in the index's order, in `<results folder>/<cache.relative_path>` written as the
  desktop shell's `cache_dir` writes it. Models: the entries of the cluster's model list with
  a `zoo` block (`BuiltinModel.zoo` in `run_plan.rs`: a missing key reads as empty, a block of
  other types as none, so it never stops the list), grouped by `zoo.dataset`, the scenes'
  dataset first, by title; a model without the block (Griffin's, a user's own) stays in New
  evaluation. Presets: `list_eval_presets`.
- **The chain is an experiment** (`web/src/desktop/experimentBuilder.ts`): the `experiment`
  block of a capsule with its bindings (`scenes`, `raw` for a model that reads raw files,
  `option-checkpoint`, `plugin_python`), `trust_checkpoint_pickle=true` only when its box is
  ticked, and the run's own GPU request and node features. It states no hash or size. It is
  scored under the default AP protocol, naming it only with a preset, as an exported capsule
  does: the shapes of A3e's two parity cases. A unit test rebuilds both cases from the
  screen's choices and finds every field that reaches the plan request equal; the facts the
  screen cannot know (the evaluation config's hash, the checkpoint's size and hashes) are
  null, which changes only the mapping's notes. So no new case is added; the legacy protocol
  stays in New evaluation.
- **Faults.** Only the text coperceive wrote (a capsule's `job.perturbation`, pasted): the
  screen reads it to fill `fault` and `seeds.fault` and to say what each agent's fault is (in
  the viewer's words), and passes it unchanged; the shell holds it to coperceive's canonical
  layout and to the `fault` object, as for a capsule. The app writes no fault text; the test
  uses the parity case's text. Every zoo entry the repository ships reads its frames; for a
  plugin whose manifest says it reads none, `model run` refuses the fault when the job starts.
- **Before submit.** **Check plan** sends the experiment to `experiment_plan_request` and its
  request, unchanged, to `build_run_plan`; the checks are listed with "Passed" or "Needs
  attention", and the mapping's notes one per line. **Save plan and show the job script**
  renders the script with the mapping's GPU request and node features and the walltime.
  **Submit job…** opens the shared confirmation dialog (a3c) with the exact script and the
  model, scenes, preset, checkpoint (its size and hashes not checked), trust setting, faults
  and notes of the choices the plan was made from; its focus starts on Cancel. A change of a
  choice drops the plan, the script and the dialog, also while a check or save still runs.
- **Results.** Job watch follows the job on the server it was sent to, as for New
  evaluation's runs: state, logs, the scoring record, Open predictions and Show capsule. The
  capsule's `run` block is the run record (`coperceive experiment fetch` writes the same
  block, but reads the CLI's own submission record, so it does not fetch an app job).

## a3f in detail

Written on `4bd653d`, which contains a3d (#357).

- **The format** (`coperceive/models/overrides.py`): `parse` accepts only the canonical text
  and names it in the refusal; `canonical` sorts by path and refuses a path given twice or
  inside another, so the order of an experiment's list carries no meaning. The text rule
  lives once in `coperceive/repro/capsule.py` (`overrides_text`), which the capsule check
  uses too. `check_options` holds every value of an option named `config_overrides` to it.
- **The manifest** (spec §Config overrides): the option (`str`, default `""`) and
  `commands.config_overrides` come together. The command reads `{options, overrides}` on
  standard input and answers `{config, base_sha256, overrides: [{path, base, value}]}` or
  `{error}`; the core never reads a checkpoint itself, so the plugin boundary holds.
- **The OpenCOOD plugin**: `opencood_overrides.py` checks (every problem at once), applies
  on an unshared copy and checks again after the config's `yaml_parser`: a value the parser
  computes is refused, one the parser computes from follows. An override changes only the
  path it names, so a value the file shares with other places through a YAML anchor (the
  same list or section object at several paths) is refused unless every one of those paths
  is overridden too, naming them. The deny-list is every `core_method`, `yaml_parser`,
  `root_dir`/`validate_dir` (the engine sets them) and `wild_setting` (recorded only, never
  applied); an override of the score threshold together with the option `score_threshold` is
  refused. The safe reader is unchanged, and an `OrderedDict` it builds stays one in the
  copy; overrides never fall back to upstream's `load_yaml`.
  The worker's `--config-overrides` mode reads the config member from the zip without
  extracting it, and applies the parser's bare-name rule without calling the parser; the
  values a parser computes are checked when the job loads the model, which the printed
  diff says in its last line.
- **The CLI**: `coperceive model overrides` prints the diff (`--json` for a3f2);
  `experiment plan|submit` run the same check before anything is written, print the diff,
  compare `config.base_sha256` with the config file's sha256 (no longer a note for such a
  model), carry the overrides as `--option=config_overrides=<text>` and refuse that option
  on their own command line. The checkpoint path is made absolute before the check, as
  `model run` does. `model run --slurm` checks the form, not the checkpoint, so its plan
  stays a renderer like the app's. `model train` refuses a non-empty `config_overrides`: the
  option is shared by every OpenCOOD entry and the training entry does not read it
  (training has its own `--override`). `experiment grid` gives every cell the base's
  overrides and runs the check once per model, against that model's checkpoint; with a
  model axis a refusal names the model.
- **Recorded**: the effective options hold the text, so `run.json`'s `provenance.options`
  and the cache key (options compared) have it; `repro export --capsule` writes the rows into
  the experiment's `config.overrides`, and the capsule check holds the two together in both
  directions: an experiment with overrides needs a job whose option is their text, and a job
  with the option needs the experiment to state the same overrides. `repro rerun` replays the
  job's options, so the overrides run again, and its note says so; `base_sha256` stays
  unknown in an exported capsule (the run does not report it).
- **Parity**: the case `config_overrides` (the OpenCOOD case with a text override holding a
  space, a quote, `$`, backticks, a leading `-` and a non-ASCII letter) and its rerun entry.
  The app passes the option as an extra model option without a change. The app's mapping
  of an experiment (a3e) refused an experiment with overrides until a3f2, because it could
  not check them against the checkpoint's own config.

## a3f2 in detail

Written on `7c45615`, which contains a3e2 and a3f.

- **One writer of the text in the app** (`web/src/desktop/overridesText.ts`): a row is its
  keys, a kind and the text typed. Python has whole numbers and floats and JavaScript has one
  kind of number, so a number is never a JavaScript number on its way to the job: a JSON
  reader keeps each number's text, and the writer spells floats as Python does (`1e-05`,
  `1.0`, `-0.0`). `tests/fixtures/config_overrides/vectors.json` holds this module and
  `coperceive/models/overrides.py` to the same texts, refusals and diff lines, and a Python
  test holds its two text rules and its limits to the format's. One difference is left: the
  app refuses a whole number that no float holds (beyond about 1.8e308), coperceive takes
  it. The desktop shell writes no such text: it holds the text to what the experiment's
  `config.overrides` says, and coperceive itself refuses one that is not canonical.
- **The check is the CLI's** (`src-tauri/src/overrides_check.rs`): `coperceive model
  overrides --json`, with the options of the job's run line. Listing models or a dataset's
  status runs without a dialog; this command starts a plugin's Python and opens a
  checkpoint, so it is shown first and runs only when it is still the one shown, like the
  capsule command, whose time limit (120 s) it shares. That is how long the app waits: it
  then stops its own ssh, and on the cluster coperceive ends the plugin's check after the
  same time. The answer is limited to 1 MiB and read strictly: another format, an unknown
  key, or other overrides than the ones asked for (`1` for `1.0` included) do not count as
  checked. Only the plugin's refusal is called a refusal; a failure of ssh or of the server's
  coperceive says that nothing was checked and what to do.
- **The cost on a login node**: one start of coperceive and one of the plugin's interpreter,
  one member of the checkpoint's zip read in memory, no weights and no model code. The app
  runs it only when the user asks, never while they type.
- **A plan needs a passed check.** The shell keeps the last passed check of each server in
  memory with the words it ran; the page cannot supply one. The mapping compares those words
  with the ones it would run for the plan at hand, so another text, model, manifest,
  checkpoint, option, interpreter or coperceive command makes the check stale, while another
  scene selection or GPU request does not. It is needed when the CLI runs its check: for
  overrides, or a `config.base_sha256`, on a model that takes overrides. The hash is
  compared as the CLI compares it. The checkpoint file itself can still change between the
  check and the job; the job's own check then decides, as for the CLI.
- **The confirmation** of the job shows the answer the plan was let through with, in the
  lines `coperceive experiment plan` prints.
- **Left to a3f3**: filling the form from an experiment file, and with it the first
  experiment of the app's screens that names a `config.base_sha256` (done there).
- **Parity**: `experiment_config_overrides`, with its rerun entry: the CLI's job through
  `coperceive experiment plan`, the app's through the check and the mapping.
- **With a repair** ([the fault studio's repair](v02-b1-fault-studio.md), beside the
  experiment): the words stand in the order `plan_sbatch` writes them, the overrides as the
  last `--option`, then the fault spec, then the repair. A repair is no part of the check, so
  adding or changing one does not make a passed check stale. The job spec holds both, the
  repair since A1e ([section 13 of the fault studio's note](v02-b1-fault-studio.md)).
  The CLI's form is `coperceive model run --slurm --evaluate`, which checks the form of
  the overrides text only; the app still asks for the check against the checkpoint's config.
  The case `experiment_overrides_repair` holds both sides to this, and is run again from
  its job spec (`rerun_cases.json`).
- **With registered code** ([bring your own model](v02-a7-own-model.md), section 5c): allowed,
  because the CLI allows it and checks with the job's own words. `coperceive experiment plan`
  takes the options of the experiment, the clone folder among them, and the interpreter
  recorded with the clone, and gives the same options and interpreter to its check and to the
  job line. The app does the same. Before it writes the check's command, again before it runs
  the confirmed one, and when it maps the plan, it reads the clone's state and the recorded
  interpreter on the login node. The command then names `code_dir`, `code_package`,
  `code_build` when chosen, and the interpreter as `--plugin-python`. Without a record it names
  none, and coperceive finds none either: the manifest's interpreter checks and runs. The check
  itself imports none of the registered code. The order of the options is the CLI's: the
  checkpoint, the code, the user's options, the overrides last.
- **What makes that check stale**: another commit, package or build choice, and a record that
  changed on the server, because each changes the words that are compared. The page also asks
  again when the registration names another interpreter. The page cannot say which folder or
  interpreter was read: the shell reads them itself. The mapped request also carries the
  folder and the interpreter the overrides were checked with, and building and saving
  the plan, which read the record again, refuse any other. A clone folder given by hand as an
  option is refused for a run with overrides, with what to do, because the app reads no
  record for it there; the CLI takes it. The case
  `own_code_overrides`, with its rerun entry, holds both sides to the same job, and the Rust
  parity test holds the check's options and interpreter to the job line's.

## a3f3 in detail

**The experiment file**

- **Only `config` fills the form** (`web/src/desktop/experimentFile.ts`,
  `OpenExperimentFile.tsx`): the overrides, and `config.base_sha256`. The rest is listed by
  name and value under "Not taken from the file"; an empty field is not listed, and the page
  says that this means none (no fault, no preset). Filling more would be a guess or would
  start something: a dataset and split are chosen from what this app indexed on one server,
  and choosing them reads the cluster; the file names a checkpoint, not its path; a model
  and a preset have to be in the cluster's lists; a fault spec is taken only as the text
  coperceive wrote, which a plain experiment file does not have. A form filled in part and
  without a list would let a user take its plan for the file's experiment.
- **Refused as a whole or taken**: size, UTF-8, JSON, then every field by name and kind, as
  the format's schema has them (a test compares the names with the schema). One unknown
  field refuses the file: this app cannot say what it means. A capsule's other blocks are
  checked by name only, because nothing of them is used. The app does not recompute the
  experiment's id, so a file edited by hand is taken without a word where the CLI refuses
  its old id; the id is listed as not taken, and the app's experiment has none. A refusal
  stands beside what the last good file gave: its overrides are still in the form, so its
  list of what was not taken stays too, and the step names that file.
- **Reading starts nothing**: the page reads the file itself. No command of the shell is
  called, so there is no new one to guard.
- **When the named config stays.** On an edit of a row: the overrides still come from that
  file, and an override that changes one value is still written for that config. On another
  model, checkpoint or server: that is the case the hash is for. It goes with the last row,
  with another file, and with "Allow any config". The step states this beside the hash. A
  request of the fault studio lets it go too, and its banner says so
  ([the fault studio's section 12](v02-b1-fault-studio.md)).
- **When the check is stale.** Its words are the command's, which the hash is no part of, so
  a passed check stays one of the same config; the shell compares the hash at every plan.
  The page says at once when the check found another config, but does not block: the refusal
  with both hashes is the shell's, in the CLI's words. A file with a hash and no overrides
  needs the check too, as for the CLI.
- **With registered code** (the paragraph "With registered code" above): the two are
  independent and hold together. `coperceive experiment plan` checks once, with the options and
  the interpreter of the job, and compares the config's sha256 with `config.base_sha256`; the
  app compares the hash with the answer of the check that ran with the clone's words, also when
  the file overrides nothing. A repository the file names (`model.code`) is only listed, never
  chosen: which code runs under the user's account is the user's own choice from the server's
  list. The hash says nothing about that code.
- **Parity**: `experiment_config_base_sha256` is the overrides case with a hash that fits,
  its script the same as without; `config_base_refusal` in `cases.json` is the wrong hash,
  refused by both sides with the same words.

**The scratch check** (`src-tauri/src/scratch_check.rs`)

- **The defect**: the plan check asked for a folder called `$SLURM_JOB_ID`, letter by
  letter. A stray folder of that name refused a good profile, and with none there the check
  asked for a folder called `$USER`. Test connection expanded `$USER` only, asked for the
  literal `$SLURM_JOB_ID` too, and had the path inside the script's own quotes. Both now
  share one script, which gets the path as one quoted word.
- **What a login node can say**: the part before `$SLURM_JOB_ID`, with `$USER` replaced by
  text replacement and never by a shell. The job runs `mkdir -p`, so the deepest existing
  folder of that part must be a writable folder. When only `/` exists, the path may belong
  to the compute nodes: the check is then "not checked" (`not_checked`, a field that saved
  plans have only when it is true). It does not stop the plan, because every cluster with
  node-local scratch would be stopped, and it never reads as passed. Test connection's list
  has the same field: such a row is no failure there and is counted apart.
- **What it cannot say**: whether the cluster makes the job's folder itself. Where the login
  node has the folder above it and the account cannot write there, the plan is refused, as
  before, and the message says what was seen and that a job which has to make its own folder
  would stop.
- `coperceive` itself tests no scratch folder before a job (`plan_sbatch` checks the
  template's text only), so there was nothing to correct on that side.

## a3g in detail

- **The setting is removed, not turned on.** The screen goes all the way from a dataset to a
  job, and a switch would keep a second path through the shell that nobody needs. A state
  file that still holds `experiment_builder` is read like any other file with an unknown key,
  whatever its value, and the next save drops the key.
- **What the refusals also guarded.** Nothing that is not checked elsewhere. `run_plan.rs`
  checks the scene ids, the fault text and the repair of every request when a plan is built and
  again when it is saved, and refuses them for a custom pipeline; `job_submit.rs` holds the
  saved plan's run line to them before the script is shown; config overrides still need their
  passed check. The viewer window could never call these commands: it has its own short list.
- **A capsule's rerun** takes the capsule, the server and the paths, and no setting: a job that
  selects scenes, applies a fault spec or names the default protocol is planned like any other.
- **The parts beside it.** A job of the viewer's fault studio needs that studio's setting only.
  **Evaluate…** beside a training's checkpoint always opens New experiment; the button in its
  note that hands the checkpoint on to New evaluation stays, for a model without a `zoo` block
  or a server without an indexed dataset or a prepared scene.
- **States a new user meets.** The screen stays mounted, so it now follows the list of saved
  servers: before, a server saved after the screen was first opened did not show. A server that
  is saved, or takes the place of a removed one, is read over SSH only once the screen is in
  front again: work under Servers starts no read for a screen that is not shown. **Look again**
  reads the prepared scenes again too, the model list when it has no zoo model or lacks the
  model a fault studio request still asks for, and the evaluation presets when they could not be
  read, because nothing else on the screen asked twice. It leaves any other list alone, also
  before a dataset is chosen. The model step says that the app found no model, not that the
  server lists none: a server that did not answer reads as an empty list. With no server left
  the screen asks for one, and the jobs submitted from it stay below.
- **What fills the steps in, beside a list that changes.** A fault studio request is filled in
  once. The list of servers now also changes when Servers is opened, and filling in again then
  would undo what the user had changed since. **Look again** ticks every prepared scene, but
  while the steps show a request only that request's scene: a job over all scenes under a
  banner that names one would not be what was asked for. The later steps stay open while the
  scenes are read, and an edit there leaves the request waiting for them; only another server,
  dataset, split or scene, a training's checkpoint or a newer request ends that. When the server
  of a request is removed and another one is shown, the request ends. A model that the user
  emptied stays empty beside a training's checkpoint after **Look again**; only another dataset
  fills it in again.

## Risks

- **A login node's folder may not be the compute node's.** Where both have a folder of the
  same name on different disks, the scratch check judges the login node's (a3f3). The job
  makes its folder in its first step and stops there when it cannot.
- **An opened file is not the plan's experiment.** The list of what was not taken is the only
  guard: a user who does not read it can plan another split or checkpoint with the file's
  overrides. The named config catches another checkpoint, not another split or other model
  code (a3f3).
- **No in-domain run of the OPV2V models.** Each of the five loaded strictly through the
  plugin and ran end to end on two V2XSet scenes (a3a's check); AP on OPV2V test scenes is
  unverified. A run can still fail on the number of agents (two configs have no
  `train_params.max_cav`). The attentive-fusion entry's member paths were read from the
  archive. `model check`'s synthetic scene gives every entry an empty voxel set (rule 3 fails).
- **A run record carries the model key, not the loaded model's name.** A run under the wrong
  key showed only in `plugin.log`. Closed in a3d as planned: the plugin reports the name
  beside its noise record (`configured.loaded_model`), `run.json` keeps it, and fetch writes
  it into the run record and warns on a difference from the key's `zoo.method`. A plugin
  that does not report it leaves `loaded_model` null.
- **The manifest hash is of the whole file.** `provenance.manifest_sha256` hashes the file's
  bytes, so an edit of any entry (a corrected member hint, the next batch) makes a resume of
  every OpenCOOD run need `--force` and ends cache reuse in those runs, not only the edited
  model's. a3d must not turn that into a refusal to rerun: `experiment submit` always starts
  a new run directory (done: a used run id is refused, `--force` is never added), and a
  file-hash difference against the experiment's `model.manifest_sha256` is a note (done).
  The experiment holds no resolved entry to compare with, so the note asks the user to read
  the model's entry. A1's capsule holds the hash (its experiment's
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
3. a3e: the same experiment through the app's code path (the mapping, then
   `build_run_plan`, `save_run_plan` and `render_run_script` against the cluster), compared
   with the CLI's script as the parity harness compares them, then that app script submitted
   on one GPU and its results read back. A submit from the desktop app on a Mac stays
   **unverified** here, with steps for the maintainer.
4. a3e2: the screen's code path (the chooser data and the chain's experiment) driven in a CPU
   job with the cluster's real model list, a real scene index and the status of its prepared
   scenes, to build the a3d experiment; the experiment then goes through the app's mapping and
   renderer and is compared with `coperceive experiment plan`'s script for the same
   experiment. No GPU run unless that plan differs from a3e's verified one beyond the run id.
5. a3f: one override (for example the score threshold through the general mechanism) on the
   same subset, with the diff shown and the changed value visible in the run record: the
   same experiment planned clean and with the override, both submitted as GPU jobs, and the
   boxes and scores of the two runs compared (measured values only).
6. a3f2: on a compute node, the exact command the app builds for two overrides of a real
   checkpoint, its time and memory, the diff the app shows for that answer and one refused
   override; then the app's script and `coperceive experiment plan`'s for the same experiment
   compared. The SSH connection and the desktop window stay **unverified** there, with steps
   for the maintainer.
7. a3f3: on a compute node, an experiment file with overrides of a real checkpoint read by
   the page's own module, planned by the app's code path with the config's real sha256 and
   compared with `coperceive experiment plan`'s script for the same file; the same file with
   another sha256 refused by both; and the scratch check run with the unexpanded template of
   that node. The file chooser of the desktop window stays **unverified** there.
