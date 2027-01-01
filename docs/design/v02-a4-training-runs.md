# v0.2 item A4: training runs

Written on 2026-12-22 against `release/v0.2.0` at `2e18f74`, and brought up to date on
2026-12-24 after the first cluster run of a4a, on 2026-12-25 for a4a2 and on 2026-12-26 for
a4b. This is the plan
for the whole item; it lands with the first part (a4a) and later parts keep it up to date.
Code is named by module and function, not by line, so the references stay true as the files
change. Anything neither the code nor a recorded run settles is marked **unverified**.

## What the item is

A person starts a training job from an experiment, with the same confirmation rule as every
other cluster action; watches loss and validation curves while the job runs, read over the
existing SSH connection with no new port; sees the run's checkpoints, resumes from one
through the same command path, and picks the best one to evaluate.

## What exists today

- **A job script renderer with header rules.** In `coperceive/models/slurm.py`: the planner
  `plan_sbatch`, the grammar of a run's own GPU request and node features (`validate_gres`,
  `validate_constraint`), the module guard (`MODULE_GUARD`), the log folder rule
  (`validate_logs_dir`) and `submit`. `model run --slurm` reaches it through `_emit_slurm` in
  `coperceive/models/commands.py`. a4a moves its header, module and `PYTHONPATH` blocks into
  functions both job kinds call (`sbatch_header`, `module_lines`, `pythonpath_line`,
  `resource_request`); the bytes `model run --slurm` writes do not change.
- **A child process boundary.** The parent starts a plugin with an argv list, no shell and
  an environment built from an allow-list (`ALLOWED_ENV` and `child_environment` in
  `coperceive/models/runner.py`); the interpreter is the manifest's or `--plugin-python`
  (`plugin_interpreter`, same module).
- **A manifest that knew two commands.** `Commands` held `batch` and `live` only, and any
  other key is refused by `_Node.done` in `coperceive/models/spec.py`.
- **A safe config reader in the OpenCOOD plugin.** `CheckpointConfigLoader` in
  `plugins/opencood/coperceive_opencood_model/opencood_config.py` reads YAML as data and
  refuses Python tags; the plugin reads checkpoints as `.zip` archives only (`extract` in
  `opencood_checkpoint.py`, same folder).
- **Log and file tails over SSH in the app.** `tail_log` in `src-tauri/src/job_watch.rs`
  and the byte-offset tail of a growing JSON-lines file, `tail_predictions` in
  `src-tauri/src/job_report.rs`: size first, then bytes from an offset, complete lines
  only, restart when the file shrank.
- **Nothing for training.** Before a4a there was no train command, no curve file, no
  checkpoint list, and no training block in the capsule schema
  (`docs/spec/repro-card-v2.schema.json`).

## Parts

Each part is its own pull request and can merge alone.

| Part | What it adds | Needs |
| --- | --- | --- |
| a4a | The engine below the experiment layer, first half: the manifest's `train` block, the OpenCOOD plugin's training entry, `coperceive model train` (local, or a Slurm job script through the planner of `model run`), resume. This document. | nothing |
| a4a2 | Second half, split off to keep a4a reviewable (this pull request, after a4a and its follow-up merged): the curve file with its follower and reader, the checkpoint list and best-checkpoint rule (`coperceive model checkpoints`), the `writes.curve` patterns of the train block. | a4a |
| a4b | `coperceive experiment train`: a training block in the experiment and capsule format, mapped onto a4a's request; the run record; a checkpoint packaged for evaluation without hand work (`coperceive model package`). This pull request; see "a4b in detail". | a4a2, the experiment commands (a3d), the capsule writer (a1b) |
| a4c | The app's training screen, first half (this pull request): start a training and resume one through the shared confirmation dialog, the checkpoint table with Resume, the job's state, the trainings kept on this computer; the app's renderer of the training's command and its side of the parity cases (`tests/fixtures/plan_parity/train_cases.json`). See "a4c in detail". | a4b, the dialog (a3c) |
| a4c2 | The training screen's second half, split off before a4c was written to keep it reviewable (this pull request): loss and validation curves read while the job runs over the existing SSH path (`coperceive model curve`), and a notification when a training ends. See "a4c2 in detail". | a4c |
| a4c3 | Evaluate for a checkpoint in the app: packaged on the server, then opened as a new evaluation (this pull request). Split off from a4c2 to keep both reviewable. See "a4c3 in detail". | a4c2 |
| a4d | The write-up of the real run (train, resume once, evaluate the result) and what it showed about resume (this pull request, documents only). See "a4d in detail". | a4a to a4c3, a4e |
| a4e | The job script passes the scheduler's stop on to `model train`, so that a job at its time limit ends with 4 and its closing lines. See "A job stopped at its limit" under Decisions. | a4a |

