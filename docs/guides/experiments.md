# Run an experiment on a cluster

An experiment file says what to evaluate or, with a `train` block, what to [train](#train): the dataset and scenes, the model and its checkpoint, the evaluation rules and any faults. It holds no paths and no cluster names, so the same file works on any cluster. `coperceive experiment` turns it into one Slurm job, submits it when you say yes, follows it and brings the results back with a run record.

Run these commands on the cluster's login node, where Slurm's `sbatch`, `squeue`, `sacct` and `scancel` are. The job they write is exactly the job `coperceive model run --slurm --evaluate` writes for the same inputs ([Run a model](../models.md#slurm-mode-and-provenance-timings)); the command prints that `model run` command line, so you can compare.

## The experiment file

The file is one JSON object: the `experiment` block of a [reproducibility capsule](../spec/repro-card.md#experiment). A whole capsule (a version 2 repro card) works too: its `experiment` block is used. A repair method that the capsule's job names is not in that block, so the planned run has the faults without the repair: use `coperceive repro rerun` to run such a job again. An example for the registered OpenCOOD model `cobevt-lidar-v2xset` on two scenes:

```json
{
  "dataset": {"id": null, "version": null, "manifest_sha256": null, "adapter": null},
  "split": {
    "name": "test",
    "scene_count": 2,
    "scene_ids": ["scene_a", "scene_b"],
    "scene_ids_sha256": null,
    "listing_sha256": null
  },
  "model": {
    "plugin": "opencood",
    "plugin_version": null,
    "key": "cobevt-lidar-v2xset",
    "manifest_sha256": null,
    "code": null
  },
  "checkpoint": {"file_name": "cobevt.zip", "sha256": null, "md5": null, "size_bytes": null},
  "config": {"base_sha256": null, "overrides": []},
  "eval": {"preset": null, "protocol": "default", "config_sha256": null},
  "fault": null,
  "seeds": {"fault": null, "model": null}
}
```

Every key is required; `null` means "not stated". Leave `id` out while you write the file: the commands compute it from the content and print it (`experiment exp-...`). Once a file has an `id`, a later edit is refused, because the id would no longer match the content. Write a new file instead, without `id`.

## Paths are bindings

The paths come from `--bind NAME=PATH`, one flag per path, under the binding names of the [job spec](../spec/repro-card.md#job-and-its-bindings):

| Binding | What it is | As `model run` |
| --- | --- | --- |
| `scenes` | The folder of prepared scenes. Required. | `--scenes` |
| `out` | The predictions root; the job script goes to `<out>/.slurm/`. Required. | `--out` |
| `manifest` | A plugin manifest instead of the installed plugin the experiment names. | `--manifest` |
| `option-<name>` | A model option that names a file, for example `option-checkpoint`. | `--option <name>=PATH` |
| `python`, `logs`, `results` | The job's interpreter, Slurm log folder and per-job results folder. | `--slurm-python`, `--slurm-logs`, `--slurm-results` |
| `raw`, `media-<n>`, `artifacts`, `eval_config`, `plugin_python` | As their `model run` flags. | `--raw-root`, `--media-root`, `--artifacts`, `--eval-config`, `--plugin-python` |

`coperceive` cannot be bound: the job runs the coperceive that plans it. Model options that name no path are `--option K=V`; the run's partition, GPU request, node features and scratch template are the `--slurm-*` flags of `model run`, with the same environment variables. The job's command line lists the options that name a path first, in one fixed order whatever order you bound them in (the checkpoint, then `ckpt_root`, then the others by name), and then the other options in the order you gave them; the desktop app writes them in the same order.

## Plan

```bash
coperceive experiment plan cobevt-two-scenes.json \
  --bind scenes=/home/<you>/scenes/v2xset/test \
  --bind out=/home/<you>/predictions \
  --bind option-checkpoint=/home/<you>/checkpoints/cobevt.zip \
  --option trust_checkpoint_pickle=true \
  --slurm-partition <partition> \
  --slurm-gres gpu:typea:1 --slurm-constraint 'feata|featb' \
  --slurm-scratch-template '/scratch/$USER/$SLURM_JOB_ID'
```

`plan` prints the experiment id, a `same job as: coperceive model run ...` line, and then what `model run --slurm` prints: the files it wrote (the job script and its job spec) and the script itself. Nothing is submitted. `typea`, `feata` and `featb` are placeholders for your cluster's names. Without `--run-id` the run id is the experiment id and the current UTC time.

Before anything is written, the experiment is held against what you bound, and a fact that does not hold is refused with what to change:

- the bound manifest is the experiment's plugin, and it has the model key;
- the scene count and `scene_ids_sha256`, when given, match the scenes selected (`scene_ids`, or every scene under `scenes` when it is `null`);
- `dataset.manifest_sha256`, when given, is the sha256 of `<scenes>/dataset.json`;
- `checkpoint.file_name` and `size_bytes`, when given, match the checkpoint file; a model without a checkpoint option refuses them;
- `eval.config_sha256`, when given, is the hash of the evaluation config the job would score with (the preset's, when the experiment names one);
- `seeds.fault` is the fault spec's seed, or `null` without a fault spec.

A different `model.manifest_sha256` or `plugin_version` is a `note:` line, not a refusal: an edit of any entry of a manifest changes the file's hash. These are not checked when planning: `split.listing_sha256`, the checkpoint's `sha256` and `md5` (hashing a large checkpoint is slow on a login node; `fetch` compares the md5 the run recorded), `config.base_sha256` for a model whose plugin cannot read its checkpoint's config (see [Config overrides](#config-overrides) for one that can) and `model.code` (`fetch` compares its commit with the one the plugin reports). Each of `listing_sha256`, the checkpoint's `sha256` (a run records only its checkpoint's md5), `base_sha256` and `model.code`, when set, prints a `note:` line, so nothing in the file is dropped without a word.

A file that does not fit the format is refused with every problem it has, one per line, so one run shows all there is to fix.

A fault spec (`fault`) is checked as `model run --perturb` checks it, with the same message: a model whose manifest says it reads nothing from its frames (`inputs.frame_inputs` is an empty list) is refused before anything is written, because the faults could not reach it (set `fault` and `seeds.fault` to `null`, or choose another model); a manifest that does not say gets one `warning:` line and the job is planned.

An evaluation preset (`eval.preset`) becomes `model run --eval-preset <id>`: the job scores under it and the result records it. A preset this coperceive does not have is refused, and so is one whose `sha256` is not this coperceive's for the same id (its rules changed since the experiment was written): the message names both hashes. `coperceive eval presets list` prints the ids and hashes this coperceive has. A preset and an `eval.protocol` that say different things are refused as `model run` refuses them.

## Config overrides

This section is about an experiment that evaluates. In an experiment that trains, the same field changes the training config and follows other rules ([Overrides of a training](#overrides-of-a-training)).

`config.overrides` changes values of the checkpoint's own config for this run, for example the score threshold of an OpenCOOD checkpoint:

```json
"config": {
  "base_sha256": null,
  "overrides": [{"path": ["postprocess", "target_args", "score_threshold"], "value": 0.3}]
}
```

`path` is the list of keys from the top of the config, never a dotted string. No schema of such a config exists, so the checkpoint's own config is the schema, and `plan` and `submit` ask the model's plugin to check each override against it before anything is written:

- every key of the path exists in the config, and the last one holds a value, not a section;
- the value is of the kind the config holds: a whole number stays a whole number, a decimal takes any number, `true` or `false` a boolean, text stays text, and a list takes a list of the same length whose items fit;
- a key that names code is refused (for OpenCOOD every `core_method`, which chooses the model, dataset, pre- and post-processor classes, and `yaml_parser`, which names the parser function), and so is a value the plugin sets itself or never applies (OpenCOOD's `root_dir`, `validate_dir` and `wild_setting`);
- an override changes only the place its path names, so a value the config file shares with other places (a YAML anchor) is refused unless you override every one of those places; the message names them;
- text values hold no path, address, backslash, `@` or double quote, and all overrides together fit in one option value of 2048 characters.

Every override that fails is named at once, and nothing is written. When they pass, `plan` prints the diff before the `same job as:` line, each value of the base config beside its override:

```text
config overrides, checked against the checkpoint's own config (cobevt.zip: cobevt-lidar/config.yaml, sha256 <hex>):
  postprocess.target_args.score_threshold: 0.2 -> 0.3
  checked again when the job loads the model: a value that the config's own parser computes is refused then
```

The check reads the config as the file holds it and runs nothing it names, so a value that the config's own parser computes (for OpenCOOD, for example, a grid size it derives from the range and the voxel size) passes here and is refused when the job loads the model; override the values it is computed from instead.

`config.base_sha256`, when given, must be that sha256 (the config file's bytes inside the archive): overrides written for another config are refused. For a model whose plugin cannot read its config, `base_sha256` stays a `note:` line and overrides are refused (set `config.overrides` to `[]`).

The job carries the overrides as one model option, `--option config_overrides=<JSON>`, in one canonical form: sorted keys, no spaces, the overrides sorted by path, non-ASCII letters as themselves. The same overrides are therefore always the same bytes, in the job line, in the run's `run.json` (`provenance.options.config_overrides`) and in the cache key, so a run with overrides never reuses the cached results of a run without them, or with others. A run id whose finished scenes were made with other overrides, or with none, is refused like any other changed option ([The same run id again](../models.md#commands)); the texts are compared, so `1` and `1.0` are two values here. The option comes from the experiment file only: `--option config_overrides=...` on `experiment plan` is refused. The plugin checks the overrides again when the job loads the model, sets them before the config's own parser runs (so values computed from them follow), and refuses one that parser sets back; its `plugin.log` has one `config override <path>: <base> -> <value>` line each. A capsule of the run (`coperceive repro export --capsule`) records them as the experiment's `config.overrides` and keeps the same text in its job's options, and `coperceive repro rerun` runs them again. The capsule check refuses a capsule whose experiment and job disagree about the overrides, in either direction, so a rerun never runs without them.

The same check without an experiment:

```bash
coperceive model overrides opencood --model cobevt-lidar-v2xset \
  --option checkpoint=/home/<you>/checkpoints/cobevt.zip \
  --option 'config_overrides=[{"path":["postprocess","target_args","score_threshold"],"value":0.3}]'
```

prints the same diff (`--json` for programs), and `model run --option config_overrides=...` runs it. `model run --slurm` writes the option into the job as given after checking its form; it does not read the checkpoint, so check the overrides first with `model overrides` or plan the run as an experiment. A relative checkpoint path is read from the folder you run the command in, as for `model run`, and with `--option code_dir=<clone folder>` the check runs with the interpreter recorded beside the clone, as `model run` does.

A checkpoint that [`coperceive model package`](train-a-model.md#package-a-checkpoint-for-evaluation) wrote takes overrides like any other. Its own config is the `config.yaml` its training ran with, which already holds that training's overrides: do not repeat them in the evaluation experiment. The provenance file beside the archive gives the config's sha256 under `files`, the value for `config.base_sha256`.

The option `config_overrides` is for evaluation runs. `coperceive model train` and `experiment train` refuse it, because a training entry does not read it. Change a training value in the training config file, with `model train --override SECTION.KEY=VALUE`, or for `experiment train` in the experiment's `config.overrides`.

## Submit

`submit` plans exactly as `plan` does, then shows the command it will run and asks:

```text
The job is submitted with: sbatch /home/<you>/predictions/.slurm/<run_id>.sbatch
Submit it? [y/N]
```

Only `y` or `yes` submits; Enter, anything else or the end of input submits nothing. Where there is no terminal (a script, a pipe), `submit` refuses unless you pass `--yes`, after reading the plan. The script path is absolute, so a folder name that starts with `-` stays a path.

A job that loads environment modules needs the `module` command in the shell that runs it, so submit from a login shell, for example `bash -lc 'coperceive experiment submit ...'`; otherwise the job stops at once with a message that says so ([Run a model, environment modules in the job](../models.md#slurm-mode-and-provenance-timings)).

`submit` always starts a new run. A run id that was submitted before, or that already has a folder under `out`, is refused before anything is written; `--force` is never added. After `sbatch` accepts the job, `submit` prints `job <id>` and writes `<out>/.slurm/<run_id>.submission.json`: the job id, the job name, the script and its sha256, the logs and results folders, and the experiment. `status`, `cancel` and `fetch` read it. It holds paths of this cluster, like the job script beside it; do not share it.

## Status

```bash
coperceive experiment status <run_id> --out /home/<you>/predictions
```

prints one line such as `run <run_id>: job 123456 is running (Slurm: RUNNING)`. The state is one of `pending`, `running`, `completed`, `failed`, `cancelled` and `unknown`. `squeue` answers while the job is queued or running; once it has left the queue, Slurm's accounting (`sacct`) answers. Slurm's words map as in the desktop app: for example a job that is starting (`CONFIGURING`) or held (`SUSPENDED`) is pending, one that is ending (`COMPLETING`) is running, and `TIMEOUT`, `OUT_OF_MEMORY` and `PREEMPTED` are failed. A word outside that mapping, or a job neither of them knows, is `unknown`, with Slurm's own word when it gave one; the state is never guessed. `--out` (and `fetch`'s `--to`) expand a leading `~`, as `--bind` does.

Some clusters keep no job accounting. There `sacct` fails once `squeue` has forgotten the job, and `status` and `fetch` stop with a message that the state is not known: look at the job's log and its results folder, and ask again later. `fetch` cannot copy such a run, because it cannot tell that the job has ended.

## Cancel

```bash
coperceive experiment cancel <run_id> --out /home/<you>/predictions
```

reads the job's state as `status` does. A job that has ended, or whose state is unknown, is refused with that state. For a pending or running job it shows the command it will run and asks:

```text
job 123456 of run <run_id> is running (Slurm: RUNNING)
The job is cancelled with: scancel 123456
Cancel it? [y/N]
```

Only `y` or `yes` cancels; Enter, anything else or the end of input cancels nothing. Where there is no terminal, `cancel` refuses unless you pass `--yes`. Slurm may need a moment to end the job: `status` shows when it has, and `fetch` then copies what the job brought home, if anything. The run id stays taken, so submit again under a new one. A training that is cancelled keeps its finished epochs ([At the time limit or after a cancel](train-a-model.md#at-the-time-limit-or-after-a-cancel)).

`cancel` finds the job in the submission record that `submit`, or `train --submit`, wrote. Two kinds of run have no such record and are refused: a grid, whose cells are tasks of one job array, and an evaluation the desktop app submitted (a training from the app has one). For a grid, `grid-status` names the job number, and `scancel <job id>` cancels every cell. For an evaluation from the app, choose **Cancel job…** in the app, or run `scancel <job id>` yourself: it is the command the app shows.

## Fetch

```bash
coperceive experiment fetch <run_id> --out /home/<you>/predictions --to /home/<you>/runs
```

`fetch` waits for nothing: a run whose job is pending, running or unknown is refused with its state. For a job that has ended (completed, failed or cancelled) it copies the run folder from the results folder the job script names (`<results>/<job id>/<run_id>/`) to `<to>/<run_id>/`:

- only regular files of the run's own kinds (`.json`, `.jsonl`, `.parquet`, `.log`, `.txt`, `.csv`) of at most 256 MiB each; anything else, links included, is listed as `not copied` and left where it is. Coperceive writes no scene data into a run folder;
- `run-record.json`: the `run` block of a capsule, built field by field from `run.json`: status, the Slurm job id, the GPU model, counts, the five timings, each scene's `boxes.parquet` sha256 and rows, the noise the plugin reported, and `loaded_model`, the model the plugin says it loaded. A value the format cannot hold is `null`;
- `experiment.json` (the experiment as submitted) and `job.json` (the job spec), the other two blocks of a capsule. A training has no job spec; how `fetch` reads a training is under [Train](#train).

`fetch` never writes over files: a `<to>/<run_id>/` that holds files is refused. It reads `run.json` and the box files and builds the run record before it writes anything, so a run it refuses (no readable `run.json`, no run status, a box file that is not Parquet) leaves no folder behind. If it stops while it writes (a full disk, say), it says so: remove `<to>/<run_id>/` and fetch again. It warns when the checkpoint md5 the run recorded is not the experiment's, when the loaded model is not the model the key stands for in the manifest's `zoo` block, and when the plugin reports a code commit that is not `model.code`'s. A job that ended without bringing its run home is refused with the job's log file names.

**The cells of a grid.** Give `fetch` the grid's own run id. It asks the scheduler for the state of every task, as `grid-status` does, and goes through the cells in order:

```bash
coperceive experiment fetch <grid run-id> --out /home/<you>/predictions --to /home/<you>/runs
```

| Printed | What happened |
| --- | --- |
| `fetched` | The task completed. The run's small files came from `<out>/<cell run id>/`, where the task copied its run, to `<to>/<cell run id>/`, with `run-record.json`, `experiment.json` and `job.json` beside them (see below for a cell without `job.json`). |
| `already there` | Every file is in `<to>` and is the same. |
| `not finished` | The task is pending, running or in a state Slurm did not name. Fetch again later. |
| `failed` | The task failed or was cancelled. Nothing is copied; the line names the folder that holds what it brought home, if anything. |
| `not fetched` | The task completed and its run could not be taken; the line says why. The command then ends with an error, after it has gone through the other cells. |

Run the same command again to fetch the cells that ended since: a file that is already home is compared, never written over. When a file in `<to>` differs from the run's, the cell is named and left exactly as it is; move that folder away, or fetch into another `--to`. The same size limit and file kinds hold as for one run, and no link is followed. The predicted boxes (`boxes.parquet`) of a grid can be large, so they stay behind unless you add `--predictions`; the run record holds their sha256 either way. For a grid whose script you submitted by hand, the record has no job number: add `--job-id` with the number `sbatch` printed. The cells then come without `job.json`, because nothing says that the files of the grid are still the ones that ran. If you have not planned the grid again since, put the number into `<out>/.slurm/<run-id>.array.json` instead, in place of `null` (`"job_id": "<digits>"`); fetching again adds the `job.json` files. A cell also comes without `job.json`, with a warning, when its run recorded other options or faults than the grid's files plan, or when an earlier coperceive made it and did not record the job array. `fetch` takes the cells of a grid only; the runs of a robustness sweep are in its `--out` folder.

`<to>` is a predictions root like any other: `coperceive eval report <run_id> --root <scenes> --predictions <to>` prints the run's table ([Evaluate predictions](evaluate.md)).

## Train

An experiment that trains a model has a `train` block, and is planned with `coperceive experiment train` instead of `plan`. It becomes the job `coperceive model train --slurm` writes for the same request ([Train a model](train-a-model.md)):

```json
{
  "dataset": {"id": null, "version": null, "manifest_sha256": null, "adapter": null},
  "split": {"name": "train", "scene_count": null, "scene_ids": null, "scene_ids_sha256": null, "listing_sha256": null},
  "model": {"plugin": "opencood", "plugin_version": null, "key": "fcooper-lidar-opv2v", "manifest_sha256": null, "code": null},
  "checkpoint": {"file_name": null, "sha256": null, "md5": null, "size_bytes": null},
  "config": {"base_sha256": null, "overrides": [{"path": ["train_params", "batch_size"], "value": 2}]},
  "eval": {"preset": null, "protocol": null, "config_sha256": null},
  "fault": null,
  "seeds": {"fault": null, "model": null},
  "train": {"epochs": 2, "seed": 7, "resume": false}
}
```

```bash
coperceive experiment train fcooper-train.json \
  --bind out=/home/<you>/training \
  --bind config=/home/<you>/configs/point_pillar_fcooper.yaml \
  --bind train_root=/home/<you>/data/opv2v/train \
  --bind validate_root=/home/<you>/data/opv2v/validate \
  --bind plugin_python=/home/<you>/envs/opencood/bin/python \
  --slurm-time 02:00:00 --slurm-partition <partition> \
  --slurm-scratch-template '/scratch/$USER/$SLURM_JOB_ID'
```

- **The `train` block.** `epochs` counts all epochs, finished ones included (`null`: the config's own number); `seed` seeds the training's random generators (`null`: none given); `resume` is `true` when the training continues from the checkpoint the `checkpoint` block names. An experiment without the block evaluates, and `train` refuses it; `plan` and `submit` refuse an experiment with it, and so does the app's experiment builder.
- **What a training takes from the rest of the experiment.** `model` (plugin and key); `config.overrides`, passed as `--override train_params.batch_size=2` ([below](#overrides-of-a-training)); `config.base_sha256`, which must be the sha256 of the bound config file; and for a resume `checkpoint.file_name` and `size_bytes`, which must be those of the bound checkpoint. A training scores nothing and injects no fault, so `eval` must be all `null`, and `fault` and `seeds.fault` `null`. `dataset` and `split` say which data you trained on and are recorded as you state them: the training's data folders are the plugin's own layout, not prepared scenes, so planning cannot check them and prints a `note:` instead.
- **Bindings.** `out` (the folder of training runs; the run is `<out>/<run_id>/`) is required. `config`, `train_root` and `validate_root` are the data the plugin's training needs, `resume_from` the checkpoint to continue from (only with `resume: true`, and then required). `manifest`, `python`, `logs` and `plugin_python` are as for `plan`. Model options are `--option K=V`; the OpenCOOD plugin needs `--option trust_checkpoint_pickle=true` for a resume.
- **The job's own values.** `--slurm-time` is required: training has no estimate. `--stage-data`, `--slurm-partition`, `--slurm-gres`, `--slurm-constraint` and `--slurm-scratch-template` are `model train`'s flags.
- **A submitted resume is a new run.** `--submit` never trains into a run folder that exists, so a resume submitted from an experiment gets a new run id and starts from a copy of the checkpoint, bound with `--bind resume_from=<earlier run>/net_epoch<N>.pth` (OpenCOOD continues from the newest checkpoint of the run folder it trains in, so any checkpoint can start a new run this way). To continue in the same run folder, use `model train --resume-from`.

`train` refuses a run id that was submitted, with or without `--submit`. It prints the experiment id, any `note:` lines, `same job as: coperceive model train ...`, and then what `model train --slurm` prints: the file it wrote and the script. Nothing is submitted. With `--submit` it also refuses a run id whose run folder exists, before it writes anything; the script is still printed first, then the command asks before it calls `sbatch` (or takes `--yes`), makes the Slurm log folder if it is not there, and writes `<out>/.slurm/<run_id>.submission.json`. A submission that was cut off before that file was written leaves `<out>/.slurm/<run_id>.train.submitting`, and the run id is refused until you have looked for its job; the message says how. After a submission `experiment status <run_id> --out <out>` follows the job. With `--script-sha256 <sha256>`, `--submit` submits only a script with that sha256: write the script first, read it, and pass what `sha256sum` prints for it. The experiment can also be given as JSON text in place of the file, as the desktop app does.

**The record of a training.** Once the job has ended, `experiment fetch <run_id> --out <out> --to <dir>` copies the run folder's small files (`train.log`, `curves.jsonl`, `coperceive-code.json`; never the checkpoints or the event files) to `<dir>/<run_id>/` and writes `run-record.json` and `experiment.json`. The run record's `training` holds every checkpoint by epoch with the validation value the curve file has for its epoch, the best one by the plugin's rule, the sha256 of the files the plugin packages with a checkpoint (for OpenCOOD the run's `config.yaml`) and the curve file's sha256 and point counts. Its status is `complete` for a job that completed and wrote a checkpoint, `partial` for one that ended otherwise after writing a checkpoint, and `failed` for a training that wrote none, also when its job completed. `code.coperceive_commit` is the commit of the coperceive that trained, or `null` when it is not known. Counts, timings and hardware are `null`: a training does not record them.

**Evaluate the result.** `coperceive model package` writes the best checkpoint (or one you name) into the archive `model run` loads, with its provenance, and prints the `--bind option-checkpoint=...` and the `checkpoint` block for an evaluation experiment ([Package a checkpoint](train-a-model.md#package-a-checkpoint-for-evaluation)). `experiment plan` of that evaluation prints where the checkpoint came from.

### Overrides of a training

`config.overrides` is one field with two uses. An experiment without a `train` block changes the config inside the checkpoint ([Config overrides](#config-overrides)); one with a `train` block changes the training config you bind. The shape is the same, a list of `{"path": [...], "value": ...}`; the rules are not:

| | Evaluation (`plan`, `submit`, `grid`) | Training (`train`) |
| --- | --- | --- |
| Config that is changed | the one inside the checkpoint archive | the file bound with `--bind config=...`; the run folder gets the changed copy |
| `path` | any value the config holds, except keys that name code or that the plugin sets | a section the plugin lists (for OpenCOOD `train_params`, `optimizer`, `lr_scheduler`) and at least one key below it, each of letters, digits and `_` |
| `value` | a number, `true`, `false`, text or a flat list | a number, `true` or `false` |
| `config.base_sha256` | the sha256 of the config file inside the archive | the sha256 of the bound file |
| In the job | one option, `--option config_overrides=<JSON>`, sorted by path | one `--override SECTION.KEY=VALUE` for each, in the experiment's order |
| Checked against the config | before the job is written, with a diff | when the training starts; `experiment train` checks the form and the section only, and prints no diff |
| A value shared through a YAML anchor | refused unless every place is overridden | only the place you name changes |

`experiment train` has no `--override` flag: write the changes into the experiment file. A list or a text goes into the training config file.

## From the desktop app

The desktop app can plan the same experiment: it maps the experiment and the same bindings onto the plan its New evaluation screen makes, and its job script then runs the job `coperceive experiment plan` writes, apart from the differences the app always has (it runs in place, without staging; [ADR 0021](../adr/0021-app-model-runs-follow-the-cli-slurm-job.md)). The two are compared in the tests, case by case. The screen for it is **New experiment** in the HPC workspace, below **New evaluation**.

### New experiment

The screen builds the experiment from choices, one step at a time; a step opens when the steps before it are done. Above the steps, an experiment file can fill the config overrides: see [Overrides from an experiment file](#overrides-from-an-experiment-file). A done step shows a check mark and its choice, and every step tells a screen reader in words whether it is done. The viewer's [Fault studio](fault-studio.md) can fill the steps in for one scene; a banner says so until you submit the job or choose another server, dataset, split or scene. The check, the confirmation and everything below stay the same. **Load the checkpoint's pickled objects** is never filled in: it goes off unless the same model on the same server was already chosen. The same holds for [registered code](own-model.md#run-it-from-the-app): it is left out for any other model or server, and for a request that names no model. Config overrides already in the form, typed there or taken from an experiment file, stay for any model and need a new check on the cluster. The config that an experiment file names is left out, also when the file has no overrides: **Check plan** would otherwise refuse every checkpoint with another config. The banner says what stayed and what was left out. **Evaluate…** beside a training's checkpoint ([Train a model](train-a-model.md#from-the-desktop-app)) fills in the model and the checkpoint the same way, once you have chosen the dataset; of that and a Fault studio request, the later one counts.

1. **Server**: one of your saved servers; with none saved, the screen asks you to add one under **Servers** first, and shows it when you come back. The app reads the model list and the evaluation presets of the server this screen shows, read-only over SSH; saving or removing a server under **Servers** starts no such read until you come back. The server's default plugin interpreter comes from **Settings → Model runs**.
2. **Dataset and split**: the datasets the app has indexed on that server, with the splits it indexed: the scene indexes the dataset view keeps for the server (not the Library's scene search index). A dataset is indexed when you open its folder under the server in the sidebar; after that, choose **Look again**. It also reads the prepared scenes again, the server's model list when the app found no model in it, and its evaluation presets when they could not be read; it keeps the other choices and ticks every prepared scene. While the steps show a request of the Fault studio, only that request's scene is ticked. If the request's model was not on the list and you have chosen no other, the list is read again too, and the model is chosen once the server lists it. Nothing is indexed from this screen.
3. **Scenes**: the scenes of that split that are prepared on the cluster (read-only `coperceive dataset status`), in the index's order, all ticked. A scene that is not prepared, still preparing, failed or stale is not offered; prepare it in the dataset's view first, then choose **Look again**. The job runs and scores the ticked scenes (`split.scene_ids`). When the fault spec of step 8 names agents and more than one scene is ticked, the step warns you: agent ids belong to a scene, and coperceive refuses the whole job, before the model starts, when a ticked scene lacks one of them or has it as its ego.
4. **Model**: the models of the cluster's `coperceive model list --json` that have a `zoo` block, grouped by the dataset they were trained on, the scenes' own dataset first, and sorted by title. A model trained on another dataset can be chosen; the step says that its results are not in-domain. Models without a `zoo` block (Griffin's, a model of your own) are planned in New evaluation. When the list could not be read, for example because the server did not answer in time, the step gives the reason. When it was read and no model has one, because its coperceive is too old or the plugin is not installed, the step says what to do. In both cases choose **Look again** in step 2 afterwards.
5. **Checkpoint**: the checkpoint file on the cluster, for a model that takes one (the model option `checkpoint`), as a full path. For a model with the `trust_checkpoint_pickle` option a box lets its pickled objects load; it is off by default, the confirmation says which way it is, and it is only for a checkpoint you trust. The plugin interpreter is optional and starts from the server's default.
6. **Config overrides (optional)**: values of the checkpoint's own config that this run changes, one row each. See [Config overrides in the app](#config-overrides-in-the-app).
7. **Evaluation**: none, or one of the presets the cluster lists. When they could not be read, the step says why; **Look again** in step 2 reads them again. The job always scores the run after the model, under the default AP protocol; with a preset the experiment names that protocol, as an exported capsule does. For the legacy protocol of v0.1.1, use New evaluation.
8. **Faults**: none, or a fault spec that coperceive wrote. It comes from one of two places: the viewer's [Fault studio](fault-studio.md), which fills it in, or the capsule of a run you already have, whose `job.perturbation` text you paste exactly as it is. The app reads it to show what it injects, in the words the viewer uses for a run's faults (for example "Faults for one agent: seed=7; agent cav-2: pose offset (x 0.5 m).") and passes it to the job unchanged; it never writes a fault spec text, and it refuses a text that is not coperceive's own, or the box ticked with no text.

    With the box ticked, **Repair method (optional)** names a method that corrects the faulted poses before the model sees them, as [`coperceive model run --repair`](../models.md#perturbations) does. Empty means no repair, and the job is then exactly the one without this field. `bev-grid-search`, the method coperceive ships, is offered; the name of a method of an installed package can be typed (it runs inside coperceive on the cluster, so name only one you trust). **Add repair option** adds a row with a name and a value, passed as one `--repair-option NAME=VALUE`; give each option once. The app refuses options without a method, a repair without a fault spec, and `bev-grid-search` for a model whose listed modalities do not include LiDAR. **Check plan** then asks the cluster's coperceive for the method and its options, and a method it does not have or an option it refuses stops the plan with coperceive's own message (an older coperceive that cannot be asked is not a refusal). For a package's method that loads the package on the login node, as `coperceive model run --slurm` does. The app does not check what data a package's method reads, or whether faults reach the model, and it cannot hold `bev-grid-search` against a model the cluster lists without its modalities. The notes say so, and `coperceive model run` checks this when the job starts and ends the job before the model runs when it refuses.

9. **Resources (optional)**: the run's own GPU request (for example `gpu:typea:1`) and node features (for example `feata|featb`). Empty keeps the server's GPU default and the model's own setting.

**Check plan** maps the experiment (`experiment_plan_request`) and checks the plan as New evaluation does. The checks are listed, each with "Passed", "Needs attention" or "Not checked" in words (a scratch folder the login node does not have is [not checked](evaluate-on-hpc.md#the-scratch-folder)), and under **Notes** one line for every fact the experiment states that the app does not check (`coperceive experiment plan` checks them). An experiment built on this screen states no hash or size of the checkpoint, so its Notes say so and are otherwise empty, except that a repair adds one line on what the app does not check of it; the checkpoint's size and hashes are not checked before the run, which the confirmation says too, and the run's capsule records them. **Save plan and show the job script** saves the plan on the cluster and shows the whole job script, with the walltime (`coperceive model run --slurm`'s estimate for the selected scenes, which you can change). Nothing is submitted until **Submit job…** opens the confirmation: it shows the exact script, the server, the model, the checkpoint, the scenes, the trust setting, the faults, the repair with its options, the checked config overrides and the notes, all as they were when the plan was checked, and its focus starts on **Cancel**; Esc cancels. It also [asks the scheduler](evaluate-on-hpc.md#4-submit-this-run) whether a job of the same run is already queued or running, and names it; you can still submit. The job is sent only when you confirm there. Changing any choice afterwards, or while the plan is being checked or saved, drops the plan and its script.

After the submit, **Job watch** follows every job submitted from this screen, the newest first, each on the server it was sent to (choosing another server afterwards does not change that) and reads its results back, as for a run from New evaluation: its state and logs, the scoring record, **Open predictions** and, once it has finished, **Show capsule**. If you turned notifications on, a click on the one for such a job [leads back to its panel here](evaluate-on-hpc.md#notifications-when-a-job-ends). Show capsule runs the cluster's `coperceive repro export --capsule` for the run after you confirm its exact command; the capsule's `run` block is the run record (the block `coperceive experiment fetch` writes as `run-record.json`), and **Save capsule** keeps the capsule on your computer. The app writes the job spec of the job it submits, so the capsule records the job and **Run again from a capsule…** in Run history can plan it again. For a run with a repair the job spec names the method, its version and its options, and so does the capsule. When the cluster's coperceive is too old to say them, the confirmation says in one line that there is no job spec, and such a run gets no capsule: update coperceive there and plan the run again. In both cases its `run.json` records the repair (`provenance.repair`). `coperceive experiment fetch` itself reads the submission record that `coperceive experiment submit` writes, so it does not fetch a job submitted from the app.

### Config overrides in the app

The step **Config overrides (optional)** edits what `config.overrides` holds ([Config overrides](#config-overrides) has the rules; a model whose manifest does not declare the option takes none):

- **Add override** adds a row. Type the path key by key, one key per field (**Add key**), never as a dotted text, and choose what the value is: number, text, true or false, null, or a list written as JSON. A number is kept as you type it, because the config tells `1` from `1.0`: for a whole number of the config write no point. A row that a job cannot carry says what is wrong with it, and nothing is sent while one does;
- **Check overrides on the cluster…** shows the exact command first, `coperceive model overrides ... --json` with the manifest, the model, the checkpoint, the options and the interpreter of the run, with the focus on **Cancel**. When you confirm it, it runs once on the login node over SSH. It starts the model plugin's own Python there, which reads the one config file inside the checkpoint's archive: no weights are loaded, no GPU is used and no job is submitted. The app waits at most 120 s for the answer; coperceive itself ends the plugin's check after 120 s. An answer over 1 MiB, or one that is not about exactly these overrides (`1` is not `1.0`), does not count as checked. When the check fails, the dialog stays open with the reason: the plugin's own words for a refused override, or what to do about the connection or the server's coperceive when nothing was checked;
- a passed check lists each path with the config's own value and the new one. **Check plan** needs a passed check of exactly these choices: another override, model, checkpoint, option, interpreter or server makes it stale, and so does a request of the viewer's Fault studio that fills the steps in. For a run of [registered code](own-model.md#run-it-from-the-app) the command names the clone folder and the interpreter recorded with it, as the job does, and another commit, package, build choice or recorded interpreter makes the check stale too. The confirmation of the job shows the same lines, ending with coperceive's own reminder that the job checks the overrides again when it loads the model.

The app writes the same canonical text for the job as `coperceive experiment plan` (the two are compared in the tests, byte for byte), as the last model option of the run line. It refuses a number too large for a floating-point value (such as `1e400`), as coperceive does; it also refuses a whole number beyond that range (about 1.8e308), which coperceive takes. The app keeps the last passed check per server until it is closed.

### Overrides from an experiment file

**Fill the config overrides from an experiment file (optional)**, above the steps, opens an `experiment.json` or a run's capsule from your computer. The file is only read on the page: no command runs, nothing is sent, and nothing is checked yet.

- **What it fills**: the rows of **Config overrides**, replacing the ones there, and the sha256 of the config they were written for (`config.base_sha256`), which the step shows. A number stays spelled as in the file. Edit the rows as usual, then check them.
- **What it does not fill**: everything else. Each other value the file states (dataset, split, scenes, model, checkpoint, preset, protocol, fault, seeds, hashes) is listed under **Not taken from the file** by its name in the format. What is not listed is empty in the file: without `fault` it has no faults, without `eval.preset` no preset. Choose the same in the steps yourself if you want that experiment: the plan runs what the page shows. A repository the file names (`model.code`) is listed too and never chosen by the file: choose it under [Bring your own model](own-model.md#run-it-from-the-app), or the run uses the plugin's own code. A capsule's record of its own run is not read, and neither is the repair method its job names, which is no part of the experiment; to repeat that job as it was, [run it again](evaluate-on-hpc.md#run-a-job-again).
- **What it refuses**, with the reason and without changing the form: a file over 1 MiB, one that is not UTF-8 or not JSON, one that is no experiment, a repro card of another version than 2, a field this app does not know, a missing field or one of the wrong type, an experiment that trains a model, and overrides a job cannot carry. The list and the overrides of a file opened before stay. The app reads the experiment's own fields as strictly as `coperceive experiment plan` does, but it does not recompute the experiment's `id`, and of a capsule's other blocks it checks only the names: `coperceive` can still refuse a capsule that the app has read.

The config of the file is then held against the checkpoint you choose, as `coperceive experiment plan` holds it: the experiment the app plans names it, **Check plan** needs a passed check of the checkpoint's config, and it refuses a checkpoint whose config has another sha256, naming both. This is the same for a run of registered code, whose check runs with the clone folder and the interpreter of the job. The step says so as soon as the check has found another config. The named config stays when you edit a row or choose another model, checkpoint or server; it goes when you remove the last row, open another file, or press **Allow any config**, and when a request of the viewer's Fault studio fills the steps in, which its banner says. A model that takes no config overrides has nothing to hold it against, and the plan's notes say so.

### The app's job

What changes in the app's job for an experiment:

- the run line selects the experiment's scenes (`--scene-ids`) and records a protocol the experiment names, the default included (`--protocol default`), as the CLI's does;
- the scoring step names the selected scenes (`--scenes`), because the app scores the scenes folder in place where the CLI scores the copy that holds only them ([ADR 0029](../adr/0029-experiment-plans-score-their-selected-scenes.md));
- config overrides are the run line's last model option, `--option config_overrides=<JSON>`, as in the CLI's job, before the fault spec and a repair;
- a fault spec is passed as the text coperceive wrote for it, unchanged. Take that text from the capsule of a run (its `job.perturbation`), or let the viewer's fault studio fill it in; the app checks that the text is laid out as coperceive writes it and says what the experiment's `fault` says (each number by its value, not by how it is spelled), and refuses anything else;
- a repair follows the fault spec on the run line, as `--repair=NAME` and one `--repair-option=NAME=VALUE` per option, each quoted as one word. An experiment file has no field for a repair and `coperceive experiment plan` takes none, so the CLI's form of such a job is `coperceive model run --slurm --evaluate` with `--scene-ids`, `--perturb` and `--repair`. A run can have config overrides and a repair: that command then takes the overrides as `--option config_overrides=<JSON>` and checks only the form of the text when it writes the job, so check them against the checkpoint with `coperceive model overrides` first, which is what the app asks of you too;
- the time estimate counts only the selected scenes (and not the time a repair takes, on either side), and a selected scene that is not in the scenes folder is refused when the plan is checked, as `coperceive experiment plan` refuses it (with a container environment the app cannot look, and `model run` refuses it when the job starts).

The app takes the bindings `scenes`, `raw`, `media-1`, `plugin_python` and `option-<name>`; the predictions folder, the interpreter, the log and results folders and the partition come from the server profile. It passes a checkpoint as the model option named `checkpoint` only. It refuses what it cannot honour or check, with what to do: config overrides without a passed check of this run, or whose `config.base_sha256` is not the checked config's (a capsule whose recorded job carries overrides can be [run again](evaluate-on-hpc.md#run-a-job-again) without that check, because a rerun repeats that job as it is), an evaluation config named only by its hash (with no preset or protocol to score under), a preset the cluster does not list or lists with another hash or another config hash, and a fault spec without its recorded text. The facts it does not read from the cluster's files (the dataset's hash, the checkpoint's size and hashes, the scene listing, the hash of the evaluation config of a protocol, the model's manifest hash, plugin version and code) are listed as notes; `coperceive experiment plan` checks them. A capsule exported from a scored run names its protocol and that config's hash, so the app plans it with that hash as a note.

## A grid of experiments

A grid runs many experiments as one Slurm job array: for example two models of the zoo crossed
with two agent counts. Write a grid file beside the experiment file ([Experiment
grid](../spec/experiment-grid.md) has every axis):

```yaml
format: coperceive-experiment-grid
format_version: 1
experiment: cobevt-two-scenes.json
axes:
  - name: model
    values: [cobevt-lidar-v2xset, fcooper-lidar-opv2v]
  - name: max_agents
    values: [2, 3]
```

```bash
coperceive experiment grid models-by-agents.yaml \
  --bind scenes=/home/<you>/scenes/v2xset/test \
  --bind out=/home/<you>/predictions \
  --checkpoint cobevt-lidar-v2xset=/home/<you>/checkpoints/cobevt.zip \
  --checkpoint fcooper-lidar-opv2v=/home/<you>/checkpoints/fcooper.zip \
  --option trust_checkpoint_pickle=true \
  --slurm-partition <partition> --slurm-gres gpu:typea:1 \
  --slurm-scratch-template '/scratch/$USER/$SLURM_JOB_ID' \
  --slurm-array-limit 2
```

The axes can vary the model (a fusion method is a model of the plugin: `coperceive model list`
shows each one's fusion), the fault spec's seed and fields, the agent count (`max_agents`,
the ego included) and per-agent fault fields such as `pose_offset_x` of one agent. The
communication range is not an axis: no plugin takes it as an option, and an experiment would
not record it. With a model axis, give each model's checkpoint with `--checkpoint MODEL=PATH`;
without one, `--checkpoint` or `--bind option-<option>` (not both). The other bindings,
options and `--slurm-*` flags are those of `plan`.

The command first prints the array's limits, as a [robustness sweep's
array](../robustness.md#one-job-array) does (cells, how many run at once, the time limit per
task and the upper bound), then one line per cell with its run id and values, then writes
the job script, the task map, the array's record and the grid's record
`<out>/<run-id>.grid.json`, and prints the script. Each cell is planned exactly as `plan`
plans its experiment, so every check of [Plan](#plan) holds for each cell. A training (a
base experiment with a `train` block) is refused: plan it with `experiment train`. The base
experiment's [config overrides](#config-overrides) apply to every cell; they are checked once
per model against that model's checkpoint, and each diff is printed after the cells. Cells
that cannot share one array are refused before anything is written, with the two cells and what differs: another
GPU request, CPUs, memory, node features or modules, other staged scene files (models that
read other sensors), or a model that needs other models to run first. Split such a grid and
plan each part with its own `--run-id`. `--max-cells` (default 64) caps the cells and
`--slurm-array-limit` (default 1, at most 8) the tasks running at once.

What differs per cell (the run id, the model, the fault spec and the checkpoint file) is in
the task map, which the job reads as text; nothing of it is shell code. Each task copies its
own checkpoint (for a model that takes one) into its scratch folder, runs its model and
scores the run as `--evaluate` does, then copies the run home to `<out>/<cell run id>/`,
leaving out its model's transient artefacts as the model's own job does.

Nothing is submitted without `--submit`. With it, the command asks as `submit` does
(`--yes` where there is no terminal), refuses a grid that was submitted already or whose
cells have a run folder under `out`, submits the array once, prints `job <id>`, and records
the id in both records. Without `--run-id` the grid's run id is `grid-` and the current UTC
time; a cell's run id adds the digits of its experiment id.

```bash
coperceive experiment grid-status --out /home/<you>/predictions --run-id <run-id>
```

prints each cell's state as `robustness status` does, with its values, for example
`cell 2: completed <cell run id>; model=fcooper-lidar-opv2v, max_agents=2`. Read a finished
cell with `coperceive eval report <cell run id> --root <scenes> --predictions <out>`. The
cells of a grid have no submission record, so `experiment status` does not take them;
[`experiment fetch`](#fetch) takes the grid's run id and brings every finished cell home. A
cell's run has a capsule like any run (`coperceive repro export <cell run id> --capsule`), and
`coperceive repro rerun` of it is a single job that runs that one cell.

```bash
coperceive experiment grid-scores --out /home/<you>/predictions --run-id <run-id>
```

prints one line per cell with its pooled `mAP` (the numbers `eval report` gives for that run)
and writes them to `<out>/<run-id>.scores.json`. It runs no model and submits no job. A cell
without a complete scored run has the reason in place of a number; run the command again when
more cells have finished. Cells scored under different evaluation configs or presets are refused.

The grid can also be the argument itself, as JSON text that starts with `{`, in place of a
file. To submit exactly the files you read, give `--submit` the hash of the two:

```bash
cat <out>/.slurm/<run-id>.array.sbatch <out>/.slurm/<run-id>.array.tasks.txt | sha256sum
coperceive experiment grid ... --run-id <run-id> --submit --files-sha256 <the 64 digits>
```

When the script or the task map would now be another one, for example because the manifest
changed, nothing is submitted and the command says so. The hash covers the text of the two files:
the paths, the resources, the number of samples and the cells. It does not cover the list of
staged scene files (`.scenes.txt` beside them), what those files and a checkpoint hold, or the
coperceive code the tasks run: a task uses the checkout as it is when the task starts. Each
cell's run records the checkpoint's MD5 and, when it is known, the coperceive commit
([Provenance](../spec/model-plugin.md#provenance-in-runjson)). `grid-scores` does not compare
the commits.

Prepare the scenes before you write a grid, and not again while it runs, so that every cell reads
the same ones. `experiment grid` gives no warning about scenes that were prepared with other
conversion rules than the installed version has, such as OPV2V, V2XSet and V2V4Real scenes from
before v0.2.0, which have LiDAR intensity 0. Each task does, in its log
([what to do](../datasets/opv2v.md#scenes-prepared-before-v020)).

### A grid from the desktop app

**HPC Workspace → Sweeps** builds a grid over several models of one plugin, alone or with one
fault field that has several values, with the server's own `coperceive experiment grid`.

1. Read the cluster's models, choose the plugin and tick **Compare several models**.
2. Pick the dataset of your prepared scenes in **Trained on**. The app does not know which
   dataset a scenes folder holds, so this only filters the list by what each manifest says. The
   page and the dialogs warn when the ticked models were trained on different datasets.
3. Type each model's **Checkpoint** (an absolute path inside the server's data or code
   folders), then tick the model. A model whose manifest declares a checkpoint cannot be ticked
   before it is named, nor can one that needs other models to run first; its row says why. A
   model that finds its weights through `ckpt_root` can be ticked: its row asks you to give
   `ckpt_root=<path>` under **Model options**.
4. Give several values to one fault field, or to none. Other fault fields can hold one value
   each: every cell then has that fault. Fields for one agent's faults come from the viewer
   ([Make it a sweep](fault-studio.md#make-it-a-sweep)). Without a fault each model is one cell
   and the seeds are not used. A comparison has no LiDAR calibration faults and no repair,
   because `experiment grid` has neither; make one sweep per model for these.
5. **Write job array…** and **Submit job array…** work as for a [robustness
   sweep](robustness.md#from-the-desktop-app). The second dialog lists every cell and passes
   `--files-sha256` of the script and the task map on the page, so those files are submitted
   and no others. If the connection breaks while you submit, choose **Write job array…** once
   more: when the array was submitted, the page follows it.
6. The results matrix has the models as its rows. **Refresh task states** asks what
   `grid-status` asks. **Collect the scores…** runs `grid-scores` once you confirm it, as soon
   as one task has completed; the cells then show their numbers, and a cell without one says
   why. Collect again when more tasks have completed. When tasks failed, the page says how many
   and where their logs are. When a fault field has several values, a chart under the matrix
   draws the metric against it, a line per model, with a table of the same numbers.
7. **Open run** on a completed cell opens it in the viewer. It copies the files that **Open
   predictions** copies, with the cell's `contribution.json`
   ([agent contribution](agent-contribution.md#a-run-on-a-cluster)) and `capsule.json`
   ([capsule](../eval.md#capsule-in-the-viewer)) when you wrote them into its run folder on the
   server.

The page takes at most 64 cells and 1 to 8 tasks at once. Models that need another GPU
request, CPUs, memory or sensors cannot share one array, and coperceive then writes nothing.
Use the command line for these and for several values in more than one fault field.

## More detail

- [Experiment grid](../spec/experiment-grid.md): the grid file, its cells and its record.
- [Run a model](../models.md): `model run --slurm` and its job script.
- [Repro card and capsule](../spec/repro-card.md): the experiment, run and job blocks.
- [Evaluate on HPC from the app](evaluate-on-hpc.md): the desktop app's own submission, Job watch and Run history.
- [ADR 0029](../adr/0029-experiment-plans-score-their-selected-scenes.md): how an experiment's job from the app and from the command line compare.
