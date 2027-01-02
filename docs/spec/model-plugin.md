# Model plugins, spec version 1

This is the contract between `coperceive` and a model plugin: the manifest a plugin ships, the protocol the parent speaks to the plugin's process, the environment and the working directory the child gets, the provenance a plugin run adds to `run.json`, the cache key, the CLI and the conformance rules. The decision is [ADR 0011](../adr/0011-live-model-plugin.md). The output of a plugin run is a predictions format 1 run ([predictions spec](predictions.md)); nothing here changes `boxes.parquet`, `matches.parquet` or `metrics.json`.

Words: the **parent** is the `coperceive` process (`model run`, `model check`, or the server in live mode). The **child** is the plugin's process. A **frame** is one request for one sample time of one scene.

## Discovery

A plugin registers one entry point in the group `coperceive.models`. The entry point's name is the plugin name. Its value, once loaded, is a `str` or a `pathlib.Path` to the manifest file. `coperceive model list` shows every entry point; `--manifest FILE` on `run`, `check`, `inspect` and `serve --model` names a manifest file directly. A plugin named by both resolves to the file. The plugin directory (`{plugin_dir}`) is the manifest file's parent.

## Installation

A plugin is a pip-installable package with the entry point above. On the HPC, where compute nodes have no PyPI, its wheel is built on the login node into a local wheelhouse and installed into the `.venv` from there, with no index:

```text
pip wheel plugins/griffin --no-deps -w ~/wheelhouse
pip install --no-index --find-links ~/wheelhouse coperceive-griffin-model
```

Compute nodes install nothing. A plugin that is not installed runs with `--manifest FILE`. (the maintainer, 2026-10-18.)

## Manifest

YAML, one document, loaded with `yaml.safe_load`. An unknown key anywhere is an error that names its key path. Types: `str`, `int`, `float`, `bool`, `list`, `map`. Anchors, aliases and merge keys (`&name`, `*name`, `<<: *name`) are plain YAML and may be used to share a block between models (the OpenCOOD plugin shares its options this way); they are resolved when the file is read, and the provenance hash is still the hash of the file's bytes as written.

### Top level

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `spec_version` | int | yes | | `1`. |
| `name` | str | yes | | `[a-z0-9_-]+`; equal to the entry point name when installed. |
| `version` | str | yes | | Free; goes into `run.json` `model` and `provenance`. |
| `licence` | map | yes | | §Licence. |
| `environment` | map | yes | | §Environment. |
| `models` | map str → map | yes | | At least one model. Keys are `[a-z0-9_-]+`. |
| `commands` | map | yes | | §Commands. |
| `train` | map | no | null | §Training: how `coperceive model train` starts a training with this plugin. A plugin without it cannot train. |
| `notes` | str | no | null | Free text. |

### Licence

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `spdx` | str | no | null | SPDX identifier, e.g. `MIT`. |
| `notice` | str | yes | | The copyright line to carry into `run.json` `notes`. |
| `citation` | str | no | null | A citation line, carried into `notes` after the notice. |

### Environment

Exactly one of `conda`, `python`, `current`, `container` is required.

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `conda` | str | | A conda environment name or prefix. A name resolves to `$CONDA_ENVS_PATH/<name>` entries, then `~/.conda/envs/<name>`. The interpreter is `<prefix>/bin/python`. Nothing is activated. |
| `python` | str | | A path to an interpreter. Relative paths resolve against `{plugin_dir}`. |
| `current` | bool | | `true`: the parent's own `sys.executable`. For plugins whose dependencies are installable in coperceive's environment, and for the conformance fake. |
| `container` | map | | `image` (str), `runtime` (`singularity`). Reserved: `model run` refuses it with exit 1 until a runtime is implemented. |
| `modules` | list str | `[]` | HPC module names the Slurm emitter writes as `module load`. Ignored elsewhere. |
| `secrets` | list str | `[]` | Environment variable names copied from the parent's environment to the child when present. Names only. |
| `inherit_ld_library_path` | bool | `false` | Pass the parent's `LD_LIBRARY_PATH` through. |

### Models

Each entry of `models`:

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `description` | str | no | null | One line. |
| `checkpoint_md5` | str | no | null | MD5 of the weights file the model loads. When set, a `hello.environment.checkpoint_md5` that differs is a protocol violation. |
| `inputs` | map | yes | | §Inputs. |
| `outputs` | map | yes | | §Outputs. |
| `resources` | map | yes | | §Resources. |
| `depends_on` | list map | no | `[]` | Each `{model: <model key>, artifact: <name>}`: an artefact a run of that model writes under `artifacts/` (§Working directory). |
| `checkpoint` | map | no | null | `{option: <name>}`: the model's checkpoint is the file that option names. The worker hashes it for `hello`; `--slurm` stages it into scratch and rewrites the inner `--option` (§Checkpoint staging). |
| `options` | map str → map | no | `{}` | Each `{type: str|int|float|bool, default?, choices?, description?}`. `--option k=v` values are checked against this. An option with no `default` is required: a run, check or script that does not give it is refused by name before anything starts. |
| `zoo` | map | no | null | §Zoo entry: what a model chooser lists for this model. Shown by `coperceive model list`. |
| `code` | map | no | null | `{option: <name>}`: that `str` option names a clone folder of `coperceive model clone` to import the model's code from. A run that sets it and gives no `--plugin-python` takes the interpreter the clone command recorded beside the folder (`<folder>.python`), as if `--plugin-python` named it; a record that another account could change, or that holds no full interpreter path, refuses the run before anything starts. The record is read where the run is planned: a `--slurm` job's `model run` line carries the interpreter taken (`--plugin-python`) or, when there was no record, `--no-recorded-python`, which makes that run use the manifest's interpreter without reading a record. |