**The app cannot start a training before a4c.** The parts before it change no app code.
`model run --slurm` scripts are byte-identical before and after.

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
  planned. A folder that holds no checkpoint (only the log and, with a4a2, the curve file of
  a refused or failed start) is used again.
- **Resume needs the pickle opt-in.** The installation loads the checkpoint with plain
  `torch.load`. The entry therefore asks for `--option trust_checkpoint_pickle=true`, the
  option the plugin already uses for the same risk.
- **The job writes into the run folder directly.** Checkpoints and the log (and, with a4a2,
  the curve file) sit on shared storage from the first epoch: a job stopped at its time
  limit keeps what it finished, and the files can be read while the job runs. Scratch holds
  temporary files and, with `--stage-data`, a copy of the dataset roots.
- **A job stopped at its limit ends with 4, as the command does (a4e).** A scheduler may send
  TERM to the batch shell alone: by its manual, Slurm signals only the parent process of a
  job unless the site sets `SignalChildrenProcesses`. The job script first relied on
  `model train` getting the TERM as well. In a job that ran into its limit it did not: the
  training went on until KILL and no closing line was printed. Now the script starts
  `model train` in the background, its trap passes TERM and INT on, and the shell waits until
  `model train` has ended, prints its closing line and ends with that status.
  - *Background and `wait`*, because bash runs no trap while a command in the foreground
    runs. A trapped signal ends `wait` early with a status of its own, so the script waits
    again after each signal and keeps the status of the last wait.
  - *The trap is set after the start*, when the process id is known. A TERM before that ends
    the shell, as one during the staging does; nothing was trained yet. One that reaches
    `model train` in its first seconds ends it with 143 instead of 4, for the same reason.
  - *INT is trapped too*, because a background command starts with INT ignored and an INT
    would end the waiting shell without it. `model train` sets its own handlers for both.
  - *After `model train` has ended* the shell ignores both signals, so a late one changes
    neither the exit status nor the removal of the scratch folder.
  - *A second stop changes nothing.* It comes where a site signals every process, or from a
    cancel after the limit. `model train` only notes it until its closing lines are out.
  - *A training that ended with 0 before `model train` saw the stop is finished*, so the job
    ends with 0. `model train` looks once a second. The other side of this: where a site
    signals every process, a training that answers TERM within that second by ending with 0
    counts as finished too. One that TERM itself ends counts as stopped.
  - The alternatives were `#SBATCH --signal=B:TERM@60`, which asks for an earlier signal and
    costs every job a part of its limit, and `exec` in place of the shell, which would leave
    nobody to remove the scratch folder.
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
- **Every train block has curve patterns (a4a2).** `writes.curve` is required, not
  optional: every training plugin then has a curve and a best checkpoint, and the only two
  train blocks (the OpenCOOD plugin's and the tests' fake trainer's) have one. Only its
  validation line is optional, for a training that validates nothing.
- **Best checkpoint (a4a2).** Epochs count from 1 in the curve file, so the validation
  point of epoch N belongs to checkpoint N. The best checkpoint has the best validation
  value for its own epoch; of equal values the earliest wins; without a validation value
  for any listed checkpoint there is no best one, and the command says so.
- **One curve file per run folder (a4a2).** A second start in a folder whose first start
  wrote no checkpoint (it was refused, or failed in its first epoch) continues the same
  curve file by the same rule as a resume: steps the first attempt reached keep its values.
  A start for another plugin or model than the file's header names is refused, so the
  header stays true.
  The alternative, a new curve file for such a start, would have to rename or remove a file
  and gives a resume and a restart two different rules; the guide says to choose another
  run id for a curve of one attempt. A later version can mark attempts with a new kind of
  line, which a version 1 reader skips.
- **Tests read lines built from the patterns themselves (a4a2).** The OpenCOOD manifest's
  patterns have to spell out the shape of the installation's two kinds of log line, as the
  train block already spells out the checkpoint file name: the bracketed counters, `||`
  before each value, and the words of the validation sentence are interface facts the
  patterns must state. The tests of those patterns use lines made only of those facts and a
  generic progress-bar tail, with invented term names, invented numbers and number formats
  of the tests' own. No line of a real log and no format string or line of the
  installation's code is copied.

## Formats

- **Train block and entry arguments:** `docs/spec/model-plugin.md`, section Training.
- **Run folder** `<out>/<run id>/`: `train.log`, the checkpoint files, and whatever the
  plugin's training writes (OpenCOOD: `config.yaml`, event files); with a4a2 `curves.jsonl`.
- **Job script:** `<out>/.slurm/<run id>.train.sbatch`, job name `train-<plugin>-<run id>`.
- **Curve file (a4a2):** `coperceive-training-curve`, version 1; one JSON object per line: a
  header, then `train` and `validation` points with `epoch`, `iteration`, the named values
  and `elapsed_s`; no path, host or user; 32 MiB at most. Its page is
  `docs/spec/training-curve.md`.
- **Checkpoint listing for programs (a4a2):** `model checkpoints --json`,
  `coperceive-training-checkpoints` version 1 (names, sizes, times, the best one; no path).

## What the OpenCOOD entry relies on

Read from an OpenCOOD installation at the commit the zoo design note pins (`31ba160`). One
short cluster run of a4a (one epoch of the F-Cooper LiDAR model on a small OPV2V split, one
resume for a second epoch, then an evaluation of the result with `model run`; details in its
pull request) exercised part of this list; the last column says what it showed. That run
did not record the installation's commit, so that its installation was at `31ba160` is
**unverified**. Rows the run did not exercise rest on reading alone and stay **unverified by
execution**.

| Name | Used for | In the cluster run |
| --- | --- | --- |
| module `opencood.tools.train`, run as `__main__` | the training entry | ran |
| arguments `--hypes_yaml`, `--model_dir` | with a model directory the module reads `<dir>/config.yaml`, not the given file, and writes only into `<dir>` | confirmed: the run folder's copy set the epochs the run stopped after; checkpoints and event files were written into the run folder; the checkout's git status was unchanged after the first job (not checked again after the resume) |
| config keys `root_dir`, `validate_dir`, `train_params.epoches` | dataset roots and the number of epochs (there is no step limit) | confirmed |
| config sections `train_params`, `optimizer`, `lr_scheduler` | the sections an override may change | not exercised: no override was given |
| config keys `train_params.save_freq`, `train_params.eval_freq` (the epoch number modulo each), `train_params.batch_size` | how often a checkpoint and a validation value are written; overridable; a value below 1 is refused | only `save_freq` and `eval_freq` of 1 ran (a checkpoint and a validation value after each epoch); the modulo rule for other values is not exercised |
| files `net_epoch<N>.pth`, written after epoch N | checkpoints; the newest one is where a resume continues | confirmed for epochs 1 and 2; the resume continued from the one checkpoint in the folder, so the choice among several was not exercised |
| pattern `*epoch*.pth` in the model directory | how the module finds the newest checkpoint; any other file of that shape in the run folder is refused | not exercised |
| file `latest.pth` in the folder | treated as a finished training: refused | not exercised |
| environment `SLURM_PROCID`, `RANK`, `WORLD_SIZE`, `LOCAL_RANK` | switch on distributed training: removed before the module starts | with them removed, the module said it was not using distributed mode inside a Slurm job; a run with them kept was not tried |
| eight data-loader workers, fixed in the module | the train block asks for eight CPUs | not visible in the log |
| progress text of each training step, written by a progress bar: the epoch (counted from 0), the step and the number of steps in the epoch, then each named loss term with its value | a4a2: train points and their named loss terms | confirmed, epochs from 0; the text is written with carriage returns and reached the redirected log |
| one sentence per validated epoch with the epoch (counted from 0) and the validation loss | a4a2: validation points (a loss; no accuracy metric) | confirmed, epochs from 0; the progress bar ends without a line end, so the sentence follows the bar's last text in the same line of the log. The first replay of a4a2's follower over the log found no validation point for that reason; the follower now reads every match in a line |
| event files written through `tensorboardX` | not read | one per start, in the run folder; each file name ends in the host name of the machine that trained, so a4b leaves them out of anything it packages |

## a4b in detail

Written on `af84fe1`, which holds a4a and a4a2 (`model train`, the curve file,
`model checkpoints`), the experiment commands of a3d to a3f and the capsule writer of a1b.

- **One planner.** `coperceive/models/experiment_train.py` turns the experiment and the
  `--bind NAME=PATH` values into a `model train` argument list (`model_train_argv`), parses it
  with `model train`'s own parser (`train_arguments` in `coperceive/models/commands.py`) and
  plans it with the functions `model train --slurm` itself calls (`prepare_train`,
  `plan_train_slurm`, split out of the old `_train` and `_emit_train_slurm` without a change to
  what they print). The list is printed as `same job as: coperceive model train ...`; every
  value is passed as `--flag=value`. Tests compare the script byte for byte with the one
  `model train --slurm` writes for the same request typed by hand, and run the printed line
  again; the cases are in `tests/fixtures/plan_parity/train_cases.json`, which a4c also reads
  for the app's side.
- **The training block.** The experiment gains an optional `train` object, `{epochs, seed,
  resume}`, and the run block an optional `training` object (below). Both are left out of the
  JSON while they are not set, the rule `model.code.package` and `job.flags.eval_preset`
  already follow, so every experiment, run record and capsule written before keeps its bytes
  and its ids (tested on the capsule fixture). The rest of a training maps onto the existing
  fields: `model`, `config.overrides` (each a section and a key and a number or switch, passed
  in order as `--override`; an evaluation carries the same field as the one option
  `config_overrides`, which `experiment train` refuses), `config.base_sha256` (checked
  against the bound config file),
  and, for a resume, `checkpoint` (file name and size checked against the bound checkpoint).
  `eval` and `fault` must be `null`; `dataset` and `split` are recorded as stated and printed
  as a note, because the training's data folders are not prepared scenes. The capsule check
  holds these rules (`training_problems` in `coperceive/repro/capsule.py`), and `experiment
  plan` and `submit` refuse an experiment that trains, and `experiment grid` refuses it as
  its base, in the same words. The rule that a capsule's job carries the experiment's config
  overrides as an option does not touch a training, whose capsule has no job block. The
  app's evaluation planner (`src-tauri/src/experiment_plan.rs`, the experiment builder's
  preview) refuses a training in the same words, so the app never plans one as an evaluation
  job; the refusal case in `train_cases.json` holds both sides to that text.
