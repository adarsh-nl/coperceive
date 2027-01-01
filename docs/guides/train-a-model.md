# Train a model

`coperceive model train` starts a training through a model plugin that declares one, keeps
its log, writes its loss and validation curves to a small file you can read while it runs,
and lists its checkpoints. With `--slurm` it writes the job script instead of training here.
The OpenCOOD plugin trains with your own OpenCOOD installation
([OpenCOOD plugin](../models/opencood.md#train)). The desktop app starts, resumes
and follows the same training ([below](#from-the-desktop-app)).

## Steps

1. Choose a folder for training runs (`--out`) on storage meant for results, and a run id
   (letters, digits, `.`, `_` and `-`, not starting with `-`). The run is `<out>/<run-id>/`.
   Checkpoints are written there directly, so a job that is stopped keeps every finished
   epoch.
2. Train. On a workstation or inside an allocation:

    ```bash
    coperceive model train opencood --model fcooper-lidar-opv2v \
      --config /path/to/your/config.yaml \
      --train-root /data/opv2v/train --validate-root /data/opv2v/validate \
      --out /results/training --run-id fcooper-a \
      --epochs 2 --seed 7
    ```

    As a Slurm job, add the cluster values. Training has no time estimate, so you give the
    limit yourself with `--slurm-time`; without it the command refuses and writes nothing:

    ```bash
    coperceive model train opencood ... \
      --slurm --slurm-partition <partition> \
      --slurm-scratch-template '/scratch/$USER/$SLURM_JOB_ID' \
      --slurm-time 02:00:00
    ```

    This prints the script and writes it to `<out>/.slurm/<run-id>.train.sbatch`. Nothing
    is submitted until you add `--submit`. Read the script first.
3. Watch it. `<out>/<run-id>/train.log` is the training's own output, and
   `<out>/<run-id>/curves.jsonl` holds one JSON object per training step and per validated
   epoch ([format](../spec/training-curve.md)):

    ```bash
    tail -f /results/training/fcooper-a/curves.jsonl
    ```

4. List the checkpoints and the best one:

    ```bash
    coperceive model checkpoints opencood --out /results/training --run-id fcooper-a
    ```

5. Resume, if you want more epochs: the same command with `--resume-from` and a larger
   `--epochs`. The last line of step 4 gives the path. The OpenCOOD plugin also needs
   `--option trust_checkpoint_pickle=true` for a resume, because OpenCOOD unpickles the
   checkpoint; without it the resume stops with exit code 3 and says so.
6. Package a checkpoint for evaluation: the best one, or one you name with `--checkpoint`
   ([below](#package-a-checkpoint-for-evaluation)):

    ```bash
    coperceive model package opencood --out /results/training --run-id fcooper-a \
      --to /results/packaged
    ```

## What the options do

- `--config` is your own training config file. The plugin reads it as plain data and writes
  the copy the training uses into the run folder; your file is not changed.
- `--train-root` and `--validate-root` are the dataset folders the training reads. In a job,
  `--stage-data` copies both into the job's scratch first (links are followed, so the copy
  holds the files themselves) and trains from the copies; use it for a subset that fits
  there, and leave it out to read the folders in place.
- `--epochs N` limits the run. It counts all epochs, finished ones included: to resume
  after epoch 2 for one more, pass `--epochs 3`. Without it the run is as long as your
  config says (for OpenCOOD, its `train_params.epoches`).
- `--seed N` seeds the random generators. Runs with one seed are comparable, not identical.
- `--override KEY=VALUE` changes one number or boolean of the config, for example
  `--override train_params.batch_size=4`. Only the sections the plugin lists can be changed,
  the key must exist in your config, and a whole number stays a whole number. It changes
  exactly that key: if your file repeats the value elsewhere through a YAML anchor, the
  other place keeps the file's value. Edit the file for anything else. In an experiment file
  the same changes are the rows of `config.overrides`
  ([Overrides of a training](experiments.md#overrides-of-a-training)). The option
  `config_overrides` of `model run` is something else: it changes the config inside a
  checkpoint for one evaluation, and `model train` refuses it.
- `--option K=V` passes a plugin option, as for `model run`. Training reads only the
  options the plugin's training entry names (for OpenCOOD, `trust_checkpoint_pickle`); the
  model's other options, such as `checkpoint` or `device`, are accepted and ignored. The
  OpenCOOD plugin refuses `code_dir` and `code_package` with a value, and
  `code_build=true`, when the training starts (for a Slurm run, at the start of the job):
  they choose the code of `model run`
  only, and training always uses the environment's own `opencood` package.
- `--slurm-gres` and `--slurm-constraint` ask for a GPU type and node features for this job,
  as described for [`model run`](../models.md#slurm-mode-and-provenance-timings). CPUs and
  memory come from the plugin's `train` block.
- **How much time to ask for.** Train one epoch first and read `elapsed_s` of its validation
  point in `curves.jsonl`: the seconds from the start of the training to the end of that
  epoch, validation included. Multiply it by the number of epochs you still want to train.
  This is an estimate, not an upper bound: the start of the training is counted in it and
  happens only once, but a later epoch can take longer than the first. The job itself takes
  longer too, because what it does before the training starts, such as the copy of
  `--stage-data`, is not counted. So leave room. The same training can take many times longer
  on one GPU node than on another. `--slurm-constraint` keeps a run on the kind of node you
  timed, but a node of that kind can still be slower when other jobs use it.
- Without `--slurm`, the command trains here. `--submit`, `--stage-data` and `--slurm-time`
  are then refused, because each would change what a job does; add `--slurm`, or leave them
  out. The options that only describe a job (`--slurm-partition`, `--slurm-gres`,
  `--slurm-constraint`, `--slurm-logs`, `--slurm-python`, `--slurm-scratch-template`) are
  ignored, as `model run` ignores them without `--slurm`.

## Resume and the best checkpoint

- **Resume is the same command plus `--resume-from CHECKPOINT`.** Nothing else in the
  training's arguments or in the job script changes. The curve file is appended to; a step
  that is trained again keeps the value it already has there, so no point appears twice.
- **A resumed training is not the same as one that was never stopped.** What is carried over
  depends on the plugin. OpenCOOD's checkpoints hold the model's weights only, so the
  optimiser starts anew ([details](../models/opencood.md#train)). In one real training the
  loss rose for some steps after the resume. That fits a new optimiser, but it was not shown
  to be the cause.
- **The OpenCOOD plugin needs `--option trust_checkpoint_pickle=true` to resume**, and
  resumes only from the newest checkpoint of a run folder
  ([details](../models/opencood.md#train)).
- **Starting again in a folder that holds checkpoints is refused**, also when a job is
  planned: no script is written. Pass `--resume-from`, or choose another run id.
- **A start that wrote no checkpoint does not use up its run id.** If the training was
  refused or failed before its first checkpoint, correct the command and run it again: the
  run folder is used again and `train.log` keeps both attempts. So does the curve file: if
  the first attempt had already trained some steps, those steps keep the first attempt's
  values. Choose another run id if you want a curve of the second attempt alone. Do not
  start a second training in a folder where one is still in its first epoch; nothing checks
  for that.
- **If the curve file cannot be written** while the training runs (the disk is full, or a
  quota is reached), the command says so once and stops following; the training goes on and
  `train.log` keeps its whole output. After freeing space, a resume fills the curve file in
  from that log. A `curves.jsonl` in the run folder that is not a curve file this coperceive
  can continue, or one started for another model, refuses the start: move it away, or
  choose another run id.
- **The best checkpoint** is the one whose epoch has the best validation value in the curve
  file (for OpenCOOD the lowest validation loss; it reports no accuracy during training).
  If two epochs have the same value, the earlier one is chosen. If no listed checkpoint has
  a validation value, none is called best and the command says why.
  A checkpoint whose own epoch has no validation value is passed over. With OpenCOOD a job
  that is stopped while it validates leaves one: you can resume from it, or package it with
  `--checkpoint`, but it is never called the best, because a resume does not validate the
  finished epoch again. `model checkpoints --json` shows `"validation": null` for it.
- **The best checkpoint is the best of its run, which does not make it good.** A validation
  loss does not say how many objects a model finds, and a short training can end with its
  lowest validation loss and still find few. [Package](#package-a-checkpoint-for-evaluation)
  the checkpoint and evaluate it before you use it.
- **Which code trained.** `<out>/<run-id>/coperceive-code.json` holds the version of coperceive
  and, when it ran from a git checkout, the commit and whether that code had changes that are
  not in it. It names a commit only when one commit made the whole run. The commit is `null`
  when a coperceive at another commit continued the folder (also when only curve points of a
  first attempt were there), when an earlier coperceive that wrote no such file started it,
  and when `--resume-from` names a checkpoint of another run folder that was trained at
  another commit or holds no such file. A resume in the same folder that is refused, or that
  ends before it adds a checkpoint or a curve point, leaves the file as it was.

## Read the curve

`coperceive model curve <plugin> --out RUNS --run-id ID` prints the loss per step and the
validation value per epoch of a run, also while it trains; `--json` prints one document with
more detail. It reads the curve file once and ends. A long training is thinned to `--points`
(500 unless you say otherwise): each equal part of the steps keeps its lowest and highest
value, the first, the last and the best validation point always stay, and nothing is averaged.
A value that is not a finite number (NaN or infinity) keeps a place between the points around
it, so a gap in the training stays visible. The output says how many points the file has.
`curves.jsonl` itself is always complete ([Training curve file](../spec/training-curve.md)).

## Package a checkpoint for evaluation

`coperceive model package` turns one checkpoint of a run into the file `model run` and
`experiment plan` take as the model's checkpoint, so nothing is zipped by hand:

- **Which checkpoint.** Without `--checkpoint` the best one, by the rule above; the command
  refuses when there is none and says why. `--checkpoint net_epoch1.pth` names one of the
  files `model checkpoints` lists; another name is refused with the list.
- **What goes in.** `<to>/<run-id>-<checkpoint>.zip` holds the checkpoint and the files of the
  run folder that the plugin's train block names for it (for OpenCOOD, the run's
  `config.yaml`), nothing else. The training's event files stay out: their names hold the
  name of the machine that trained. The archive is stored without compression and with
  fixed times, so the same checkpoint always gives the same bytes and the same digests.
- **A checkpoint that is not whole is refused**: an empty file and, for a plugin whose
  checkpoints are zip archives (OpenCOOD's are), one that does not read as a complete
  archive or whose members fail their checksums. That is what a checkpoint looks like while
  it is still being written, or after a stopped job cut it off. Nothing is loaded or
  unpickled to check it. A checkpoint that changes while it is copied is refused too.
- **Its provenance.** Beside the archive, `<run-id>-<checkpoint>.provenance.json` records the
  plugin, the model, the run id, which checkpoint (epoch, size, sha256, validation value) and
  why it was chosen, the sha256 of the other files, the archive's size, sha256 and md5, and,
  for a training that `experiment train` submitted, the experiment id and the job id. It
  holds no path. `experiment plan` prints a `note:` with this provenance when the checkpoint
  you bind has such a file beside it.
- **What it prints.** The two files, the `--option` for `model run` and the `--bind` for an
  experiment, and the experiment's `checkpoint` block (`file_name`, `sha256`, `md5`,
  `size_bytes` of the archive) to paste into an evaluation experiment. `experiment fetch`
  then compares the md5 the run recorded with it.
- **Its config can be overridden for an evaluation** like that of any other checkpoint
  ([Config overrides](experiments.md#config-overrides)). The base values are those the
  training ran with, its own overrides included; `coperceive model overrides` prints them
  beside the new ones.
- **No file is written over.** An archive or provenance file of that name is refused; choose
  another `--to`, or move it away. With `--reuse` an archive that is already there is used when
  it holds exactly this checkpoint (every digest is computed again); any other is still refused.
- **Where to run it.** The checkpoint is read and copied on the machine you type this on. For
  one of many gigabytes, run the command in a job instead of on a login node.

The archive holds the run's `config.yaml` as the training wrote it, with the data folders
it read. Keep it on the cluster with your other results rather than sharing it as it is.

## From an experiment

`coperceive experiment train` plans the same job from an experiment file with a `train`
block, as `experiment plan` does for an evaluation
([Run an experiment on a cluster](experiments.md#train)). It prints the `model train`
command line it stands for, then exactly what `model train --slurm` prints, and submits
only with `--submit` after you confirm.

## From the desktop app

**HPC Workspace → Training** builds the `coperceive experiment train` command for your
training and runs it with the server's coperceive, so the job script is the one the command
line writes.

1. Choose the server and **Read the cluster's models**, then the plugin and model, or open an
   experiment file or a capsule, which then says the model, epochs, seed and config changes.
   Give the config and the data folders as absolute paths inside the server's data or code
   folders, and the time limit.
2. **Write job script…** shows the exact command; Cancel has the focus. It writes the script
   on the server and submits nothing. The page shows the script and any `note:` line. A
   training the cluster's coperceive refuses is refused here, with its message.
3. **Submit training…** shows the script again and the same command with `--submit` and the
   sha256 of that script: if the script would now be another one, nothing is submitted. If
   the connection is lost here, note the run id and submit again: a run id is never submitted
   twice, and the app finds the job or says where to look for it.
4. **Refresh** reads the job's state, the checkpoints with their validation values (the best
   one is marked) and the curve. While the job runs and the page is in front, the app reads
   them again every minute; behind another page it reads the job's state alone. When it sees
   that the job has ended it reads all of them once more, whichever page is in front, and then
   nothing until you choose Refresh. `train.log`, `curves.jsonl` and `coperceive-code.json`
   are in the run folder the page names. A job that stopped before the training started has no
   such folder; its messages are in the Slurm log, `~/logs/<job name>-<job id>.err` on the
   server (the script's `#SBATCH --error` line), which the page names.
5. **Resume** beside a checkpoint asks for the epochs in all, the time limit and the plugin
   options, then goes through steps 2 and 3 as a new run. The earlier run's options are filled
   in, except `trust_checkpoint_pickle=true`, which OpenCOOD needs: give it for each resume.
6. **Evaluate…** beside a checkpoint shows the `coperceive model package --reuse` command that
   puts it into an archive in `<results folder>/training-packages`; Cancel has the focus. It
   runs on the login node and takes the checkpoint's size again on disk, so a checkpoint over
   1 GiB is refused with the command to run in a job. Then **New experiment** opens with the
   server, the model, the archive and the training's interpreter (the server's default if the
   training named none). New experiment fills in the model once you have chosen the dataset.
   **Use New evaluation instead** takes the checkpoint to New evaluation: for a model New
   experiment does not list, and for a server with no dataset or no prepared scenes to choose
   in New experiment. The ticked scenes, the config overrides and the
   faults that are already in New experiment stay there, and the page says so: a request from
   the Fault studio leaves one scene ticked, so tick the others for a full evaluation. The
   config that an opened experiment file names is left out. A request from the
   [Fault studio](fault-studio.md) and a checkpoint do not mix: the later one fills the steps
   in. Nothing is planned or submitted by itself, and OpenCOOD's consent to unpickle is yours
   to give there.
   New evaluation holds one plan: the one that was open there is closed, and the page says so.
   If your results folder is itself reached through a link, the archive is refused as a
   checkpoint outside your folders: give the results folder by its real path in the server's
   settings, then choose the archive by its real path in the form.

**The curve.** Two charts over the epochs: the training loss per step, a solid line, and the
validation value per epoch, a dashed line with a square at each epoch and a ring around the
best one. **The numbers of the curve** below them opens the same values as tables. A long
training shows at most 400 steps, thinned as [above](#read-the-curve). Neither line is drawn
over a value that is not a finite number, and a sentence says how many there are. A run that
was resumed starts at the epoch after its checkpoint; the earlier epochs are on the page of the
earlier run. A plugin whose log has no validation value says so. The app does not judge a
training.

**When it ends** you get a notification if **Settings → General → Notify me when a cluster job
finishes** is on and the app is open with the Training page opened once since it started
([Notifications when a job ends](evaluate-on-hpc.md#notifications-when-a-job-ends)).

Runs go to `<results folder>/training/train-<number>/`. The last 20 trainings you submitted
are shown again after a restart. A cluster whose coperceive is older than 0.2.0 has no
`model curve`: the page says to update it, and shows the state all the same.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | The training process ended normally. |
| 1 | The request was refused before anything started; the message says what to change. |
| 3 | The training process ended with an error or was ended by a signal; the last lines of `train.log` are printed. |
| 4 | The command was stopped: Ctrl-C, or the scheduler ended the job ([below](#at-the-time-limit-or-after-a-cancel)). Finished epochs are in the run folder. |

### At the time limit or after a cancel

When a job reaches its `--slurm-time`, or you cancel it, the scheduler asks it to end and
kills it some time later. The job passes the request on to the training and waits for it.

- **What is kept.** Everything in the run folder: the checkpoint of each finished epoch,
  `train.log` and the curve up to the last step in that log. The epoch that was running is
  lost, and a checkpoint that was being written at that moment can be incomplete. The same
  command with `--resume-from` continues from a checkpoint.
- **What you see.** The job's `.out` file ends with `training ended by signal SIGTERM: ...`
  (or `training exit <code>: ...` when the training program ends by itself on the request)
  and `model train exit 4`. Its `.err` file has
  `stop requested: waiting for model train to end` and
  `Training was stopped before it ended. ...`. The scheduler has its own word for such a job,
  for example `TIMEOUT`.
- **How long it takes.** The training gets the request after about a second and is killed if
  it has not ended 10 s later (the line then says `SIGKILL`). Slurm waits 30 s by default
  before it kills a job; your site can set another time (`KillWait`). Where it is too short,
  or the training process cannot be ended, the lines are missing and the job's scratch folder
  is left to the site's clean-up. The finished epochs are kept all the same. With
  `--stage-data`, a large copy is removed after the lines are printed; if that takes longer
  than the site waits, the job is killed while it removes it, and a part of the copy stays.
- **A training that had just finished** when the request came counts as finished: the job
  ends with `model train exit 0`.
- **A job stopped before the training started**, for example while `--stage-data` still
  copies, ends without these lines and with another exit code. Nothing was trained.

## More detail

- [OpenCOOD plugin: train](../models/opencood.md#train)
- [Training curve file](../spec/training-curve.md)
- [Model plugin contract: training](../spec/model-plugin.md#training)
- The design note, `docs/design/v02-a4-training-runs.md` in the repository
