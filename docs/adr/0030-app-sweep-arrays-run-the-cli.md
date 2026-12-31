# ADR 0030 — The app's sweep job array is written by the cluster's coperceive

Status: proposed

## Context

[ADR 0021](0021-app-model-runs-follow-the-cli-slurm-job.md) makes `coperceive model run --slurm` the reference for a model run's job script; the desktop app renders its own script and a listed set of lines may differ. A robustness sweep can now be one Slurm job array (`coperceive robustness sweep --slurm --slurm-array`): one script for every cell and a task map that gives each task its cell's run id and fault spec. The app needs the same array.

What the array holds comes from coperceive and from the cluster:

- each cell's run id is a digest coperceive computes from the manifest file and the cluster's own paths;
- each cell's fault spec text has one producer, coperceive's fault spec, which the app never writes;
- the time limit per task follows the newest timed run under the sweep's output folder, and the staging list comes from the scenes on the cluster.

A second renderer in the app would have to copy each of these, and every copy is one more way for the app's array to differ from the command line's.

## Decision

- **The app renders the command, not the job.** For a sweep the app builds the argv of `coperceive robustness sweep <definition> --manifest ... --slurm --slurm-array ...` (`src-tauri/src/sweep_array.rs`) and runs it with the server profile's coperceive command over SSH. The definition is a JSON text of the varied fields and their numbers as typed; coperceive parses it like a sweep file, and reads text that starts with `{` (after any leading white space) as the definition itself, never as a file name, however long it is. The cluster's coperceive writes the script, the task map and the record; the app reads the script and the task map back, unchanged, to show them.
- **Two steps, each confirmed.** The command without `--submit` writes the files and submits nothing; the same command with `--submit` submits the array once and records its job id. Each runs only after the shared confirmation dialog showed that exact command, and only if the command built again from the request is the confirmed text.
- **No listed differences.** The app's job array is the command line's job array byte for byte. `tests/fixtures/plan_parity/sweep_array_cases.json` holds the app's command for each case; the Rust test holds the renderer to it word for word, and `tests/test_sweep_array_app_parity.py` runs it and the same sweep as a user types it, and requires the same files and the same printed lines.

- **Scoring is the same kind of step.** The app renders `coperceive robustness sweep ... --slurm --score-only --submit` from the same request, and the cluster's coperceive writes that job too. The app reads the scores back from `sweep.json` and trusts nothing in it: scores of other cells than the array's are refused as a whole.
- **A sweep over several models is a grid of experiments, by the same rule.** The app renders `coperceive experiment grid <grid as JSON text> ...` (`src-tauri/src/sweep_grid.rs`), again one word of the command and no file. Each model's checkpoint is a `--checkpoint MODEL=PATH` of its own. The submission adds `--yes`, because the user has confirmed that command in the app, and `--files-sha256` of the script and the task map that were shown: coperceive submits nothing when it would now write others. `tests/fixtures/plan_parity/grid_array_cases.json` and `tests/test_grid_array_app_parity.py` hold it to the command line byte for byte. The tasks of a grid score their own runs, so their scores are collected by `coperceive experiment grid-scores`, which submits no job.

## Consequences

- The app needs coperceive 0.2.0 or later on the cluster to write a sweep's array; with an older one it says so and runs nothing more.
- Writing the files runs coperceive on the login node for as long as planning takes (it reads the selected scenes), as the command line does.
- The cluster's coperceive keeps a job spec for each task of the array, in one file beside the script (`<run id>.array.jobs.jsonl`), so the app writes none for an array. An array case has no rerun entry in `rerun_cases.json`, because a capsule describes one run; the note there says so.
- The app reads each task's state itself, read only, with the questions `coperceive robustness status` asks (plus the job name and user, to check the array is the user's own); its reader and the command line's are held to one vector file (`tests/fixtures/slurm_array_task_states.json`), and a test holds its two commands to the command line's.
- Model runs are unchanged: ADR 0021 still holds for them.