- **What the run record does not show.** Which data a training read is recorded only as the
  experiment states it (`dataset`, `split`, which may be `null`): nothing fingerprints the
  training's data folders. A later part could add a fingerprint written by the job itself
  (for example the sha256 of the top-level listing of `train_root` and `validate_root`,
  computed inside the job, where the files are local).
- **Bindings** of a training: `out`, `config`, `train_root`, `validate_root`, `resume_from`,
  `manifest`, `python`, `logs`, `plugin_python`. `--slurm-time` is required, as for
  `model train`.
- **Print first.** The script is printed before anything is submitted. `--submit` asks on a
  terminal (default no) or takes `--yes`, never trains into a run folder that exists and
  never takes a run id that was submitted, and writes the submission record with
  `kind: train`, the run folder's parent as its results folder and the manifest path.
  `experiment status` reads it unchanged.
- **The run record.** `experiment fetch` of a training reads the run folder in place (the
  job wrote into it), copies its small files (the log and the curve file; never a checkpoint
  or an event file) and writes `run-record.json`: the run block with `training`, which lists
  each checkpoint by epoch with the validation value of its epoch, the best one by a4a2's
  rule, the sha256 of the files the plugin packages with a checkpoint and of the curve file
  with its point counts. Status is `complete` for a completed job that wrote a checkpoint,
  `partial` for another end after a checkpoint, `failed` without one (also for a completed
  job). A checkpoint's epoch is the number in its file name, 0 included. What a training does not record is `null`.
