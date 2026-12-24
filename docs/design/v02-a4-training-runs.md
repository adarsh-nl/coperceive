# v0.2 item A4: training runs

Written on 2026-12-22 against `release/v0.2.0` at `2e18f74`. This is the plan for the whole
item; it lands with the first part (a4a) and later parts keep it up to date. Line numbers
are those of the tree with a4a applied. Anything neither the code nor a recorded run settles
is marked **unverified**.

## What the item is

A person starts a training job from an experiment, with the same confirmation rule as every
other cluster action; watches loss and validation curves while the job runs, read over the
existing SSH connection with no new port; sees the run's checkpoints, resumes from one
through the same command path, and picks the best one to evaluate.

## What exists today

- **A job script renderer with header rules.** `coperceive/models/slurm.py`: `plan_sbatch`
  (`:668`), the grammar of a run's own GPU request and node features (`validate_gres` `:113`,
  `validate_constraint` `:124`), the module guard (`MODULE_GUARD` `:176`), the log folder rule
  (`validate_logs_dir` `:302`), `submit` (`:1054`). `model run --slurm` reaches it through
  `_emit_slurm` (`coperceive/models/commands.py:720`). a4a moves its header, module and
  `PYTHONPATH` blocks into functions both job kinds call (`sbatch_header` `:606`,
  `module_lines` `:644`); the bytes `model run --slurm` writes do not change.
- **A child process boundary.** The parent starts a plugin with an argv list, no shell and
  an environment built from an allow-list (`coperceive/models/runner.py:47`, `:70`); the
  interpreter is the manifest's or `--plugin-python` (`:163`).
- **A manifest that knew two commands.** `Commands` held `batch` and `live` only, and any
  other key is refused by `_Node.done` (`coperceive/models/spec.py:559`).
- **A safe config reader in the OpenCOOD plugin.** `CheckpointConfigLoader`
  (`plugins/opencood/coperceive_opencood_model/opencood_config.py:77`) reads YAML as data and
  refuses Python tags; the plugin reads checkpoints as `.zip` archives only
  (`opencood_checkpoint.py:110`).
- **Log and file tails over SSH in the app.** `tail_log` (`src-tauri/src/job_watch.rs:370`)
  and the byte-offset tail of a growing JSON-lines file, `tail_predictions`
  (`src-tauri/src/job_report.rs:137`): size first, then bytes from an offset, complete lines
  only, restart when the file shrank.
- **Nothing for training.** Before a4a there was no train command, no curve file, no
  checkpoint list, and no training block in the capsule schema
  (`docs/spec/repro-card-v2.schema.json`).

## Parts

Each part is its own pull request and can merge alone.

| Part | What it adds | Needs |
| --- | --- | --- |
| a4a | The engine below the experiment layer, first half: the manifest's `train` block, the OpenCOOD plugin's training entry, `coperceive model train` (local, or a Slurm job script through the planner of `model run`), resume. This document. | nothing |
| a4a2 | Second half, split off to keep a4a reviewable (it is written and tested, and waits for a4a to merge): the curve file with its follower and reader, the checkpoint list and best-checkpoint rule (`coperceive model checkpoints`), the `writes.curve` patterns of the train block. | a4a |
| a4b | `coperceive experiment train`: a training block in the experiment and capsule format, mapped onto a4a's request; the run record; a checkpoint packaged for evaluation without hand work. | a4a2, the experiment commands (a3d), the capsule writer (a1b) |
| a4c | The app's training screen: start through the shared confirmation dialog, live curves tailed over the existing SSH path, the checkpoint table with Resume and Evaluate; the app's renderer for the training job and its parity case. | a4b, the dialog (a3c) |
| a4d | The write-up of the real run (train, resume once, evaluate the result) and what it shows needs polishing in resume. | a4a to a4c |

**The app cannot start a training before a4c.** a4a and a4a2 change no app code and no app
renderer; the parity harness of ADR 0018 has no training case yet, and a4c adds it together
with the app's renderer. `model run --slurm` scripts are byte-identical before and after.

## Decisions

- **Training is an optional capability a plugin declares** in a top-level `train` block:
  the entry's argv, what it needs (a config file, dataset roots), which config sections a
  run may override, the job's resources, and what it writes. A plugin without the block is
  refused by name. The alternative, a registered pipeline script, would bypass the plugin
  boundary and its environment rule.
- **The OpenCOOD entry runs the user's own training module**, `opencood.tools.train`, in
  the plugin's interpreter, as that installation's command line does. Nothing is copied.
  The parent imports neither torch nor OpenCOOD.
- **The config is a file the user owns.** The entry reads it with the plugin's safe reader
  as plain data, refuses any Python tag and any `yaml_parser` that is not a bare function
  name, applies the dataset roots, the epoch limit and the overrides, and writes
  `<run folder>/config.yaml` with a safe dump. The installation then reads that file with
  its own loader, which would run tags and `eval` a parser expression; neither can be in it.
- **Overrides are a small, typed set.** `KEY=VALUE` with a dotted key under a section the
  train block lists and a number or boolean; the key must exist and keep its kind. A config
  dumped by an earlier training run (it carries tuple and numpy tags) is refused in this
  part: the hand-written file is the supported input.
- **A run is limited in epochs.** The installation has no step limit, so `--epochs` is the
  one limit; a limit in steps for other plugins is left out until one needs it.
- **"The same command path" for resume** means: the same `model train` command with
  `--resume-from CHECKPOINT`. The child's argv and the job script gain that one pair and
  nothing else (tested). OpenCOOD always continues from the newest checkpoint in the folder
  it is given, so the entry accepts the newest checkpoint of the same run folder, or copies
  a checkpoint into a new, empty run folder (another run id). It refuses the rest. `--epochs`
  counts all epochs, so a resume passes a larger number.