#### Inputs

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `modalities` | list str | yes | | Subset of `camera`, `lidar`, `radar` (schema 1 `Modality`). |
| `agents` | str or list str | no | `any` | `any`, or schema 1 agent types the model runs on. |
| `sensors` | list str | no | `["*"]` | Glob patterns over `sensor_id`; a sensor of a listed modality that matches is sent. |
| `frames` | str | yes | | `single` (each frame independent) or `sequence` (stateful within a scene; frames arrive in time order and `configure` resets state). |
| `raw` | list str | no | `[]` | Templates of raw-release files the model needs, relative to `--raw-root`, in the template syntax of `coperceive/adapters/paths.py` `Template` with the placeholders `{scene}`, `{agent}`, `{agent_root}`, `{sensor}`, `{time_us}` and `{frame}`. `--raw-root` is required when the list is non-empty. A `..` segment is refused at load. |
| `raw_agent_roots` | map str → str | no | `{}` | Agent type or agent id → the `{agent_root}` directory under the raw root (Griffin: `{vehicle: vehicle-side, drone: drone-side}`; the Griffin agent ids are `vehicle` and `drone`, `coperceive/adapters/builtin/griffin.yaml`). Required when a template uses `{agent_root}`. |
| `raw_clock` | map | no | null | `{scale_us: int, offset_us: int}`; `{frame} = (time_us - offset_us) / scale_us`, which must be exact. Required when a template uses `{frame}`. |
| `other_runs` | bool | no | `false` | The model needs the artefacts named in `depends_on`. |
| `frame_inputs` | list str | no | not declared | What the model reads from a `frame` message: a list out of `poses`, `points` and `images`. An empty list means the model reads raw files itself and nothing from the frame. See [Frame inputs and faults](#frame-inputs-and-faults). |
| `ego` | map | no | null | The model's ego rule, `{option: <name>, first_of_type: <agent type>}`; at least one of the two keys. See [Frame inputs and faults](#frame-inputs-and-faults). |

#### Frame inputs and faults

A fault spec ([Perturbations](perturbations.md)) is applied by the parent to the frames it sends: it changes poses, which sample an agent's data comes from, which sensors are left out and the points of a sweep. Two manifest keys say whether that reaches a model and which agent it must leave alone.

`frame_inputs` states what the model reads from a frame.

- **A non-empty list** (the OpenCOOD plugin: `[poses, points]`): a fault reaches the model. For a run with a fault spec the parent adds a `faults` object to `configure` and to every `frame` (§Protocol). A run without one sends exactly the messages it sent before the key existed.
- **An empty list** (the Griffin plugin): the model reads raw files itself, so a fault would change nothing and the run would record a fault over clean detections. `model run --perturb`, `model run --perturb --slurm` and `robustness sweep` refuse such a model before a scene is read, a child is started or a job script is written. The message names the model and says to run it without a perturbation (no `--perturb`, no robustness sweep) or to choose a model that reads frame inputs.
- **No key**: the manifest does not say. The run goes on as it did before the key existed, with one line on stderr that starts with `warning:` and names `inputs.frame_inputs`. The child is sent no `faults` object, so a child that rejects keys it does not know is not broken.
- **The key without a value** (`frame_inputs:` and nothing after it) is an error that names the key: an empty value could mean "nothing" or "not declared", so write `[]` for a model that reads nothing from its frames, or leave the key out.

The check is all or nothing: it does not compare the kinds of fault in a spec with the list. A model that declares only `[poses]` is accepted with a spec that drops or moves a LiDAR sweep, and that part of the spec then has no effect on it.

`ego` states which agent the model treats as the ego, so that the parent never faults that agent.

- `option` names one of the model's options of type `str`. When its effective value is not empty, that agent id is the ego.
- Otherwise the ego is the first agent of type `first_of_type` among the run's agents of the scene, in scene order. `first_of_type` must be one of `inputs.agents` when that list is given.
- A rule with `option` alone has no type to fall back on: when the option's value is empty, the ego is the first agent of the run in scene order, as without the key.
- Without the key, the ego of a fault spec is the first agent of the run in scene order, as it was before the key existed.

The same rule names the agent whose `fused` output a run records for a scene, also when the model found no box there ([The recorded outputs](predictions.md#the-recorded-outputs)). A model whose fused boxes belong to another agent than the first one therefore needs the key, with or without fault specs. Only the source the run asked for is recorded: when a model returns boxes of another of its `outputs.sources` too, that source is not counted as missed in a scene where it has no box.

The OpenCOOD plugin declares `ego: {option: ego_agent, first_of_type: vehicle}`. For a run with a fault spec the parent works the ego out for every scene before anything starts. It refuses the run, naming the scene and its agents, when the option names an agent that is not one of the run's agents there, or when the scene has no agent of the type. The chosen agent is sent as `configure.faults.ego_agent_id`, and a child that would pick another agent must answer `error` with code `unsupported`.

A manifest that uses either key cannot be loaded by a coperceive version that does not know it, because an unknown key is an error. `spec_version` stays `1`: both keys are optional.

#### Outputs

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `categories` | list str | yes | | `run.json` `categories`. |
| `score_note` | str | yes | | `run.json` `score_note`. Non-empty. |
| `sources` | map str → str | yes | | `run.json` `sources`; the child may only emit these. |
| `agent` | str | no | `request` | `request`: rows belong to the agent of the frame request; else a fixed agent type the rows are attributed to. |
| `artifacts` | list str | no | `[]` | Names of artefacts this model writes, for `depends_on`. |
| `transient_artifacts` | list str | no | `[]` | A subset of `artifacts` that only a dependent model of the same job consumes (Griffin's drone-side `track_query` is 11 GB for the ten val scenes): never copied into the cache and never copied home by the Slurm job. A later run gets it from `--artifacts DIR`, or by running the dependency again (the maintainer, 2026-10-19). |
| `deterministic` | bool | no | `true` | Two runs over the same inputs give identical boxes. `false` turns conformance rule 8 into `skipped`. |

#### Resources

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `gpu` | bool | yes | | Needs a GPU. |
| `memory_gb` | int | no | `2` | Slurm `--mem`, in GB. |
| `cpus` | int | no | `1` | Slurm `--cpus-per-task`. |
| `seconds_per_sample` | float | yes | | Inference only: seconds per sample of the model itself. Author's estimate for the Slurm `--time` formula, used until a run of this plugin and model with a timing split exists under `--out`; then that run's provenance `timings` take over (§Provenance). |
| `staging_seconds` | float | no | `0` | Copying the inputs to node-local scratch (the Slurm job's rsync). Same rule. |
| `conversion_seconds` | float | no | `0` | One-off work before the first frame (a toolkit's data conversion). Same rule. |
| `frame_timeout_s` | float | no | `600` | Per frame. |
| `run_timeout_s` | float | no | null | Whole run; null means none. |
| `grace_s` | float | no | `10` | Between `cancel`, SIGTERM and SIGKILL. |
| `slurm_constraint` | str | no | null | Slurm `--constraint`. |
| `max_inflight` | int | no | `1` | Frames the parent may send before a result. |

#### Zoo entry

Optional. It states, for people and for a model chooser, what the model is, so that models can be listed and filtered by dataset and fusion without starting a child. The values are statements of the manifest's author. Nothing in a run depends on them: the checkpoint a run loads is still the authority, and `run.json` records what that checkpoint reports (§Provenance). Once the block is present every key is required.

| Key | Type | Meaning |
| --- | --- | --- |
| `title` | str | The display name: one line of printable text, no leading, trailing or repeated spaces. |
| `dataset` | str | `[a-z0-9_-]+`. The dataset the checkpoint was trained on, named as its built-in adapter is where Coperceive has one (`opv2v`, `v2xset`), so that models and prepared scenes can be matched. |
| `fusion` | str | `early`, `late` or `intermediate`: where the model combines its agents. |
| `method` | str | `[a-z0-9_-]+`. The fusion method or model name as the model's own codebase spells it (the OpenCOOD plugin uses the checkpoint config's `model.core_method`, for example `point_pillar_cobevt`). |
| `eval_noise` | str | `[a-z0-9_-]+`. The noise the plugin applies to its inputs when it evaluates, as its child reports it in `configured.eval_noise` (§Protocol) for a run without a fault spec; `none` for noise-free evaluation. |
| `trained_with_noise` | map or null | What the checkpoint says it was trained with, in the shape of `configured.trained_with_noise`: a flat map of booleans, finite numbers and strings, or `null` when the checkpoint's config states nothing. The key must be written, `null` included. A key left out of the map means "not stated", not "off". |

The model's modalities are not repeated in the block: they are `inputs.modalities`.

Example (from the OpenCOOD plugin):

```yaml
zoo:
  title: F-Cooper LiDAR (OPV2V)
  dataset: opv2v
  fusion: intermediate
  method: point_pillar_fcooper
  eval_noise: "none"
  trained_with_noise: null
```

### Commands

| Key | Type | Required | Meaning |
| --- | --- | --- | --- |
| `batch` | list str | yes | argv. Placeholders: `{python}`, `{plugin_dir}`, `{work_dir}`, `{model}`, and `{option:NAME}` for one of the model's options. No other `{…}` is allowed; no shell. |
| `live` | list str | no | argv for live sessions; defaults to `batch`. |
| `config_overrides` | list str | with the option of that name | argv that checks config overrides against the checkpoint's own config, with the placeholders of `batch` (§Config overrides). |

`{option:NAME}` renders the model's validated effective value of the option `NAME` as one argv element: strings as they are, `true`/`false` for booleans, and a number without a trailing `.0`. Exactly as for `{python}` and `{plugin_dir}`, the value is one element of an argv list passed with `shell=False`, so it is never split or expanded. Every model the command can run must declare `NAME`; a placeholder naming any other option is a manifest error. The placeholder exists because a worker must sometimes know a file before `configure` (the OpenCOOD plugin hashes its checkpoint for `hello`), while §Protocol sends options only in `configure`.

Example (abridged from the Griffin plugin):

```yaml
spec_version: 1
name: griffin
version: "0.1.0"
licence: {spdx: MIT, notice: "Copyright (c) [2025] [Jiahao Wang]", citation: "Wang et al., Griffin, arXiv:2503.06983"}
environment: {conda: griffin, modules: [nvidia/cuda-11.8, nvidia/cuda-11.x_cudnn-8.6], inherit_ld_library_path: true}
models:
  vehicle-side:
    inputs: {modalities: [camera], agents: [vehicle], frames: sequence,
             raw: ["{agent_root}/pose/{frame:06d}.json", "{agent_root}/label/{frame:06d}.txt", "{agent_root}/calib/{sensor}.json", "vehicle-side/camera/{sensor}/{frame:06d}.png"],
             raw_agent_roots: {vehicle: vehicle-side, drone: drone-side}, raw_clock: {scale_us: 100000, offset_us: 0}}
    outputs: {categories: [car, bicycle, pedestrian], score_note: "sigmoid class score ...", sources: {single: "vehicle-side camera-only Agile model, no fusion"}}
    resources: {gpu: true, memory_gb: 64, seconds_per_sample: 0.394, staging_seconds: 700, conversion_seconds: 100, slurm_constraint: "a40"}  # pinned to A40 for acceptance runs ("a40|a100" for non-acceptance); inference 587 s / 1,490 samples, conversion 71 + 27 s, job 629288
commands:
  batch: ["{python}", "-m", "coperceive_griffin_model.worker", "--model", "{model}"]
```

### Checkpoint staging

A model can name its checkpoint with `checkpoint: {option: checkpoint}`: the option's value is a path to the file the model loads. The declared option must be of type `str`. Rules that follow from the key:

- `model run` refuses a run whose declared checkpoint option is empty or is not a file (exit 1) before a child starts; the message names the option and `--option <name>=FILE`.
- The option value is resolved to an absolute path against the parent's working directory before the child starts (the child's `cwd` is its work directory), and the effective option value in `configure`, `run.json` `provenance.options` and the cache key is that absolute path.
- Once a model declares the key, `hello.environment.checkpoint_path` is required: the parent hashes that file and refuses a `hello` that omits it, names a different file than the declared option, or reports a digest that disagrees (§Protocol; a protocol violation, exit 3). A model without the key may omit it.
- `model run --slurm` stages that file into the job's scratch under `$SCRATCH/checkpoints/<option>/<file name>` with `rsync` before the run, and writes the inner `model run` with `--option <option>=$SCRATCH/checkpoints/<option>/<file name>`. The job's `rsync` on the compute node reads the shared path once to stage it; the inner `model run`/inference process never reads it, and the checkpoint never appears in the copy-home `rsync` targets, only in the staged inputs. `coperceive model inspect` shows the key as part of the manifest.
- Only the requested model's checkpoint is staged. `model run --slurm` therefore refuses a run that would also start a dependency (`depends_on`) which declares a checkpoint of its own, and says to run that model as its own job. Other models of the same manifest do not matter: a plugin may register several models that each declare a checkpoint (the OpenCOOD plugin has one per checkpoint family).

The file is the checkpoint the worker hashes: `hello.environment.checkpoint_path` names it and `checkpoint_md5` is its MD5 (the parent hashes it too, §Protocol), so the cache key changes when the file changes. A model without the key is staged exactly as before.

### Config overrides

Optional. A model that can run with changed values of its checkpoint's own config declares the option `config_overrides` (type `str`, default `""`, no `choices`), and the manifest then has `commands.config_overrides`; either one without the other is a manifest error. The option's value is a JSON list of `{"path": [key, ...], "value": value}`, the shape of a capsule experiment's `config.overrides`, in one canonical form: sorted keys, no spaces, the overrides sorted by path, non-ASCII letters written as themselves. `check_options` refuses any other text, and names the canonical form to write. A key of a path is a name (no `/`, `\`, `@` or control character); a value is a number, `true`, `false`, text or a list of these, and text holds no path, address, backslash, `@` or double quote; no path is given twice or inside another; at most 64 overrides and 2048 characters, the limit of one option value of a job spec. The empty text means none. Because the value is one text, the same overrides are the same bytes in the job line of both renderers, in `provenance.options` and in the cache key, so a run with overrides never reuses results cached without them.

The child receives the option in `configure`, like every option, and owns the meaning: it checks each override against its checkpoint's config, applies it, and refuses one it cannot honour with `configure_failed` (never drops it). `commands.config_overrides` is the same check before a run: the parent starts it once with the environment of §Environment of the child (its `cwd` and `{work_dir}` a temporary directory), writes one JSON object to its standard input, `{"options": {<effective options>}, "overrides": [{"path", "value"}, ...]}`, and reads one JSON object from its standard output within 120 s. Exit 0 with `{"config": "<where the base config was read, in the plugin's words>", "base_sha256": "<sha256 of the config file's bytes>" or null, "overrides": [{"path", "base", "value"}, ...]}`, one row per override in the order asked, with the base config's value as JSON; or exit 1 with `{"error": "<what to change>"}`. The parent makes a relative checkpoint path absolute before it starts the command, as for a run. `coperceive model overrides` prints that diff; `coperceive experiment plan` and `submit` (and `experiment grid`, once per model) run it before they write a job and compare `base_sha256` with the experiment's `config.base_sha256`. The option is for runs: `coperceive model train` refuses a non-empty value, because §Training changes a config with `--override`. The OpenCOOD plugin is the reference ([OpenCOOD](../models/opencood.md#config-overrides)).

### Training

Optional. A plugin that can train declares it in a top-level `train` block. `coperceive model train` then starts the block's command as a child process, and `coperceive model checkpoints` lists what it wrote. The training process does not speak the frame protocol of §Protocol: it gets arguments, writes files into the run folder, and its output is its own log. A run is limited in epochs (`--epochs`); a limit in training steps is not part of this version.

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `command` | list str | yes | | argv of the training entry, with the placeholders of §Commands. `{work_dir}` is the run folder. The parent appends the arguments listed below. |
| `needs` | list str | no | `[]` | Which of `config`, `train_root`, `validate_root` the entry needs. A named one must be given on the command line; one that is not named is refused when given. |
| `overrides` | list str | no | `[]` | Top-level sections of the training config that a run may change with `--override`. Names are `[A-Za-z0-9_]+`. |
| `resources` | map | yes | | `gpu` (bool, required), `cpus` (int, default 1), `memory_gb` (int, default 2): what the Slurm job asks for. The model's `resources.slurm_constraint` applies to the training job too. |
| `writes` | map | yes | | `checkpoints` and `curve`, below. |

`writes`:

| Key | Type | Required | Default | Meaning |
| --- | --- | --- | --- | --- |
| `checkpoints` | str | yes | | The file name of a checkpoint with `{epoch}` once, for example `net_epoch{epoch}.pth`, of `[A-Za-z0-9_.-]` characters: plain files directly inside the run folder, each written after that epoch. |
| `curve.train_line` | str | yes | | A regular expression (Python `re`, searched in each log line) for a training step, with the named groups `epoch` and `iteration` and, optionally, `of` (steps per epoch), each matching digits. Steps count from 1 within an epoch: a line whose step is 0 gives no point. |
| `curve.term` | str | yes | | A regular expression with the groups `name` and `value`, searched repeatedly after a step's match, up to the next step or validation match in the same line: one named value per match. |
| `curve.validation_line` | str | no | null | A regular expression for a validated epoch, with the groups `epoch` and `value`. Without it the curve has no validation points and no checkpoint is called best. |
| `curve.validation_metric` | str | no | `loss` | `[a-z0-9_]+`. The name under which the validation value is written. |
| `curve.better` | str | no | `lower` | `lower` or `higher`: which validation value is better. |
| `curve.epoch_base` | int | no | `1` | `0` or `1`: what the log counts its first epoch as. The [curve file](training-curve.md) always counts from 1. |
| `package.files` | list str | no | `[]` | The files of the run folder (names of `[A-Za-z0-9_.-]` characters, each once) that `coperceive model package` writes into the archive beside one checkpoint, before it. Without a `package` block a checkpoint cannot be packaged. |
| `package.checkpoint_format` | str | no | null | `zip`: a whole checkpoint is a zip archive, so `model package` reads its directory and checks every member's checksum and refuses one that fails as not whole (still being written, or cut off). Without it only an empty checkpoint is refused. Nothing is loaded or unpickled. |

A log line is the text between two line ends or carriage returns; a line over 8 KiB is skipped. A line can hold more than one point (a progress bar that ends without a line end is followed by the next sentence of the log in the same line): every match of `train_line` and `validation_line` in it is read once, in the order of the text, and a match that overlaps an earlier one is not read (at the same place the step is read). The expressions are compiled when the manifest is read; one that does not compile or lacks a group is a manifest error.

The parent appends these arguments to `command`, in this order, each value as one argv element (paths are absolute):

```text
--run-dir DIR                  always: the run folder <out>/<run-id>, created by the parent
--config FILE                  when given
--train-root DIR               when given
--validate-root DIR            when given
--epochs N                     when given: stop after N epochs in all, finished ones included
--seed N                       when given
--override KEY=VALUE ...       one pair per override: KEY is a dotted path under a section of
                               `overrides`, VALUE a number, true or false
--resume-from CHECKPOINT       when resuming; always last
```

A resumed run differs from the first run in the last pair only. The entry checks what only it can check (that an override's key exists in the config and keeps its kind, that the checkpoint can be continued) and exits non-zero with a message on its standard error when it refuses.

The child's environment and working directory are those of §Environment of the child, with these differences. The variables named in `environment.secrets` are not passed, because the child's output is written to the log as it is. `PYTHONUNBUFFERED=1` is set, so that the log grows while the training runs. `cwd` is the run folder. Standard output and standard error both go to `<run folder>/train.log`, which is appended to on a resume. On an interrupt or `SIGTERM` the parent sends `SIGTERM` to the child's process group, then `SIGKILL` after 10 seconds. A second interrupt or `SIGTERM` changes nothing.

Example (the OpenCOOD plugin):

```yaml
train:
  command: ["{python}", "{plugin_dir}/opencood_train.py", "--model", "{model}", "--trust-pickle", "{option:trust_checkpoint_pickle}", "--code-dir", "{option:code_dir}", "--code-package", "{option:code_package}", "--code-build", "{option:code_build}"]
  needs: [config, train_root, validate_root]
  overrides: [train_params, optimizer, lr_scheduler]
  resources: {gpu: true, cpus: 8, memory_gb: 32}
  writes:
    checkpoints: "net_epoch{epoch}.pth"
    curve:
      train_line: '\[epoch (?P<epoch>[0-9]+)\]\[(?P<iteration>[0-9]+)/(?P<of>[0-9]+)\]'
      term: '\|\| (?P<name>[A-Za-z][A-Za-z0-9 _]{0,40}): (?P<value>[-+0-9.eE]+|nan|inf)'
      validation_line: 'At epoch (?P<epoch>[0-9]+), the validation loss is (?P<value>\S+)'
      validation_metric: loss
      better: lower
      epoch_base: 0
    package:
      files: [config.yaml]
      checkpoint_format: zip
```

`coperceive model package` writes the archive `<to>/<run-id>-<checkpoint name without its suffix>.zip`: the `package.files` in their order, then the checkpoint, each at the top of the archive, stored without compression, with the time 1980-01-01 00:00 and the mode 644, so the same files give the same bytes. It writes `<run-id>-<checkpoint name without its suffix>.provenance.json` beside it (format `coperceive-packaged-checkpoint`, version 1): `plugin`, `model` (the curve file header's), `run_id`, `experiment_id` and `job_id` (of a training that `experiment train` submitted, else `null`), `chosen` (`best` or `named`) with its `reason`, `metric` and `better`, `checkpoint` (`file_name`, `epoch`, `size_bytes`, `sha256`, `validation`), `files` (`file_name`, `sha256`), `archive` (`file_name`, `size_bytes`, `sha256`, `md5`, `members`) and `created_utc`. It holds no path.

## Protocol

### Framing

UTF-8, one JSON object per line, `\n` terminated, no embedded newlines. Parent to child on the child's stdin; child to parent on the child's stdout. The child's stderr is free text and is copied to `<work_dir>/plugin.log`. A line that is not a JSON object with a string `type` is a protocol violation (§Errors). Lines over 16 MiB are a violation. Binary frames (`type: blob`) are reserved and not valid in version 1.

Every message has `type` (str) and `protocol` (int, `1`).

### Messages

**`hello`** (child, first line, within `frame_timeout_s` of start):

```json
{"type": "hello", "protocol": 1, "plugin": "griffin", "version": "0.1.0",
 "models": ["vehicle-side", "drone-side"], "capabilities": {"live": true, "cancel": true, "max_inflight": 1},
 "environment": {"python": "3.8.20", "torch": "1.9.1+cu111", "checkpoint_md5": "1201f5692e390a75e5b5ab0efa0cae19"},
 "git_commit": "9c02ba4a"}
```

`environment` is a flat map of strings. It must change whenever the child's outputs would change for the same inputs (framework versions, checkpoint digests); its `checkpoint_md5` key is required, must be 32 lowercase hexadecimal characters, and is part of the cache key (§Cache). A `hello` without it, or with any other form, is rejected as `bad_message` with the key path `message.environment.checkpoint_md5` (the maintainer, 2026-10-18). A model without weights reports the MD5 of whatever fixes its outputs, for instance its own worker source file; the fake plugin does that. `checkpoint_path` names that file (absolute): the parent hashes it itself and refuses a `hello` whose digest disagrees (a protocol violation), and on a rerun it recomputes the cache key from the file on disk, re-hashing only when the file's size or mtime differs from the record in the previous run's `provenance.checkpoint`; the digest in an old `run.json` is never trusted by itself (the maintainer, 2026-10-18). Without `checkpoint_path` the parent cannot verify a rerun and starts the child every time. `git_commit` is optional.

One more optional key, `code_commit`, is the full commit (40 lowercase hexadecimal characters) of the code folder the child imports its model code from, after the child checked that folder; `null` means the child imports the package installed in its environment. A child that cannot tell, or whose code folder failed its check, leaves the key out (absent and `null` differ, as for `trained_with_noise`). Any other value is rejected as `bad_message`. The OpenCOOD plugin gets the folder before `configure` through `{option:code_dir}` in its command, checks it without importing anything, and checks it again before every import, so the boxes of the run come from that commit. The protocol version stays 1.

**`configure`** (parent, once per scene):

```json
{"type": "configure", "protocol": 1, "model": "vehicle-side", "scene_id": "Town03-000",
 "agents": [{"agent_id": "vehicle", "agent_type": "vehicle"}], "source": "single",
 "options": {}, "work_dir": "/local/627093/work/run", "scene_dir": "/local/627093/scenes/Town03-000",
 "raw_root": "/local/627093/raw", "artifacts": {"drone-side": {"track_query": "/local/627093/work/artifacts/drone-side/track_query"}},
 "device": "cuda:0", "sensors": [{"agent_id": "vehicle", "sensor_id": "front", "modality": "camera",
   "body_from_sensor": {"qw": 1, "qx": 0, "qy": 0, "qz": 0, "tx": 0, "ty": 0, "tz": 0},
   "image_width_px": 1920, "image_height_px": 1080, "fx": 960.0, "fy": 960.0, "cx": 960.0, "cy": 540.0}],
 "samples": [1118500000, 1118600000]}
```

`samples` is the full ordered list of times the parent will request, so a `sequence` model can plan. `raw_root` and `artifacts` are present only when the model declares them. Ground truth is never sent.

One more optional key, `faults`, is present only when the run applies a fault spec and the model declares a non-empty `inputs.frame_inputs`: `"faults": {"format_version": 2, "ego_agent_id": "vehicle"}`. `format_version` is the version of the fault spec (1 or 2). `ego_agent_id` is the agent the parent leaves untouched in this scene (§Frame inputs and faults). A child that treats another agent as its ego must answer `error` with code `unsupported` and say which agent it would use, because the faults would otherwise change its own ego. The spec itself is not sent: the frames already carry its effect.

Another optional key asks the child to capture something beside its boxes. `"capture": {"features": {"max_bytes": 268435456, "format_version": 2}}` asks for feature maps, gives the bytes still free in the run's budget, and says the highest version of the [feature format](feature-capture.md#versions) the parent reads; without `format_version` that is 1. The key is absent unless the run was started with `--capture-features`. A child that does not know it and ignores keys it does not know, as both plugins in this repository do, answers as before; a child that rejects keys it does not know refuses the scene, which only a run with that option can cause.

**`configured`** (child): `{"type": "configured", "protocol": 1, "scene_id": "Town03-000"}`, with an optional `timings` map of non-negative seconds the child measured while setting up, e.g. `"timings": {"conversion_s": 98.0, "inference_s": 587.0}`. `conversion_s` is one-off work before the first frame and `inference_s` the model's own time over the whole scene set; a child that sets up scene by scene reports them on the `configured` of the scene that did the work (the parent sums what it receives). A child that measures nothing omits the key (the maintainer, 2026-10-19).

Two more optional keys describe evaluation noise, e.g. `"eval_noise": "none", "trained_with_noise": {"async": true, "async_mode": "sim", "loc_err": true, "xyz_std": 0.2, "ryp_std": 0.2}`. `eval_noise` is a string naming the noise in the inputs the child evaluated (`"none"`: frames were evaluated noise-free). A child that was sent `configure.faults` reports the fault spec's format name, `"coperceive-fault-spec"`, in place of `"none"`: the frames it evaluates carry the parent's faults, and the spec itself is in `provenance.perturbation`. `trained_with_noise` is `null` or a flat object whose values are booleans, numbers or strings: what the checkpoint says it was trained with (the OpenCOOD plugin copies its config's allow-listed `wild_setting` keys; a key the checkpoint does not carry is absent and means unknown). An **absent** key and **`null`** differ: absent means the child does not report it; `null` means the child reports that the checkpoint states nothing. Any other type for either key is rejected as `bad_message`. A child that reports them sends them on every `configured`; the parent keeps the latest values for the run (§Provenance). The protocol version stays 1.

One more optional key says what was loaded: `"loaded_model": "point_pillar_cobevt"` is the model the child loaded, in its own words (the OpenCOOD plugin sends the model its checkpoint's config names, the name its `plugin.log` line `loaded:` shows). A model key is only a label: a checkpoint of another architecture can run under it, and this key is how the run records it. A string, `null` (the child does not know which model it loaded) or absent; `null` is recorded as an absent key is. Any other type is rejected as `bad_message`. The protocol version stays 1.

A child that was asked to capture answers with a `capture` key, e.g. `"capture": {"features": {"state": "on", "reason": ""}}`. `state` is `on`; `unavailable` (this model cannot be captured, and `reason` says why); `budget` (the byte budget is used up); or `failed`. A `configured` without the key after a request means the plugin does not support capture. Every state but `on` ends capture for the run: the parent stops asking, and the run goes on.

**`frame`** (parent):

```json
{"type": "frame", "protocol": 1, "id": 17, "scene_id": "Town03-000", "time_us": 1118500000,
 "poses": {"vehicle": {"qw": 1, "qx": 0, "qy": 0, "qz": 0, "tx": 12.5, "ty": -3.0, "tz": 0.2}},
 "images": [{"agent_id": "vehicle", "sensor_id": "front", "path": "/local/627093/scenes/Town03-000/vehicle-side/camera/front/000000.png"}],
 "points": [{"agent_id": "vehicle", "sensor_id": "lidar_top", "path": "/local/627093/work/run/inputs/17/vehicle-lidar_top.bin", "count": 2929, "layout": "xyzi_f32le"}]}
```

`id` increases by one per frame within a run. `poses` has every agent that has a pose at `time_us` (world from body). `images` lists the sensors of §Inputs that have a recorded file; `points` lists lidar sweeps the parent extracted from the scene's `points.bin` into `inputs/<id>/`. Missing files are omitted, not invented.

A frame of a run with a fault spec, sent to a model that declares a non-empty `inputs.frame_inputs`, has one more key:

```json
"faults": {"format_version": 2, "agents": {"vehicle": {"delay_us": 0}, "uav": {"delay_us": 200000}}}
```

`agents` has one entry for every agent in `poses`. `delay_us` is the frame's `time_us` minus the time of the sample whose pose and sensor data were sent for that agent, in microseconds: 0 for the ego and for an agent that is not delayed, and never negative. The poses, images and points of the frame already are the faulted ones; the object only tells the child how old each agent's data is, for a model that takes the delay as an input. An agent that the fault spec removed from the frame has no pose and no entry. No other frame has the key, and such a frame is byte for byte what it was before the key existed.

**`result`** (child):

```json
{"type": "result", "protocol": 1, "id": 17, "boxes": [
  {"agent_id": "vehicle", "source": "single", "category": "car", "score": 0.81, "track_id": null,
   "center": [20.1, -4.2, 0.9], "size_lwh": [4.5, 1.9, 1.6], "quaternion": [0.99, 0, 0, 0.12], "frame": "world"}],
 "artifacts": ["det_pkl"]}
```

Each box becomes a `PredictionBox` and passes the same checks as an import: finite numbers, positive sizes, unit quaternion within `1e-6`, `frame` in `{body, world}`, `source` in `outputs.sources`, `agent_id` an agent of the scene, `time_us` (the frame's) a pose time of that agent (`validate_boxes`). A frame may return no boxes. `artifacts` names files the child finished under `artifacts/`.

While feature capture is on, `artifacts` also names the frame's two files by their bare file names, `<time_us>.features.bin` and `<time_us>.features.json`; the child has written them, whole, into `<work_dir>/artifacts/<model>/features/<scene_id>/`. The parent accepts exactly those two names for the frame's own time and builds every path itself: it reads the two files from that one folder only (regular files, no link in the folder or the file), checks them against the format and the byte budget, and moves them into the run folder. Any other name with those endings, or a file that fails a check, ends capture for the run and is never copied. `features` is therefore a reserved name under `artifacts/<model>/` while capture is on: `model run --capture-features` refuses a model whose manifest declares an artefact of that name in `outputs.artifacts`. A `result` may carry a `capture` key as in `configured`, once, on the frame at which the child stopped capturing (`budget` or `failed`). A run without `--capture-features` has none of these keys or names.

One more optional key, `transmitted`, gives the bytes of features each agent sent to the fusing agent in this frame, as the child counted them: `{"bits": 8, "layers": [...], "receiver": "650", "agents": {"641": 67616}}` ([transmitted features](transmitted-features.md)). A child reports it when one of its own options asks for it (the OpenCOOD plugin's `transmit_bits`); the parent asks for nothing. A frame that was not measured has no key: a size is never reported as zero. The parent checks every value and writes the scene's `transmitted.json`; an object that does not follow the format ends the run as `partial` with a `plugin_error`.

**`progress`** (child, any time): `{"type": "progress", "protocol": 1, "id": 17, "fraction": 0.4, "text": "loading checkpoint"}`. `id` and `fraction` optional.

**`error`** (child):

```json
{"type": "error", "protocol": 1, "id": 17, "code": "frame_failed", "message": "CUDA out of memory"}
```

`id` is null when the error is not about a frame. Codes: `unsupported` (model, option or input the child cannot serve), `configure_failed`, `frame_failed`, `cancelled`, `bad_message` (the child could not parse a parent line), `internal`.

**`cancel`** (parent): `{"type": "cancel", "protocol": 1, "id": 17}`; `id` null cancels everything outstanding. The child answers each cancelled frame with `error` code `cancelled`.

**`bye`** (parent): `{"type": "bye", "protocol": 1}`. The child exits 0 after it.

### Ordering

1. The child's first line is `hello`. The parent checks `protocol`, that the requested model is in `models`, and that `capabilities.max_inflight >= 1`.
2. The parent sends `configure`; the child answers `configured` or `error` before anything else.
3. The parent sends at most `min(capabilities.max_inflight, resources.max_inflight)` frames beyond the last answered one. Frames of one scene are sent in increasing `time_us`; a `sequence` model may rely on that. The child answers in request order, one `result` or one `error` per `id`.
4. A new scene is a new `configure`; the child discards per-scene state.
5. `bye` ends the session. A child that does not exit within `grace_s` is SIGTERM'd, then SIGKILL'd after another `grace_s`.
6. Anything the parent did not expect (an unknown `type`, an `id` it did not send, a second `hello`) is a protocol violation: the parent sends `bye`, kills on schedule, and exits 3.

## Environment of the child

The child's environment is built from an empty map:

- Copied from the parent when present: `PATH`, `HOME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TMPDIR`, `CUDA_VISIBLE_DEVICES`, `CUDA_HOME`, `NVIDIA_VISIBLE_DEVICES`.
- Copied when the manifest says `inherit_ld_library_path: true`: `LD_LIBRARY_PATH`.
- Copied when present and named in `environment.secrets`: those variables. Their values never appear in any file the parent writes or any message it logs.
- Set by the parent: `PYTHONNOUSERSITE=1`, `PYTHONPATH={plugin_dir}`, `COPERCEIVE_MODEL_WORK={work_dir}`, `COPERCEIVE_MODEL_PROTOCOL=1`.

`cwd` is `{work_dir}`. `shell` is false. The argv is `commands.batch` (or `live`) with placeholders substituted; a placeholder outside the set, or a `{` left over, is a manifest error at load time.

## Working directory

The parent creates `{work_dir}` and gives it to the child in `configure.work_dir`:

```text
<work_dir>/
  inputs/<frame id>/            sweeps the parent extracted for that frame; deleted after the result
  artifacts/<model>/<name>/     what the child writes for depends_on consumers; kept
  artifacts/<model>/features/<scene_id>/   a captured frame's two files, until the parent has moved them
  plugin.log                    the child's stderr
  parent.log                    the parent's protocol log, secrets redacted
```

`model run` puts `{work_dir}` under `<out>/.work/<run_id>/` unless `--work DIR` says otherwise; inside a Slurm job the emitter sets `--work /local/$SLURM_JOB_ID/work`. The scene directory and the raw root are given read-only in intent; the parent resolves every path it sends through `confine` against the scenes root, the raw root or a `--media-root`, as the image route does.

## Provenance in `run.json`

`run.json` gains one optional key, `provenance`, a JSON object. Readers that do not know it ignore it (`RunMeta.from_json` ignores unknown keys).

| Key | Type | Meaning |
| --- | --- | --- |
| `plugin` | str | Manifest `name`. |
| `plugin_version` | str | Manifest `version`. |
| `model` | str | The `models` key that ran. |
| `manifest_sha256` | str | SHA-256 of the manifest file bytes. |
| `environment` | map str → str | `hello.environment`. |
| `checkpoint` | object or null | `{path, size, mtime_ns, md5}` of the file `hello.environment.checkpoint_path` names, hashed by the parent. A rerun reuses `md5` only while `size` and `mtime_ns` are unchanged. A rerun that skips every scene keeps this record and `environment` as they were, also when the file is gone (a job reads a copy in its scratch folder). It then also keeps `eval_noise`, `trained_with_noise`, `loaded_model` and `code_commit`; the first three are left out when the file is there with other content. |
| `git_commit` | str or null | `hello.git_commit`. |
| `coperceive_version` | str | `coperceive/adapters/ingest.py` `coperceive_version()`. |
| `coperceive_commit` | str or null | The commit (40 lowercase hexadecimal characters) of the coperceive code that made the finished scenes of the run folder: the commit checked out where coperceive was imported from, or the one pip built the installed package from when it was installed from a git address. `null` means not known: a package installed any other way or a copy without `.git` (it has only `coperceive_version`), a machine without git, a checkout that git refuses because another account owns it, or no answer from git within 2 seconds. To have the commit recorded, run from a checkout your own account owns, on a machine that has git. The commit of another repository that holds the environment or a copy of the package is never taken. A command that only skips finished scenes keeps what the stored record says. When some finished scenes stay from an earlier command, the value is there only when the stored record names the same commit; a scene from the cache counts for both the command that read it and the one that computed it, so the value is there only when the cache entry names the same commit as well. The code is looked at once, at the first run of the process: when a checkout is updated while a sweep runs, later cells can start newer plugin code than the commit named here. A Slurm job sees only its own scenes and its record replaces the one in the folder, so after a job that added scenes to a folder the value is the job's. Absent in a run of a coperceive that did not record it. No comparison reads this key or the next one: they are no part of the cache key, of what a rerun of a run id is refused for, or of what two runs are compared on. |
| `coperceive_changed` | bool or null | Whether files under `coperceive/` or `plugins/` of that checkout differed from the commit, new files that git does not ignore included. `null` when that is not known: no commit, an installed package, or no answer from git within 5 seconds. |
| `host` | str | `socket.gethostname()`. |
| `gpu` | str or null | GPU model name (from `hello.environment.gpu`, or `nvidia-smi` when `CUDA_VISIBLE_DEVICES` is set); null on CPU (the maintainer, 2026-10-19). |
| `started_utc`, `ended_utc` | str | ISO 8601 `Z`. |
| `status` | str | `complete` or `partial`. It says `partial` from the first finished scene on and `complete` only once the run has ended, so a run that was killed stays `partial`. |
| `completed_scenes` | list str | Every finished scene of the run folder, sorted: the scenes whose `boxes.parquet` this invocation wrote or found there, selected or not. A scene that failed in this invocation is left out, also when it keeps the boxes of an earlier one. A Slurm job sees the finished scenes of the run folder too, but not with `--force`: then only the scenes it runs itself. |
| `reason` | str or null | For `partial`: `timeout`, `cancelled`, `plugin_error`, with the message. `cancelled` also stands for a run that has not ended yet or was killed. |
| `options` | map | The effective options after defaults (every required option has a value, or the run never starts). They hold for every finished scene of the run folder but those in `scenes_with_other_settings`. |
| `scenes_with_other_settings` | list str | Only when there are any: the finished scenes that this record does not describe, sorted: an earlier command made them with another `model`, other `options`, another `perturbation` or another `repair`. `--force` leaves them behind when it runs only some scenes, or when a forced scene fails and keeps its earlier boxes. Only the last record is kept, so a scene stays named when the settings change back. `model run` refuses to skip such a scene; `--force` runs it again. |
| `cache_hits`, `frames_run` | int | Scenes served from the cache, frames the child answered, in this invocation. |
| `boxes_written` | int | Rows written to `boxes.parquet` by this invocation, cached scenes included. A scene with no rows gets no `boxes.parquet`, so a job checks for one only when this is above zero (the app's Slurm job does, ADR 0021). |
| `timings` | map | Measured by this invocation: `staging_s`, the rsync wall time the Slurm job measured and passed as `--staging-seconds` (the parent owns staging; 0 outside a Slurm job); `conversion_s` and `inference_s`, as the child reported them in `configured` (absent when it reported none); `per_sample_s`, **inference only**: `inference_s` over the frames the child answered (a child that reports nothing gets the whole wall time over its frames, and the emitter ignores such a run); `wall_s`. The Slurm emitter of the next run of the same plugin and model reads `staging_s + conversion_s + per_sample_s × samples` from the newest run that has `inference_s`, in place of the manifest's estimates, and never the whole worker time over the samples (the maintainer, 2026-10-19). |
| `dependencies` | map | `{<model>: {<artifact>: <path>}}` for every `depends_on` entry that was used; `{}` otherwise. |
| `slurm_job_id` | str or null | `$SLURM_JOB_ID` when set. A command that only skips finished scenes (scoring a sweep whose cells a job brought home) keeps this and `slurm_array` as they were: they name the job that made the boxes. |
| `slurm_array` | object or null | Only for a run made in a Slurm job. `{"job_id": "<digits>", "task_id": <int>}` when that job was a task of a job array (`$SLURM_ARRAY_JOB_ID` and `$SLURM_ARRAY_TASK_ID`), `null` when it was a single job. Absent in a run made outside Slurm, and in one written by a coperceive that did not record it, which then does not say whether an array made it. A capsule of the run reads it to find the task's job spec. |
| `agents` | list str or null | The agent ids given with `--agents`, sorted and each once; null when the run was made without it, so every agent of a type in the model's `inputs.agents` ran. Present only when it holds for every finished scene of the run folder. Absent means unknown: the run was written by a coperceive that did not record the agents, or its scenes were made with different `--agents` (`--force` on some of its scenes only, or a forced scene that failed and kept its earlier boxes). The `run.json` of a Slurm job replaces the one in the run folder, and a job with `--force` sees only the scenes it runs itself. `run --slurm` therefore refuses a folder whose finished scenes were written with other agents. Three cases remain in which the list may not hold for every scene: a job planned with `--force`, after a warning, without `--agents` into a folder that does not record its agents; two jobs of one run id with different agents that were both planned before either came home; and a robustness sweep that continues a cell of which `run --force` wrote only some scenes with other agents, because a cell without the record is taken as made with the sweep's agents. |
| `source` | str | The entry of the model's `outputs.sources` the run was asked for: `--source`, or the first one. Present, absent and refused by the same rules as `agents`. A model with one source is the exception: its boxes can have no other, so an earlier run without the record is not unknown. |
| `eval_noise` | str | Only when the child reported `eval_noise` in `configured`: the latest value it reported (`"none"`, or `"coperceive-fault-spec"` from a child that was told the run applies a fault spec). Absent otherwise. |
| `perturbation` | object | Only for a run with a fault spec: the recorded spec ([Perturbations](perturbations.md)). |
| `repair` | object | Only for a run with `--repair`: `{name, version, options}` of the repair method, the options with their defaults filled in ([Repair methods](repair-plugin.md)). It is part of the cache key. |
| `trained_with_noise` | object or null | Only when the child reported `trained_with_noise` in `configured`: the latest value it reported, `null` included. Absent otherwise; never filled in for a child that did not report it. A rerun served entirely from the cache keeps both keys from the stored `provenance` when the stored checkpoint digest still verifies; `eval_noise` is kept only when the stored run also recorded the same `perturbation` as this one (both none, or equal objects), because it describes the frames of a run and not the checkpoint. Otherwise `eval_noise` is absent. |
| `loaded_model` | str | Only when the child reported `loaded_model` in `configured`: the latest value it reported. Absent otherwise. A rerun served from the cache keeps it from the stored `provenance` when the stored checkpoint digest still verifies, as it keeps `trained_with_noise`: both belong to the checkpoint. |
| `plugin_python` | str | Only when the run was given `--plugin-python`, or took the interpreter recorded beside its code folder (models with a `code` key): that interpreter path, exactly as given. Absent otherwise; the interpreter then came from the manifest's `environment`. |
| `code_commit` | str or null | Only when the child's `hello` carried `code_commit`: that value (`null`: the environment's own package). Absent otherwise. A run that starts no child, its scenes all served from the cache, keeps it from the stored `provenance` when the stored run had the same effective options (the code folder is one of them). |
| `feature_capture` | object | Only for a run that asked for feature capture, or whose folder still holds a scene listed by an earlier invocation that did: `status` (`complete`, `partial` or `unavailable`), `reason`, the byte budget, the bytes and frames stored, and one entry per scene with its index, size, SHA-256, `status` and `reason` ([feature capture](feature-capture.md)). It covers the whole run folder, not one invocation. Absent otherwise. It never changes the run's own `status`. |
| `transmitted_features` | object | Only for a run folder with a scene whose child reported `result.transmitted`: one entry per such scene with its sizes file, SHA-256, bit width, measured frames and bytes ([transmitted features](transmitted-features.md)). Absent otherwise. |

`model` in `run.json` is `"<plugin> <model> <version>"`; `notes` is the licence `notice`, then `citation`, then the manifest `notes`, joined with ` | `. `score_note`, `categories` and `sources` are the model's `outputs`.

## Partial runs

`model run` that gets a TERM or an INT (Ctrl-C, a cancel, or the signal a Slurm job asks for before its time limit) ends its child, writes `run.json` as `partial` and exits with 4. The finished scenes stay; the scene it was in is not written. The same command without `--force` runs the others. `run.json` and each `boxes.parquet` are replaced in one step, so a run that is killed leaves no part of a file.

A run whose `provenance.status` is `partial` is evaluated on its finished scenes only. `eval run` writes `run_status: "partial"` and `missing_scenes` (the selected scene ids without `boxes.parquet`) into every `metrics.json` it writes for that run; `eval report` and `eval compare` print `partial: N of M scenes` under the title. A complete run writes `run_status: "complete"` and no `missing_scenes`. (the maintainer, 2026-10-18.)

## Cache

Location: `<predictions root>/<run_id>/cache/<plugin>/<model>/<checkpoint_md5>/<scene_id>/`. The key is those four values: the manifest `name`, the `models` key, `hello.environment.checkpoint_md5` (required, 32 lowercase hex characters; a model without weights hashes its own code) and the scene id. `cache` is a reserved child name of a run directory; readers of predictions format 1 skip it when they enumerate scenes, and `check_scene_id` refuses it.

Contents of a scene's directory:

- `result.json`: `{"manifest_sha256": "…", "options": {…, "run.agents": ["…", …]}, "scene": {"sensors": "…", "labels": "…"}, "environment": {…}, "inputs": [{"path": "…", "size": n, "mtime_ns": n}, …], "rows": [<result rows of every frame, in time order>], "coperceive_commit": "…", "coperceive_changed": false, "written_utc": "…"}`. `inputs` lists every image, sweep and raw file the scene's frames referenced, sorted by path, relative to the scenes root or the raw root. `scene` is the fingerprint of the scene the entry was computed from ([the recorded scene](predictions.md#the-recorded-scene)). `coperceive_commit` and `coperceive_changed` name the coperceive code that computed the entry (§Provenance); no lookup compares them, and an entry without them is used as before.
- the artefacts the model declared in `outputs.artifacts`, copied from `<work_dir>/artifacts/` for that scene (Griffin: `track_query/`, `det_pkl`, `det_json`).

Rules: the parent looks a scene up before `configure`; an entry whose `manifest_sha256` and `options` equal the current ones (`options` holds the effective options and, beside them, `run.agents`, the agents the scene was run for in scene order, and the fault spec and the repair when the run has them) is written to `boxes.parquet` without running the scene and counts in `provenance.cache_hits`; an entry that differs in either is ignored and overwritten after the scene runs; so is an entry whose `scene` differs from the scene as it is now, or that has none (an earlier coperceive wrote it), and `run` then prints one line for the scene. Both digests of `scene` count here, because a child is sent the scene's folder and the parent cannot see what it reads there; an entry without `run.agents`, written by an earlier coperceive, is never used, because nothing in it says whether it holds all agents or some; for a model with several sources `options` also holds `run.source`, the source it was asked for, and an entry without it is not used either; an entry whose rows fail validation on read is deleted and the scene runs again. The parent writes an entry only after the scene's rows passed validation. `--no-cache` neither reads nor writes. With `--capture-features` no scene is served from the cache, because features come only from a model that runs; the entry is still written, without the names of the frame's feature files. A `depends_on` artefact is read from the dependency model's cache directory of the same run, or of the run `--artifacts DIR` names. `coperceive model cache prune --out ROOT [--run-id ID] [--plugin NAME] [--model NAME]` deletes the matching cache directories and prints the count.

## CLI

```text
coperceive model list [--json]
coperceive model inspect <plugin> [--manifest FILE]
coperceive model check <plugin> [--manifest FILE] [--model NAME] [--keep]
coperceive model overrides <plugin> [--manifest FILE] [--model NAME] [--option k=v ...]
    [--plugin-python PATH] [--json]
coperceive model run <plugin> --scenes ROOT --out PREDICTIONS --run-id ID
    [--manifest FILE] [--model NAME] [--agents a,b] [--source NAME] [--scene-ids a,b]
    [--raw-root DIR] [--media-root DIR ...] [--artifacts DIR | --no-auto-dependencies] [--option k=v ...]
    [--frame-timeout S] [--run-timeout S] [--no-cache] [--hash-inputs] [--work DIR] [--force]
    [--capture-features [--capture-max-bytes BYTES]]
    [--slurm [--submit]]
coperceive model train <plugin> --out RUNS --run-id ID [--manifest FILE] [--model NAME]
    [--config FILE] [--train-root DIR] [--validate-root DIR] [--epochs N] [--seed N]
    [--override KEY=VALUE ...] [--option k=v ...] [--resume-from CHECKPOINT]
    [--slurm --slurm-time HH:MM:SS [--stage-data] [--submit]]
coperceive model checkpoints <plugin> --out RUNS --run-id ID [--manifest FILE] [--json]
coperceive model curve <plugin> --out RUNS --run-id ID [--manifest FILE] [--points N] [--json]
coperceive model package <plugin> --out RUNS --run-id ID --to DIR [--manifest FILE] [--checkpoint FILE_NAME] [--reuse]
coperceive model cache prune --out ROOT [--run-id ID] [--plugin NAME] [--model NAME]
coperceive model clone --url URL --commit COMMIT --package NAME [--python PATH] --results-root DIR [--run]
coperceive model build --code-dir DIR --setup PATH [--python PATH] [--run]
coperceive serve ... --model <plugin> [--model-name NAME] [--manifest FILE] [--eval-config FILE]
```

`list` prints `name  source  location` per plugin, as `adapters list` does, and under each plugin one indented line per model in manifest order: the model key and, for a model with a `zoo` block, `dataset  fusion  method  modalities  title` in aligned columns (modalities joined by commas). A model without the block is its key alone. A plugin whose manifest cannot be read gets one indented line, `manifest not read: <reason>`, and the other plugins are still listed. Reading a manifest imports the plugin's entry point, so whatever a plugin prints while it is imported goes to stderr.

`list --json` prints one document for programs (the desktop app reads it): `{"format": "coperceive-model-list", "format_version": 1, "plugins": [...]}`. Each plugin has `name`, `source`, `location`, `manifest` (the resolved manifest path, or null with the reason in `error`), `modules` and `models`, a map from model key to `gpu`, `cpus`, `memory_gb`, `options` (the option names, sorted), `depends_on`, `transient_artifacts`, `slurm_constraint`, `seconds_per_sample`, `staging_seconds`, `conversion_seconds`, `raw_inputs` and `checkpoint_option` (the option the `checkpoint` block names, or null without the block). A model with a `zoo` block also has `zoo`: `{"title", "dataset", "fusion", "method", "modalities", "eval_noise", "trained_with_noise"}`, where `modalities` repeats `inputs.modalities` and the rest are the block's values (`trained_with_noise` is an object or null). A model without the block has no `zoo` key, so a reader treats a missing key as "not stated". The document is written with sorted keys, so the order of the entries of `models` is alphabetical and carries no meaning: the manifest's order is in the plain listing only, and a reader that shows models orders them itself (for example by `zoo.title`). Keys are only ever added to this document within format version 1; a reader ignores keys it does not know.

`inspect` prints the validated manifest as YAML plus the resolved interpreter path, or the reason it cannot be resolved. `overrides` runs `commands.config_overrides` once (§Config overrides) with the model's effective options and prints `config overrides, checked against the checkpoint's own config (<config>, sha256 <hex>):` and one line `  <path joined with dots>: <base as JSON> -> <value as JSON>` per override, then `  checked again when the job loads the model: a value that the config's own parser computes is refused then` (`none: the run uses the checkpoint's own config` for none); `--json` prints `{"format": "coperceive-config-overrides", "format_version": 1, "config", "base_sha256", "overrides": [{"path", "base", "value"}]}`. A model without the option, or overrides the plugin refuses, exit 1 with the plugin's message. `run` prints one line per scene (`scene <id>: <frames> frames, <hits> cached, <boxes> boxes`), then `wrote <out>/<run_id>` and `scenes N frames M cached C boxes B`. `--slurm` prints the sbatch path and its text; `--submit` runs `sbatch` and prints the job id. `--model` is required when the plugin has more than one model, unless one of them is keyed `default`, which is then chosen (the convention of ADR 0011 decision 1; the maintainer, 2026-10-18). For a model with `depends_on`, the dependency model is run first, as a run of its own named `<run_id>-<model>` (its own boxes and provenance) in the same work directory, and its artefacts stay under `<work_dir>/artifacts/<model>/<name>/` unless `--artifacts DIR` names an earlier run or `--no-auto-dependencies` turns the missing artefact into an error. A resumed run whose stored `provenance.manifest_sha256` differs from the current manifest is refused without `--force`. So is one whose finished scenes were written with other `--agents` (the message names both lists), and a run given `--agents` whose folder does not record its agents; a run without `--agents` into such a folder keeps the finished scenes and prints a warning. `--slurm` makes the same check on `<out>/<run_id>` before it writes the script, and there `--force` does not lift the refusal, because the job cannot see the scenes of that folder. The same holds for another `--source`, another effective option (`--option`) and another fault spec (`--perturb`); the message names what differs, old and new. Values are compared as the option's type, so `1` and `1.0` of a float are equal; the checkpoint option is compared by the file's MD5 and not by its path, because a job records the copy in its scratch folder; an option the manifest gained since the run is no difference while it has its default (only `--slurm` meets this, because a changed manifest is refused first without it). A folder without such a record (imported boxes) is refused when an option or a fault is given. `--slurm` checks the repair too. A finished scene that was prepared again since is refused as well: its `boxes.parquet` records another `sensors` digest than the scene has now, or no scene at all, in which case it is not known ([the recorded scene](predictions.md#the-recorded-scene)). Other labels alone are no reason to refuse. `--slurm` checks this for the scenes of the job. An `--agents` list without an id (`--agents ,`) is refused; an empty name between two ids is ignored. The dependency is resolved only when the run needs a child: a run served entirely from the cache runs no dependency. A path reaches the child only through `configure.artifacts` (`{model: {name: path}}`), never through a directory the two children happen to share; a cached dependency whose transient artefact is gone is run again with the cache bypassed. An artefact that is already in the work directory is used only when `<run_id>-<model>` computed every selected scene as it is now. Otherwise the dependency runs again, with `--force` with the cache bypassed; without `--force` its run is refused like any other when a finished scene of it was prepared again. With `--no-auto-dependencies` such an artefact is an error. What `--artifacts DIR` names is not checked. The Slurm emitter stages the dependency's raw files, adds its time (the sum of each model's staging, conversion and per-sample time) and keeps transient artefacts out of the copy home.

`train` (§Training) prints the run folder and the log path, then `training exit <code>: <n> curve points, <k> checkpoints` (`training ended by signal <NAME>: ...` when a signal ended the training process). It exits 0 when the training process did, 1 for a refused request, 3 when the training process ended with an error (the end of its log is printed to stderr) and 4 when the command was stopped by an interrupt or `SIGTERM` (a training process that had already ended with 0 when the command noticed the stop counts as finished: 0). A run id that starts with `-` is refused. A run folder that already holds checkpoints is refused unless `--resume-from` is given, with `--slurm` before a script is written; a folder that holds no checkpoint (only the `train.log` and `curves.jsonl` of a refused or failed start) is used again, and both are appended to. A `curves.jsonl` there that is not a curve file this coperceive can continue (another format or version, or one whose header names another plugin or model) refuses the start (exit 1, nothing started): move it away or choose another run id. When the curve file cannot be written while the training runs (a full disk or a quota), the following stops with one message on stderr and the training goes on; `train.log` keeps the whole output, and a resume fills the curve file in from it. `--resume-from` reaches the entry as an absolute path that keeps the given file name (a link is not resolved). With `--slurm` it prints the script path, where `--time` came from and the script, as `run --slurm` does, writes `<out>/.slurm/<run-id>.train.sbatch`, and refuses a job without `--slurm-time`; the job runs the same `model train` without the Slurm options and exits with its code. The script runs `model train` in the background, passes a TERM or INT that reaches its shell on to it, and waits until it has ended, so a job at its time limit ends with 4, whether the scheduler signals every process of the job or its shell alone (stopping the training takes up to about 11 s; a site that kills the job sooner ends it without that status). Without `--slurm`, `--submit`, `--stage-data` and `--slurm-time` are refused (exit 1), and the other `--slurm-*` options are ignored, as by `run`. `checkpoints` prints one line per checkpoint (epoch, file, bytes, modification time), then `best: <file> (<reason>)` or `best: none (<reason>)`, then the resume hint. `checkpoints --json` prints `{"format": "coperceive-training-checkpoints", "format_version": 1, "run_id", "metric", "better", "checkpoints": [{"epoch", "name", "size_bytes", "modified_utc", "validation"}], "best", "reason"}`, where `validation` is the value the curve file has for that epoch, or null; it holds no path.

`clone` and `build` print the exact shell command and run it only with `--run` ([Bring your own model](../guides/own-model.md)). `clone` checks a registration and clones its commit into `<results>/coperceive-models/<host>/<owner>/<repository>/<commit>`; with the checks passed it records the registered interpreter (or an empty line) in `<folder>.python` beside the clone. `build` checks such a clone, copies it into `<folder>.build/src`, runs `<python> <setup> build_ext --inplace` there and checks the clone again, so the clone stays exactly its commit; `--python` defaults to the recorded interpreter. Both exit with the command's own exit code.

## Exit codes

| Code | `model run` | Child |
| --- | --- | --- |
| 0 | Every selected scene complete. | Exited after `bye`. |
| 1 | User error: unknown plugin, invalid manifest, unresolvable environment, bad option, existing run without `--force`, missing `--raw-root`, container environment. | |
| 2 | argparse. | |
| 3 | Protocol violation or child exit before `bye`; the run is `partial`. | Any non-zero exit before `bye` is reported as 3 by the parent. |
| 4 | Timeout or cancel (TERM or INT); the run is `partial`. | |
| 5 | With `--evaluate` only: every selected scene complete, but scoring the run failed (`status` is `errors` or `failed` in `evaluation.json`, or in `evaluation.failed.json` when an earlier scoring was kept), the run wrote no `run.json` to score, or it was asked to stop as it ended and was not scored. | |

With `--evaluate`, the model's own code always wins: a run that exits 1, 3 or 4 keeps that code whether or not scoring succeeded, and a partial run (3, 4) is still scored on its finished scenes, but not one that was asked to stop: there is no time left for it. Scoring runs only when the run wrote `run.json`; a model that reports 0 without one exits 5, never 0 unscored (in a job, the scoring step prints `eval run skipped: no run.json for <run-id>` to stderr). A run that does nothing (every selected scene already written, no `--force`) exits 1 and is not scored. In a Slurm job the same rule is applied by the job script: `RC=5` only when the model's `RC` is 0 and the scoring step's is not.

## Live session

Designed in this version, built after batch mode works (the maintainer, 2026-10-18: batch only now). Nothing in this section is implemented in step B; it is here so that batch mode's protocol, cache and provenance fit it.

Available only when `serve` was started with `--model`. One session per server. Paths are under `/api/scenes/{scene_id}/live`; POST and DELETE need `X-Coperceive-Request: 1`; the token rule is the server's.

| Method | Path | Body |
| --- | --- | --- |
| POST | `/live` | request `{model?, agents?, source?, options?}`; answer `{session_id, run_id: "live:<session_id>"}`; 409 when a session exists. |
| GET | `/live` | `{sessions: [{session_id, scene_id, model, frames_done, state}]}`; `state` is `starting`, `ready`, `running`, `stopped`, `failed`. |
| GET | `/live/{session}/events` | SSE. Events `frame` (`{time_us, rows, counts}` where `rows` is the `/predictions/{run}/frame` row shape after matching), `progress`, `error`, `state`. |
| POST | `/live/{session}/frames` | `{times_us: [...]}`; the parent requests those frames in order, skipping ones already answered; answer `{queued: n}`. |
| POST | `/live/{session}/freeze` | `{run_id}`; writes the answered frames as a run with the batch writer and `provenance.status` `partial` when frames remain; answer `{run_id, scenes, frames}`. |
| DELETE | `/live/{session}` | Stops the child (§Ordering 5); answer `{state}`. |

While a session exists, `GET /predictions` lists `{run_id: "live:<session_id>", evaluated: true, live: true, run: <the RunMeta the freeze would write>, config, outputs}`, and `/predictions/live:<session>/frame` and `/series` answer from memory with the stored-run shapes. Stored runs carry `live: false`.

Matching of a live frame uses `evaluate_frame` with the server's eval config, the same rules as `eval run` for statuses and counts at the operating point; AP is not computed live.

## Conformance: `coperceive model check`

`model check <plugin>` builds a synthetic scene in a temporary directory (`coperceive/models/synthetic.py`: two agents, a vehicle and a uav, four pose times, a car and a pedestrian, the shape of `tests/cooperative.py`; written with `coperceive.store.write_scene`, plus one PNG per camera and a small point cloud when the model lists those modalities; `--raw-root` adds a raw tree for models with `inputs.raw`), runs the child over it in batch mode with `environment` resolved, and reports pass or fail per rule. It writes nothing outside the temporary directory unless `--keep`. A plugin must pass every rule:

1. `hello` arrives first, within `frame_timeout_s`, with `protocol: 1`, the manifest's `name` and `version`, every manifest model in `models`, and a non-empty `environment`.
2. `configure` is answered with `configured` for every model named in the manifest, or with `error` code `unsupported` when the synthetic scene lacks an input the model needs (that model is then reported as `skipped`, not failed).
3. Every `frame` is answered with exactly one `result` or `error` carrying its `id`, in request order, within `frame_timeout_s`.
4. Every box in every `result` passes `PredictionBox` construction and `validate_boxes`, uses a `source` from `outputs.sources` and a `category` from `outputs.categories`.
5. The child writes only under `{work_dir}`: the check compares a listing of the temporary directory before and after.
6. The child does not read ground truth: the check runs with the scene's `annotations.parquet` made unreadable (mode `000`) and the run must still succeed. On a filesystem where that cannot be enforced the rule is reported as `not checked`.
7. The child exits 0 within `grace_s` after `bye`, and exits after SIGTERM within `grace_s` when a frame is cancelled mid-run.
8. Two runs over the same scene produce identical `result` messages, box for box, or the manifest sets `outputs.deterministic: false`.
9. `cancel` on an outstanding frame is answered with `error` code `cancelled` when `capabilities.cancel` is true.
10. No line on stdout is anything but a protocol message.

Output: one line per rule, `ok`, `fail <reason>`, `skipped <reason>` or `not checked <reason>`, then `check <plugin>: N ok, M fail, K skipped`. Exit 0 when `fail` is 0.

## What this version does not define

Binary payload frames, more than one live session, container execution, tracking outputs, image-space boxes, and a parent that runs on a different host than the child. The live session is defined above and not built in step B.