- **Packaging.** `coperceive model package` (a sibling of `model checkpoints`, so it works on
  any run folder, also one `model train` started) writes the best checkpoint, or one named,
  into `<to>/<run-id>-<checkpoint>.zip` with the run folder's files the train block's new
  `writes.package.files` names (for OpenCOOD `config.yaml`), stored, with fixed times and
  modes: the same checkpoint gives the same bytes. Event files never go in. A checkpoint is
  refused when it is empty, when the plugin declares `checkpoint_format: zip` and the file
  does not read as a whole zip archive or a member fails its checksum (nothing is loaded),
  and when its size changes while it is copied. Beside the archive, a provenance file without
  paths names the run, the checkpoint and why it was chosen, the digests and, for a training
  that `experiment train` submitted, the experiment and job ids. The command prints the
  `--option` and `--bind` for an evaluation and the experiment's `checkpoint` block, so
  `experiment fetch` of that evaluation compares the md5 the run recorded with it. `experiment
  plan` prints the provenance as a note when the bound checkpoint has such a file beside it.
- **Not in a4b.** The app's training screen and its renderer of the training job (a4c); a plan-time check of the overrides by the plugin's entry
  (risk above); a job spec for training jobs, so a capsule of a training could be rerun with
  `repro rerun` (the `job` block describes `model run` jobs only); `repro export --capsule` of
  a training run. Each would be a later part.