- **A new start is refused where checkpoints are**, when it is run and when its job is
  planned. A folder with only the log of a start that wrote no checkpoint is used again.
- **Resume needs the pickle opt-in.** The installation loads the checkpoint with plain
  `torch.load`. The entry therefore asks for `--option trust_checkpoint_pickle=true`, the
  option the plugin already uses for the same risk.
- **The job writes into the run folder directly.** Checkpoints and the log (and, with a4a2,
  the curve file) sit on shared storage from the first epoch: a job stopped at its time
  limit keeps what it finished, and the files can be read while the job runs. Scratch holds
  temporary files and, with `--stage-data`, a copy of the dataset roots.
- **The time limit must be given.** Nothing estimates a training run, so `--slurm` without
  `--slurm-time` is refused with that reason. Resources come from the train block; a run's
  own GPU request and node features work as for `model run`.
- **The training child gets no secrets.** Its output goes to the log as it is written, so
  the variables named in `environment.secrets` are not passed to it.
- **Curves come from the text log (a4a2).** The installation writes scalars to a binary
  event file through a library this repository does not depend on, so a follower parses the
  log: the progress-bar text of each step and one sentence per validated epoch. The line
  patterns live in the manifest, so the parent stays generic and runs no plugin code. The
  follower keeps no state: after a restart it reads the log from its start and writes only
  points later than the last one in the curve file, so a resumed run repeats nothing.
- **Best checkpoint (a4a2).** Epochs count from 1 in the curve file, so the validation
  point of epoch N belongs to checkpoint N. The best checkpoint has the best validation
  value for its own epoch; of equal values the earliest wins; without a validation value
  for any listed checkpoint there is no best one, and the command says so.

## Formats

- **Train block and entry arguments:** `docs/spec/model-plugin.md`, section Training.
- **Run folder** `<out>/<run id>/`: `train.log`, the checkpoint files, and whatever the
  plugin's training writes (OpenCOOD: `config.yaml`, event files); with a4a2 `curves.jsonl`.
- **Job script:** `<out>/.slurm/<run id>.train.sbatch`, job name `train-<plugin>-<run id>`.
- **Curve file (a4a2):** `coperceive-training-curve`, version 1; one JSON object per line: a
  header, then `train` and `validation` points with `epoch`, `iteration`, the named values
  and `elapsed_s`; no path, host or user; 32 MiB at most. Its page comes with a4a2.
- **Checkpoint listing for programs (a4a2):** `model checkpoints --json`,
  `coperceive-training-checkpoints` version 1 (names, sizes, times, the best one; no path).

## What the OpenCOOD entry relies on

Read from an OpenCOOD installation at the commit the zoo design note pins (`31ba160`). Each
name below was read there; none was run, so each is also **unverified by execution** until
a4d's real run.

| Name | Used for |
| --- | --- |
| module `opencood.tools.train`, run as `__main__` | the training entry |
| arguments `--hypes_yaml`, `--model_dir` | with a model directory the module reads `<dir>/config.yaml`, not the given file, and writes only into `<dir>` |
| config keys `root_dir`, `validate_dir`, `train_params.epoches` | dataset roots and the number of epochs (there is no step limit) |
| config sections `train_params`, `optimizer`, `lr_scheduler` | the sections an override may change |
| config keys `train_params.save_freq`, `train_params.eval_freq` (the epoch number modulo each), `train_params.batch_size` | how often a checkpoint and a validation value are written; overridable; a value below 1 is refused |
| files `net_epoch<N>.pth`, written after epoch N | checkpoints; the newest one is where a resume continues |
| pattern `*epoch*.pth` in the model directory | how the module finds the newest checkpoint; any other file of that shape in the run folder is refused |
| file `latest.pth` in the folder | treated as a finished training: refused |
| environment `SLURM_PROCID`, `RANK`, `WORLD_SIZE`, `LOCAL_RANK` | switch on distributed training: removed before the module starts |
| eight data-loader workers, fixed in the module | the train block asks for eight CPUs |
| progress text `[epoch E][I/N], \|\| <name>: <value> ...`, epochs from 0 | a4a2: train points and their named loss terms |
| sentence `At epoch E, the validation loss is V`, epochs from 0 | a4a2: validation points (a loss; no accuracy metric) |
| event files written through `tensorboardX` | not read |

## Risks

- **None of the above has run yet.** The progress text is written by a progress bar, with
  carriage returns; that every step reaches a redirected log is read from code.
- **An override changes one key.** A value the config repeats through a YAML anchor keeps
  the file's value elsewhere; the guide says so.
- **Overrides are checked against the config inside the job**, not when it is planned: the
  planner checks only their form and section. A mismatch ends the job at once with a
  message in `train.log`. a4b can run the entry's check at plan time.
- **A validation set smaller than one batch** makes the installation's validation fail;
  the entry does not count frames.
- **The trained checkpoint is not an archive.** `model run` reads `.zip` files, so the
  guide zips `config.yaml` and one checkpoint by hand; a4b packages it.
- **The seed** sets Python's, NumPy's and torch's generators; it does not make two runs
  identical.
- **Manifest patterns are regular expressions run by the parent (a4a2).** A manifest
  already names the command to run, so this adds no new trust; lines over 8 KiB are skipped.

## Real verification

In general terms; commands, job ids, hardware and measured values go into the pull requests.

1. a4a and a4a2: a short training of one zoo model family from an installation's own config
   on a small split, a few hundred training steps on one GPU; the log (and the curve file)
   grows while the job runs; one resume for one more epoch; the result zipped and evaluated
   with `model run`.
2. a4c: the same from the app's screen; a start from the desktop app on a Mac stays
   **unverified** here, with steps for the maintainer.
