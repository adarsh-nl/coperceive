# Run an experiment on a cluster

An experiment file says what to evaluate or, with a `train` block, what to [train](#train): the dataset and scenes, the model and its checkpoint, the evaluation rules and any faults. It holds no paths and no cluster names, so the same file works on any cluster. `coperceive experiment` turns it into one Slurm job, submits it when you say yes, follows it and brings the results back with a run record.

Run these commands on the cluster's login node, where Slurm's `sbatch`, `squeue` and `sacct` are. The job they write is exactly the job `coperceive model run --slurm --evaluate` writes for the same inputs ([Run a model](../models.md#slurm-mode-and-provenance-timings)); the command prints that `model run` command line, so you can compare.

## The experiment file

The file is one JSON object: the `experiment` block of a [reproducibility capsule](../spec/repro-card.md#experiment). A whole capsule (a version 2 repro card) works too: its `experiment` block is used. An example for the registered OpenCOOD model `cobevt-lidar-v2xset` on two scenes:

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

A different `model.manifest_sha256` or `plugin_version` is a `note:` line, not a refusal: an edit of any entry of a manifest changes the file's hash. These are not checked when planning: `split.listing_sha256`, the checkpoint's `sha256` and `md5` (hashing a large checkpoint is slow on a login node; `fetch` compares the md5 the run recorded), `config.base_sha256` (the job runs the checkpoint's own config) and `model.code` (`fetch` compares its commit with the one the plugin reports). Each of `listing_sha256`, the checkpoint's `sha256` (a run records only its checkpoint's md5), `base_sha256` and `model.code`, when set, prints a `note:` line, so nothing in the file is dropped without a word.

A file that does not fit the format is refused with every problem it has, one per line, so one run shows all there is to fix.

A fault spec (`fault`) is checked as `model run --perturb` checks it, with the same message: a model whose manifest says it reads nothing from its frames (`inputs.frame_inputs` is an empty list) is refused before anything is written, because the faults could not reach it (set `fault` and `seeds.fault` to `null`, or choose another model); a manifest that does not say gets one `warning:` line and the job is planned.

An evaluation preset (`eval.preset`) becomes `model run --eval-preset <id>`: the job scores under it and the result records it. A preset this coperceive does not have is refused, and so is one whose `sha256` is not this coperceive's for the same id (its rules changed since the experiment was written): the message names both hashes. `coperceive eval presets list` prints the ids and hashes this coperceive has. A preset and an `eval.protocol` that say different things are refused as `model run` refuses them. Config overrides cannot be honoured by a job of this version and are refused rather than dropped (set `config.overrides` to `[]`).

## Submit

`submit` plans exactly as `plan` does, then shows the command it will run and asks:

```text
The job is submitted with: sbatch /home/<you>/predictions/.slurm/<run_id>.sbatch
Submit it? [y/N]
```

Only `y` or `yes` submits; Enter, anything else or the end of input submits nothing. Where there is no terminal (a script, a pipe), `submit` refuses unless you pass `--yes`, after reading the plan. The script path is absolute, so a folder name that starts with `-` stays a path.

A job that loads environment modules needs the `module` command in the shell that runs it, so submit from a login shell, for example `bash -lc 'coperceive experiment submit ...'`; otherwise the job stops at once with a message that says so ([Run a model, environment modules in the job](../models.md#slurm-mode-and-provenance-timings)).

`submit` always starts a new run. A run id that was submitted before, or that already has a folder under `out`, is refused before anything is written; `--force` is never added. After `sbatch` accepts the job, `submit` prints `job <id>` and writes `<out>/.slurm/<run_id>.submission.json`: the job id, the job name, the script and its sha256, the logs and results folders, and the experiment. `status` and `fetch` read it. It holds paths of this cluster, like the job script beside it; do not share it.

## Status

```bash
coperceive experiment status <run_id> --out /home/<you>/predictions
```

prints one line such as `run <run_id>: job 123456 is running (Slurm: RUNNING)`. The state is one of `pending`, `running`, `completed`, `failed`, `cancelled` and `unknown`. `squeue` answers while the job is queued or running; once it has left the queue, Slurm's accounting (`sacct`) answers. Slurm's words map as in the desktop app: for example a job that is starting (`CONFIGURING`) or held (`SUSPENDED`) is pending, one that is ending (`COMPLETING`) is running, and `TIMEOUT`, `OUT_OF_MEMORY` and `PREEMPTED` are failed. A word outside that mapping, or a job neither of them knows, is `unknown`, with Slurm's own word when it gave one; the state is never guessed. `--out` (and `fetch`'s `--to`) expand a leading `~`, as `--bind` does.

Some clusters keep no job accounting. There `sacct` fails once `squeue` has forgotten the job, and `status` and `fetch` stop with a message that the state is not known: look at the job's log and its results folder, and ask again later. `fetch` cannot copy such a run, because it cannot tell that the job has ended.

## Fetch

```bash
coperceive experiment fetch <run_id> --out /home/<you>/predictions --to /home/<you>/runs
```

`fetch` waits for nothing: a run whose job is pending, running or unknown is refused with its state. For a job that has ended (completed, failed or cancelled) it copies the run folder from the results folder the job script names (`<results>/<job id>/<run_id>/`) to `<to>/<run_id>/`:

- only regular files of the run's own kinds (`.json`, `.jsonl`, `.parquet`, `.log`, `.txt`, `.csv`) of at most 256 MiB each; anything else, links included, is listed as `not copied` and left where it is. Coperceive writes no scene data into a run folder;
- `run-record.json`: the `run` block of a capsule, built field by field from `run.json`: status, the Slurm job id, the GPU model, counts, the five timings, each scene's `boxes.parquet` sha256 and rows, the noise the plugin reported, and `loaded_model`, the model the plugin says it loaded. A value the format cannot hold is `null`;
- `experiment.json` (the experiment as submitted) and `job.json` (the job spec), the other two blocks of a capsule. A training has no job spec; how `fetch` reads a training is under [Train](#train).

`fetch` never writes over files: a `<to>/<run_id>/` that holds files is refused. It reads `run.json` and the box files and builds the run record before it writes anything, so a run it refuses (no readable `run.json`, no run status, a box file that is not Parquet) leaves no folder behind. If it stops while it writes (a full disk, say), it says so: remove `<to>/<run_id>/` and fetch again. It warns when the checkpoint md5 the run recorded is not the experiment's, when the loaded model is not the model the key stands for in the manifest's `zoo` block, and when the plugin reports a code commit that is not `model.code`'s. A job that ended without bringing its run home is refused with the job's log file names.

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
- **What a training takes from the rest of the experiment.** `model` (plugin and key); `config.overrides`, each one a section and a key (`["train_params", "batch_size"]`) and a number, `true` or `false`, passed in their order as `--override train_params.batch_size=2`; `config.base_sha256`, which must be the sha256 of the bound config file; and for a resume `checkpoint.file_name` and `size_bytes`, which must be those of the bound checkpoint. A training scores nothing and injects no fault, so `eval` must be all `null`, and `fault` and `seeds.fault` `null`. `dataset` and `split` say which data you trained on and are recorded as you state them: the training's data folders are the plugin's own layout, not prepared scenes, so planning cannot check them and prints a `note:` instead.
- **Bindings.** `out` (the folder of training runs; the run is `<out>/<run_id>/`) is required. `config`, `train_root` and `validate_root` are the data the plugin's training needs, `resume_from` the checkpoint to continue from (only with `resume: true`, and then required). `manifest`, `python`, `logs` and `plugin_python` are as for `plan`. Model options are `--option K=V`; the OpenCOOD plugin needs `--option trust_checkpoint_pickle=true` for a resume.
- **The job's own values.** `--slurm-time` is required: training has no estimate. `--stage-data`, `--slurm-partition`, `--slurm-gres`, `--slurm-constraint` and `--slurm-scratch-template` are `model train`'s flags.
- **A submitted resume is a new run.** `--submit` never trains into a run folder that exists, so a resume submitted from an experiment gets a new run id and starts from a copy of the checkpoint, bound with `--bind resume_from=<earlier run>/net_epoch<N>.pth` (OpenCOOD continues from the newest checkpoint of the run folder it trains in, so any checkpoint can start a new run this way). To continue in the same run folder, use `model train --resume-from`.

`train` refuses a run id that was submitted, with or without `--submit`. It prints the experiment id, any `note:` lines, `same job as: coperceive model train ...`, and then what `model train --slurm` prints: the file it wrote and the script. Nothing is submitted. With `--submit` it also refuses a run id whose run folder exists, before it writes anything; the script is still printed first, then the command asks before it calls `sbatch` (or takes `--yes`) and writes `<out>/.slurm/<run_id>.submission.json`. `experiment status <run_id> --out <out>` then follows the job.

**The record of a training.** Once the job has ended, `experiment fetch <run_id> --out <out> --to <dir>` copies the run folder's small files (`train.log`, `curves.jsonl`; never the checkpoints or the event files) to `<dir>/<run_id>/` and writes `run-record.json` and `experiment.json`. The run record's `training` holds every checkpoint by epoch with the validation value the curve file has for its epoch, the best one by the plugin's rule, the sha256 of the files the plugin packages with a checkpoint (for OpenCOOD the run's `config.yaml`) and the curve file's sha256 and point counts. Its status is `complete` for a job that completed and wrote a checkpoint, `partial` for one that ended otherwise after writing a checkpoint, and `failed` for a training that wrote none, also when its job completed. Counts, timings and hardware are `null`: a training does not record them.

**Evaluate the result.** `coperceive model package` writes the best checkpoint (or one you name) into the archive `model run` loads, with its provenance, and prints the `--bind option-checkpoint=...` and the `checkpoint` block for an evaluation experiment ([Package a checkpoint](train-a-model.md#package-a-checkpoint-for-evaluation)). `experiment plan` of that evaluation prints where the checkpoint came from.

## From the desktop app

The desktop app can plan the same experiment: it maps the experiment and the same bindings onto the plan its New evaluation screen makes, and its job script then runs the job `coperceive experiment plan` writes, apart from the differences the app always has (it runs in place, without staging; [ADR 0021](../adr/0021-app-model-runs-follow-the-cli-slurm-job.md)). The two are compared in the tests, case by case. This is a preview: turn it on in **Settings → General → Experiment builder (preview)** (off by default, main window only), and **New experiment** appears in the HPC workspace.

### New experiment

The screen builds the experiment from choices, one step at a time; a step opens when the steps before it are done. A done step shows a check mark and its choice, and every step tells a screen reader in words whether it is done.

1. **Server**: one of your saved servers. The app reads its model list and its evaluation presets, read-only over SSH, and its default plugin interpreter from **Settings → Model runs**.
2. **Dataset and split**: the datasets the app has indexed on that server, with the splits it indexed: the scene indexes the dataset view keeps for the server (not the Library's scene search index). A dataset is indexed when you open its folder under the server in the sidebar; after that, choose **Look again**. Nothing is indexed from this screen.
3. **Scenes**: the scenes of that split that are prepared on the cluster (read-only `coperceive dataset status`), in the index's order, all ticked. A scene that is not prepared, still preparing, failed or stale is not offered; prepare it in the dataset's view first. The job runs and scores the ticked scenes (`split.scene_ids`).
4. **Model**: the models of the cluster's `coperceive model list --json` that have a `zoo` block, grouped by the dataset they were trained on, the scenes' own dataset first, and sorted by title. A model trained on another dataset can be chosen; the step says that its results are not in-domain. Models without a `zoo` block (Griffin's, a model of your own) are planned in New evaluation.
5. **Checkpoint**: the checkpoint file on the cluster, for a model that takes one (the model option `checkpoint`), as a full path. For a model with the `trust_checkpoint_pickle` option a box lets its pickled objects load; it is off by default, the confirmation says which way it is, and it is only for a checkpoint you trust. The plugin interpreter is optional and starts from the server's default.
6. **Evaluation**: none, or one of the presets the cluster lists. The job always scores the run after the model, under the default AP protocol; with a preset the experiment names that protocol, as an exported capsule does. For the legacy protocol of v0.1.1, use New evaluation.
7. **Faults**: none, or the fault spec of a run you already have: paste the capsule's `job.perturbation` text exactly as coperceive wrote it. The app reads it to show what it injects, in the words the viewer uses for a run's faults (for example "Faults for one agent: seed=7; agent cav-2: pose offset (x 0.5 m).") and passes it to the job unchanged; it never writes a fault spec text, and it refuses a text that is not coperceive's own, or the box ticked with no text.
8. **Resources (optional)**: the run's own GPU request (for example `gpu:typea:1`) and node features (for example `feata|featb`). Empty keeps the server's GPU default and the model's own setting.

**Check plan** maps the experiment (`experiment_plan_request`) and checks the plan as New evaluation does. The checks are listed, each with "Passed" or "Needs attention" in words, and under **Notes** one line for every fact the experiment states that the app does not check (`coperceive experiment plan` checks them). An experiment built on this screen states no hash or size, so its Notes say so and are otherwise empty; the checkpoint's size and hashes are not checked before the run, which the confirmation says too, and the run's capsule records them. **Save plan and show the job script** saves the plan on the cluster and shows the whole job script, with the walltime (`coperceive model run --slurm`'s estimate for the selected scenes, which you can change). Nothing is submitted until **Submit job…** opens the confirmation: it shows the exact script, the server, the model, the checkpoint, the scenes, the trust setting, the faults and the notes, all as they were when the plan was checked, and its focus starts on **Cancel**; Esc cancels. The job is sent only when you confirm there. Changing any choice afterwards, or while the plan is being checked or saved, drops the plan and its script.

After the submit, **Job watch** follows the job on the server it was sent to (choosing another server afterwards does not change that) and reads its results back, as for a run from New evaluation: its state and logs, the scoring record, **Open predictions** and, once it has finished, **Show capsule**. Show capsule runs the cluster's `coperceive repro export --capsule` for the run after you confirm its exact command; the capsule's `run` block is the run record (the block `coperceive experiment fetch` writes as `run-record.json`), and **Save capsule** keeps the capsule on your computer. `coperceive experiment fetch` itself reads the submission record that `coperceive experiment submit` writes, so it does not fetch a job submitted from the app.

### The app's job

What changes in the app's job for an experiment:

- the run line selects the experiment's scenes (`--scene-ids`) and records a protocol the experiment names, the default included (`--protocol default`), as the CLI's does;
- the scoring step names the selected scenes (`--scenes`), because the app scores the scenes folder in place where the CLI scores the copy that holds only them ([ADR 0029](../adr/0029-experiment-plans-score-their-selected-scenes.md));
- a fault spec is passed as the text coperceive wrote for it, unchanged. That text is a capsule's `job.perturbation`, so take it from the capsule of a run; the app checks that the text is laid out as coperceive writes it and says what the experiment's `fault` says (each number by its value, not by how it is spelled), and refuses anything else;
- the time estimate counts only the selected scenes, and a selected scene that is not in the scenes folder is refused when the plan is checked, as `coperceive experiment plan` refuses it (with a container environment the app cannot look, and `model run` refuses it when the job starts).

The app takes the bindings `scenes`, `raw`, `media-1`, `plugin_python` and `option-<name>`; the predictions folder, the interpreter, the log and results folders and the partition come from the server profile. It passes a checkpoint as the model option named `checkpoint` only. It refuses what it cannot honour or check, with what to do: config overrides, an evaluation config named only by its hash (with no preset or protocol to score under), a preset the cluster does not list or lists with another hash or another config hash, and a fault spec without its recorded text. The facts it does not read from the cluster's files (the dataset's hash, the checkpoint's size and hashes, the scene listing, the hash of the evaluation config of a protocol, the model's manifest hash, plugin version and code) are listed as notes; `coperceive experiment plan` checks them. A capsule exported from a scored run names its protocol and that config's hash, so the app plans it with that hash as a note.

## More detail

- [Run a model](../models.md): `model run --slurm` and its job script.
- [Repro card and capsule](../spec/repro-card.md): the experiment, run and job blocks.
- [Evaluate on HPC from the app](evaluate-on-hpc.md): the desktop app's own submission, Job watch and Run history.
- [ADR 0029](../adr/0029-experiment-plans-score-their-selected-scenes.md): how an experiment's job from the app and from the command line compare.