## a4c in detail

- **The app renders a command, not a second script.** As for a sweep's job array (ADR 0030),
  the app builds `coperceive experiment train <experiment> --bind=... --slurm-time=...`
  (`src-tauri/src/training.rs`) and the cluster's own coperceive checks the training and
  writes the script. The alternative, a script renderer in the app, would be a second copy
  of the planner. The parity cases hold the command word for word on the app's side, and on
  the command line's side its script byte for byte against the same training typed by hand.
  The one difference is where runs go: the app always uses `<results folder>/training`.
- **The experiment travels in the command.** `experiment train` takes the experiment as JSON
  text in place of a file. Copying a file first would be a write the shown command does not
  show, and `model train` records no submission for `experiment status` and `fetch`. The app
  takes at most 64 KiB, and its JSON reader is set to keep decimals exactly.
- **Two confirmed steps.** The first command writes the script and submits nothing; the page
  shows the script; the second is the same command with `--submit --yes --script-sha256=...`,
  a new flag that submits only the script that was read.
- **A run id is submitted once.** Just before `sbatch`, `experiment train --submit` creates
  `<out>/.slurm/<run id>.train.submitting`, which only one command can create, and removes it
  when the submission record is written or `sbatch` has refused. While it is there the run id
  is refused, as for a sweep's array. So a submission whose connection was lost can be tried
  again: the app takes the job id from the record when that names the same script, and
  otherwise shows the refusal, which says how to look for the job.
