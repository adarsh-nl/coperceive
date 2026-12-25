# Train a model

`coperceive model train` starts a training through a model plugin that declares one and
keeps its log and checkpoints in a run folder. With `--slurm` it writes the job script
instead of training here. The OpenCOOD plugin trains with your own OpenCOOD installation
([OpenCOOD plugin](../models/opencood.md#train)). The desktop app has no training screen
yet; this page is about the command line.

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
3. Watch it: `<out>/<run-id>/train.log` is the training's own output and grows while it
   runs (`tail -f`). The checkpoint files appear beside it.
4. Resume, if you want more epochs: the same command with `--resume-from CHECKPOINT` and a
   larger `--epochs`. The OpenCOOD plugin also needs `--option trust_checkpoint_pickle=true`
   for a resume, because OpenCOOD unpickles the checkpoint; without it the resume stops with
   exit code 3 and says so.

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
  other place keeps the file's value. Edit the file for anything else.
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
- Without `--slurm`, the command trains here. `--submit`, `--stage-data` and `--slurm-time`
  are then refused, because each would change what a job does; add `--slurm`, or leave them
  out. The options that only describe a job (`--slurm-partition`, `--slurm-gres`,
  `--slurm-constraint`, `--slurm-logs`, `--slurm-python`, `--slurm-scratch-template`) are
  ignored, as `model run` ignores them without `--slurm`.

## Resume

- **Resume is the same command plus `--resume-from CHECKPOINT`.** Nothing else in the
  training's arguments or in the job script changes, and the log is appended to.
- **The OpenCOOD plugin needs `--option trust_checkpoint_pickle=true` to resume**, and
  resumes only from the newest checkpoint of a run folder
  ([details](../models/opencood.md#train)).
- **Starting again in a folder that holds checkpoints is refused**, also when a job is
  planned: no script is written. Pass `--resume-from`, or choose another run id.
- **A start that wrote no checkpoint does not use up its run id.** If the training was
  refused or failed before its first checkpoint, correct the command and run it again: the
  run folder is used again and `train.log` keeps both attempts. Do not start a second
  training in a folder where one is still in its first epoch; nothing checks for that.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | The training process ended normally. |
| 1 | The request was refused before anything started; the message says what to change. |
| 3 | The training process ended with an error or was ended by a signal; the last lines of `train.log` are printed. |
| 4 | The command was stopped (Ctrl-C, or the scheduler ended the job). Finished epochs are in the run folder. A job stopped at its time limit ends with 4 too, and its log ends with `model train exit 4`, when the scheduler waits about 10 s or more between its stop and kill signals (a site setting); otherwise the job ends without that line, with its finished epochs kept. |

## More detail

- [OpenCOOD plugin: train](../models/opencood.md#train)
- [Model plugin contract: training](../spec/model-plugin.md#training)
- The design note, `docs/design/v02-a4-training-runs.md` in the repository