- **A resume is a new run** of the same experiment with the checkpoint's name and size, bound
  to the checkpoint of the earlier run: `--submit` never trains into a run folder that
  exists. The form asks for the epochs in all and the time limit, and starts with the plugin
  options of the earlier run except `trust_checkpoint_pickle`: the consent to unpickle is for
  one checkpoint, so every resume asks for it again.
- **Read only on request.** The job's state comes from the job watcher and the checkpoints
  from `coperceive model checkpoints --json`, which now gives each checkpoint's validation
  value. A listing with a hostile name, or over 1 MiB, is refused whole. A job that ended
  without a run folder has no `train.log`, so the page then names the job's Slurm log alone.
- **Kept on this computer:** the last 20 submitted trainings, checked when they are read.
- **Not in a4c:** live curves (a4c2) and Evaluate (a4c3); a list of trainings started elsewhere.

## a4c2 in detail

- **The cluster's coperceive reads the curve, once per request.** No command printed the curve
  before, so there is one more read-only command, `coperceive model curve`. Fetching the file
  whole was the alternative: up to 64 MiB a minute, and a second reader of the format in the
  app. The command opens the file, reads it and ends. A last line without its end is left out,
  and a file whose first line is not complete yet counts as no curve so far.
- **Thinned, never averaged.** The app asks for at most 400 training steps and 400 validation
  epochs. The steps are cut into equal parts; each part keeps its lowest and its highest value
  (the earliest of equal ones), and the first and the last point stay. So a spike of the loss
  stays visible, and the best validation value is always among the points. Where the steps
  between two kept points have a value that is not a finite number, the first of them stays
  too, so no line hides one; a curve with such values has half as many parts to make room. The
  answer and the page say how many points there are in all. An answer over 1 MiB, or one with
  more than 16 names of training values, is refused.
- **The loss and the validation value are two charts over one epoch axis**, because their
  scales differ. The training line is solid; the validation line is dashed with a mark at each
  epoch, and the best one has a ring. Both break at a value that is not a finite number, and a
  note counts those of the two drawn values only. Tables below hold the same numbers. The app
  draws no conclusion from them.
- **A resumed run's curve starts at its checkpoint.** A resume in the app is a run of its own
  with a curve file of its own; the page names the checkpoint, and the earlier epochs stay with
  the earlier run.
- **The pace.** While a job has not ended, its state is read once a minute, also behind another
  page: a notification needs it, and Job watch does the same. The checkpoints and the curve are
  read along while the job runs and its section is on screen, and once more when the job is seen
  to have ended, whichever page is in front, because the notification leads to them. After that
  only Refresh reads. A connection that is lost does not end the reads; a job that the
  scheduler answers it has forgotten does. These reads follow one another, one training after the other; Refresh does
  not wait for them.
- **One read is shown at once.** The state, the checkpoints and the curve of a read appear
  together. When only the state was read, or a part failed, "no run folder" and "nothing
  written" are dropped unless the job still waits, since it may have written in between.
- **A training's end goes through the notifier of the other jobs** with the same setting. An
  ended training is marked on this computer and not asked about again after a restart; one that
  ended while the app was closed is not announced, as for every job.
- **Not in a4c2:** evaluating a checkpoint from the app (a4c3), cancelling a training from the
  app, its log on the page, and trainings that were started elsewhere.

## a4c3 in detail

- **Packaging runs on the login node up to 1 GiB.** `model package` reads the checkpoint three
  times (the check that it is whole, the copy with its digest, the archive's digest) and writes
  it once; it loads nothing. Using an archive again writes nothing and reads both files twice.
  Making it part of the evaluation job would have changed the job script of every evaluation.
  Above 1 GiB the app names the command to run in a job. How long 1 GiB takes depends on the
  site's file system: **unverified**.
- **An archive that is there is used only when it is this checkpoint's.** `--reuse` recomputes
  the digests: the archive must be the one its provenance file describes, and each file in it
  must equal the run folder's file byte for byte. Anything else is refused as before.
- **Where archives lie.** `<results folder>/training-packages`, beside the runs, which only read
  what they wrote. A checkpoint had to lie in a data or code folder; the checks of a
  checkpoint's own path now also accept this one folder. Every other path keeps its rule, and
  so does a link that leads out of the folder. The folder is compared as the profile writes it:
  where the results folder is itself reached through a link, the archive is refused, and the
  message names the folder and what to do. A sweep over several models
  (part a5g) keeps the old rule: its checkpoints must lie in a data or code folder.
- **Evaluate opens New experiment**, and its note has **Use New evaluation instead**: New
  experiment lists only models with a `zoo` block, and only for a dataset the app has indexed.
  (While New experiment had a setting, Evaluate opened New evaluation where it was off.) It
  fills in the server, the model, the archive and the training's interpreter (the server's
  default where the training named none) and starts nothing. The consent to unpickle the
  checkpoint is never filled in. New experiment lists models once a dataset is chosen, which
  only the user can do, so the checkpoint waits for that, and is filled in again when another
  dataset has emptied the model. New evaluation holds one plan and watches its job: the plan is
  closed, and the page says that and names the job.
- **The newest of two that fill New experiment in wins, and what stays is said.** The viewer's
  Fault studio fills the same steps. A checkpoint that arrives ends an open Fault studio
  request, also one whose scenes are still being read; a request that arrives ends a
  checkpoint, also one that still waits for its dataset. So one note stands above the steps,
  never two that contradict each other. A checkpoint clears neither the ticked scenes nor the
  faults nor the config overrides that are on the page: they can be the user's own work, so the
  note names them and the job has them unless the user changes them. A Fault studio request
  ticks one scene, so the note says how many of the prepared scenes are ticked when it is not
  all of them. A plan that was checked before is closed, which the note says as well. The config
  that an opened experiment file names is left out, as for a Fault studio request, because
  Check plan would refuse a checkpoint with another config; the note says that too.
- **Not in a4c3:** a checkpoint evaluated without the user's steps in between, packaging a
  checkpoint over 1 GiB from the app, and a training's checkpoint handed to a sweep.

## a4d in detail

A few hundred training steps of the F-Cooper LiDAR model on the small OPV2V split of a4a's
run, in two jobs planned and submitted by `experiment train`, and an evaluation of the best
checkpoint planned and submitted by the experiment commands. No code changes.

The run was made before a4e. Its first job reached its limit while the second epoch was
being validated, and ended without the closing lines; the checkpoints of both finished
epochs and the curve were kept. A job with the same stop handling and a stand-in trainer,
made to run into its limit, ended the same way: the stop never reached its training. That is
taken as the cause in the real job too, where it was not recorded. a4e fixes it ("A job
stopped at its limit" under Decisions). What else the run showed:

- **The checkpoint is written before the epoch is validated**, so a stop during the validation
  leaves a checkpoint without a validation value. The best-checkpoint rule passes it over, and
  a resume starts with the next epoch, so the value never comes. The guide says so. Validating
  it afterwards would need a validation-only start of the installation's module, which has none.
- **A resume restores the weights, not the training.** The installation saves the model's
  weights alone: the optimiser starts anew, and names that do not match are skipped without
  a message. The training loss rose for some steps after the resume. That fits a new
  optimiser, but no uninterrupted run was made to compare with. The plugin's page says what is
  carried over. Saving more would mean changing the installation's code, which is the user's.
- **The time of a step differed widely between two GPU nodes.** The cause was not
  established. The guide says how to choose a limit from a first epoch.
- **The checkpoint is no usable detector**, although its validation loss was the lowest of the
  run. The training was short and used a small share of the dataset; whether that is the cause
  is not established. Evaluating it on the scene with and without the recorded intensity gave
  about the same score, so the intensity is not the cause.

## Risks

- **Part of the above has run only in a few short runs** (the table says what the first one
  showed; see also "a4d in detail"). The rows they did not exercise rest on reading the
  installation's code, and the runs give no evidence about how good a model trained in full is.
- **An override changes one key.** A value the config repeats through a YAML anchor keeps
  the file's value elsewhere; the guide says so.
- **Overrides are checked against the config inside the job**, not when it is planned: the
  planner checks only their form and section. A mismatch ends the job at once with a
  message in `train.log`. a4b does not run the entry's check at plan time: that needs a new
  argument of the plugin's training entry (a check-only start in the plugin's interpreter on
  the login node), so it is left to a later part.
- **A validation set smaller than one batch** makes the installation's validation fail;
  the entry does not count frames.
- **The trained checkpoint is not an archive.** `model run` reads `.zip` files. Until a4b
  the guide zipped `config.yaml` and one checkpoint by hand; `model package` does it now.
- **The grace between TERM and KILL at the time limit is the site's.** Slurm's default is
  30 s (`KillWait`). `model train` notices a stop within about 1 s, waits 10 s for the
  training to end, then kills it; reading the rest of the log and removing the scratch folder
  come after that. So about 19 s are left for those two when a training ignores TERM. A site
  that sends KILL sooner, or a training process that even KILL does not end (stuck in a
  driver or on a disk), ends the job before the closing lines, and the scratch folder then
  stays. With `--stage-data`, removing a large copy can outlast the site's wait: the closing
  lines are there, but the job is killed during the removal, so its own status is not 4 and
  a part of the copy stays. Finished checkpoints are kept either way.
- **The seed** sets Python's, NumPy's and torch's generators; it does not make two runs
  identical.
- **Manifest patterns are regular expressions run by the parent (a4a2).** A manifest
  already names the command to run, so this adds no new trust; lines over 8 KiB are skipped.
- **The curve file may fail while the training runs (a4a2).** A full disk or a quota stops
  the following with one message; the training and its supervision go on, and anything
  else that goes wrong while following stops the training before the error is reported, so
  no training is left running on its own. A follower killed in the middle of a write leaves
  half a line, which the next follower ends before it appends.

## Real verification

In general terms; commands, job ids, hardware and measured values go into the pull requests.

1. a4a and a4a2: a short training of one zoo model family from an installation's own config
   on a small split, a few hundred training steps on one GPU; the log (and the curve file)
   grows while the job runs; one resume for one more epoch; the result zipped and evaluated
   with `model run`. For a4a this ran without the curve file: one epoch, one resume for a
   second, and an evaluation of the zipped result. That the log grows while a job runs was
   not observed (each log was read after its job had ended). a4a2 adds two checks: the
   follower run over the log that a4a's run left (two attempts: the first epoch and the
   resume), and a new short run of the same kind whose curve file is read while the job
   runs, followed by `model checkpoints` on its run folder. Its pull request says which of
   them ran.
2. a4b: an experiment train plan of the model a4a's run trained, compared byte for byte with
   `model train --slurm`'s script for the same request; the best checkpoint of a4a2's run
   packaged and an evaluation experiment planned on it, whose plan names that checkpoint
   and its provenance. Its pull request says which ran.
3. a4c: the app's commands run against a4a2's and a4b's run folders and compared with
   the command line's script and checkpoint list; a start from the desktop app on a Mac stays
   **unverified** here, with steps for the maintainer.
4. a4c2: the app's curve reader run on a copy of a real training's run folder and compared with
   the curve file number by number, also with a copy cut in the middle of a line and one that
   grows between two reads. Its pull request says what ran.
5. a4c3: a checkpoint of a real training packaged with the command the dialog shows, used again,
   and refused once the run folder has changed; the checkpoint checks of a new evaluation run on
   the archive. Its pull request says what ran.
6. a4d: a few hundred training steps in two jobs submitted by `experiment train`, before a4e:
   the first ended by its time limit, the second a resume as a run of its own; its best
   checkpoint packaged and evaluated on a test scene that was in neither data folder, once
   with intensity 0 and once with the recorded intensity. Its pull request holds the measured
   values.
