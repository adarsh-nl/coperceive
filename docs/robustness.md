# Robustness sweeps

`coperceive robustness sweep` runs one model over one scene split under a grid of seeded
input perturbations and writes one `sweep.json` with the mAP of every cell, the mean and
standard deviation over seeds, and the degradation data to chart. Every cell is literally a
[`coperceive model run --perturb`](models.md) of the same scenes followed by
[`coperceive eval run`](eval.md) under every eval config, so the run directories stay
ordinary predictions runs and the per-scene cache is reused naturally. Ground truth is never
perturbed; the definitions are [the perturbation spec](spec/perturbations.md).

```bash
coperceive demo create /tmp/demo
coperceive robustness sweep sweep.yaml --manifest tests/fake_model_plugin/sweep-model.yaml \
  --scenes /tmp/demo/scenes --out /tmp/sweep --run-id demo
```

The numbers in this page come from the demo scene and the test fixture plugin
(`tests/fake_model_plugin/sweep-model.yaml`, whose `degrade` model reports the ground truth
in the pose the frame received). They are **demo/fixture numbers, not model results**; a real
detector's numbers come from its own manifest and scenes.

## The sweep definition

The sweep definition is YAML (or JSON) and is passed as the positional argument: a file path
when it names an existing file, otherwise the text itself. Text that starts with `{` (after any
leading white space) is always the text itself, and so is text the system cannot look up as a
file name (for example one longer than 255 bytes). It is a flat mapping of perturbation axes
to value lists plus the seeds:

```yaml
# A small demo grid: 2 axes x 2 values, 2 seeds = 8 cells (under the 64-cell default).
pose_noise_xy: [0.0, 1.0]     # metres, standard deviation on world x and y
latency_frames: [0, 1]        # frames of delay
seeds: [0, 1]                 # one model run per seed
```

Every listed value is checked by `PerturbationSpec` (the [perturbation spec](spec/perturbations.md)),
so an out-of-range value is refused with the axis and value in the message:

| axis | unit | accepted values |
| --- | --- | --- |
| `latency_frames` | frames | integer, `>= 0` |
| `latency_ms` | ms | number, `>= 0` |
| `packet_loss` | fraction | number in `[0, 1]` |
| `pose_noise_xy` | m | number, `>= 0` (standard deviation on world x and y) |
| `pose_noise_yaw` | deg | number, `>= 0` (standard deviation about world z) |
| `max_agents` | agents | integer, `>= 1` (includes the ego) |
| `agent_dropout` | fraction | number in `[0, 1]` |

The definition has these rules:

- The axes are read in the canonical perturbation order, not YAML order; values are sorted
  ascending. A repeated value or a repeated seed is an error.
- `seeds` is optional and defaults to `[0]`. Seeds are integers `>= 0`; a seed that appears
  twice is an error.
- The grid is the cartesian product of the axes, and the sweep's cells are that product
  crossed with the seeds (the demo grid above: 2 axes x 2 values = 4 combinations, x 2
  seeds = 8 cells). The cell order is fixed: combinations in axis order, then seeds
  ascending. The same definition always plans the same cells in the same order.
- At least one axis is required; an empty definition, an empty axis list and an empty seed
  list are errors.
- A grid over `--max-cells` (default **64**, counting combinations x seeds) is refused with
  the count in the message: `the sweep has 108 cells (36 perturbation combinations x 3
  seeds), over the limit of 64; reduce the grid or raise it with --max-cells`.

Inline definitions work too:

```bash
coperceive robustness sweep 'pose_noise_xy: [0.2, 0.5, 1.0]
seeds: [0, 1, 2]' --manifest det.yaml --scenes /data/scenes --out /data/sweeps --run-id noise
```

### Axes over one agent's faults

An `agents` block sweeps the per-agent faults of
[version 2 of the perturbation spec](spec/perturbations.md#per-agent-faults-version-2): each
value list is one axis, a field of one named agent. The block has the shape of the spec's
own `agents` block, with a list of values where the spec has one value:

```yaml
# 2 x 2 x 2 = 8 cells: noise on every agent, and car-2's pose offset and LiDAR dropout.
pose_noise_xy: [0.0, 0.2]
agents:
  car-2:
    pose_offset_x: [0.0, 0.5]          # metres along world x
    sensor_dropout: {lidar: [0.0, 0.5]}
seeds: [0]
```

| field | unit | accepted values |
| --- | --- | --- |
| `pose_offset_x`, `pose_offset_y`, `pose_offset_z` | m | any finite number (world axes) |
| `pose_offset_yaw` | deg | any finite number (about world z) |
| `time_offset_ms` | ms | number, `>= 0` |
| `sensor_dropout: {<sensor id>: [...]}` | fraction | number in `[0, 1]` |
| `lidar_calibration: {<sensor id>: {offset: {<axis>: [...]}, drift_per_s: {<axis>: [...]}}}` | m or deg; m/s or deg/s for the drift | any finite number; `<axis>` is `x`, `y`, `z`, `roll`, `pitch` or `yaw` |

- The ids are the scene's, as text. YAML reads an unquoted `641:` as a number (and `0641:` as
  the octal number 417, `on:` as true), so such an id is written in quotes (`'641':`); a key
  that YAML does not read as text is refused with that advice.
- The per-agent axes come after the seven axes above, ordered by agent id, then by field in
  the order of the table, then by sensor id, then `offset` before `drift_per_s` and the axes
  in the order `x, y, z, roll, pitch, yaw`. The order in the file does not change the cells.
- A value of 0 is no fault, as in the spec. A cell whose per-agent values are all 0 is a
  version 1 spec with its version 1 text and run id, so it is the same run as the matching
  cell of the same sweep without the `agents` block, and is not run twice in one `--out`.
- `drop` is not a sweep axis, because an axis is a list of numbers; vary `agent_dropout` or
  `max_agents`, or run the spec with `drop` once with `model run --perturb`.
- Every value is checked by the fault spec on its own, and the message names the axis as the
  quoted agent id and its path, for example `"car-2".time_offset_ms`.
- Before the first cell runs, and before the first script is written with `--slurm`, every
  selected scene is checked against every per-agent axis, whatever its values: an axis of the
  ego, of an agent a scene does not have, or of a sensor that agent does not have is refused,
  also when its only value is 0, and nothing is run or written. The message names the scene
  and says what to change: for a missing agent or sensor it lists the scene's ids, and
  `--scene-ids` selects the scenes that have them.
- The per-agent faults are applied to model inputs only, as every perturbation; the progress
  line names each per-agent axis the same way (`"car-2".pose_offset_x=0.5`).

## Results

Each cell gets a deterministic run id: `<run-id prefix>-<digest>` (the digest is opaque;
the examples below print it as `<digest>`), where the digest covers the resolved `--scenes`
root, the manifest's SHA-256, the model key, the canonical spec and every option that
changes the predictions (agents, source, scene ids, raw root, media roots, `--option`). The
id is therefore per scene split: the same `--out` and `--run-id` over a different split
plans different cells, so it never reuses another split's run directories. Re-running the
same sweep therefore reuses each cell's run directory:

- a plain re-run finds every scene already written and skips it (`skipped` in the per-cell
  progress line; no model work and no evaluation rewrite of the boxes);
- `--force` writes every cell again and answers each scene from the per-scene cache when it
  can: the progress line then shows `1 cached` and `run.json` shows `cache_hits: 1,
  frames_run: 0`. The model runs for every scene the cache cannot answer. That is every scene
  of a run that a Slurm job made with a checkpoint file, because the job read a copy in its
  scratch folder, and that path is part of what the cache entry was made with.
  Scenes cached by a version that did not record the agents of a run, or the scene they were
  computed from, are computed again once.
- A sweep with a finished cell whose scene was prepared again since, or whose boxes do not record
  the scene they were computed from (an earlier version wrote them), is refused without `--force`
  before any cell runs, and with `--slurm` before a script is written, because each job goes on
  with the run folder of its cell ([the same run id again](models.md#commands)). With
  `--score-only` boxes that do not record it are scored, as `coperceive eval run` scores them.
- A cell whose `run.json` records other agents, another source, other options or another fault
  spec (`model run` wrote it again under the cell's run id) is refused without `--force`, also
  when the cell belongs to a finished job array.

Changing an option, the scene split or a cell's spec changes its run id, so two different
predictions never share a run directory. Because the cells are plain runs, `coperceive eval report`,
`coperceive eval compare`, the viewer and `coperceive repro export` keep working on them.

The console prints one line per cell and a summary. This is the demo/fixture output of a
small two-cell sweep:

```text
cell 1/2: run sweep-<digest> (pose_noise_xy=0, seed=0) default mAP@0.5 all 1.000 [1 run, 0 skipped, 0 cached]
cell 2/2: run sweep-<digest> (pose_noise_xy=1, seed=0) default mAP@0.5 all 0.536 [1 run, 0 skipped, 0 cached]
wrote /tmp/sweep/sweep.json
cells 2 (2 perturbation combinations x 1 seed), eval 1
```

`mAP@<t> all` is the pooled AP that [`eval report`](eval.md) prints as its headline: one
precision/recall walk per class over every scene of the cell, with the ground-truth count
summed over scenes, then the mean over the classes that have a value — the `mAP@<t> all`
column of `metrics.json`. A cell's headline for the charts is its `display_threshold`
(`0.5` in the default config).

## Eval configs

Without `--config` the sweep evaluates every cell with the eval spec's default config,
recorded as `default`. `--config [NAME=]FILE` is repeatable: each file is recorded under
`NAME` (the file stem when no name is given) with its full config in `sweep.json`:

```bash
coperceive robustness sweep sweep.yaml --manifest det.yaml --scenes /data/scenes \
  --out /data/sweeps --run-id strict \
  --config strict=eval-strict.yaml --config eval.yaml
```

A cell's `eval` object then has one entry per config name, each with `criterion`, the
`thresholds`, the `mAP` values keyed by their `metrics.json` field name, and the headline
`mAP_display`. The evaluation files are written into the cell's run directory; because
`metrics.json` is one file per scene, the **last** config's evaluation is the one left on
disk in the run directory — `sweep.json` keeps every config's numbers.

### Evaluation preset

`--preset ID` scores every cell under a built-in
[evaluation preset](eval.md#evaluation-presets), as `coperceive eval run --preset ID`
scores one run:

```bash
coperceive robustness sweep sweep.yaml --manifest det.yaml --scenes /data/scenes \
  --out /data/sweeps --run-id locked --preset coperceive-default-v1
```

- `sweep.json` records the preset once, as `"preset": {"id": ..., "sha256": ...}` after
  `eval`. The one `eval` entry carries the preset's id as its name and the preset's config.
- Each cell's run directory records it as `eval run --preset` does: `preset` in every
  `metrics.json`, and an `evaluation.json` with the preset and one result per requirement
  the preset declares (`matches`, `contradicts` or `not reported`).
- The command prints `evaluation preset: <id> (sha256 <hash>)` at the end. When cells
  contradict what the preset declares it also prints one `warning:` line with their number
  and the requirements. A perturbed cell contradicts a preset that declares `noise: none`
  by design: quote such a cell as a robustness result, not under the preset's name.
- `--preset` and `--config` cannot be used together, because a preset locks every key of
  the config; an unknown id is refused before any cell runs. Both messages say what to do.
- With `--slurm` the id is checked and the emitted jobs are unchanged: scoring happens when
  the same command, `--preset` included, is run again without `--slurm`.

Without `--preset`, `sweep.json` and the cells' files are what they were before the flag
existed. Such a sweep writes no `evaluation.json`. Cell run ids do not depend on how the
cells are scored, so a sweep run again in the same `--out` scores the same run directories
again: without `--preset` it removes an `evaluation.json` that an earlier scoring left in
a cell (a sweep with `--preset`, or `coperceive eval run` on the cell), because that record
would name a preset and a config the new `metrics.json` files were not scored under. When
the cell cannot be scored again, the record and the earlier files stay as they were.

## `sweep.json`

The file is written to `<out>/sweep.json` and its contract is
[`docs/spec/robustness-sweep.schema.json`](spec/robustness-sweep.schema.json): format
`coperceive-robustness-sweep`, version `1`, or version `2` for a grid with an
[axis over one agent's faults](#axes-over-one-agents-faults). It has no wall-clock timestamp,
so the same command on the same inputs writes the same bytes. A sweep for whose cells a
[job array](#one-job-array) was emitted under the same `--out` and run id has one more key,
`slurm_array`; every other document is as before.

Version 2 differs from version 1 only where a per-agent axis appears, and a sweep without an
`agents` block writes version 1, byte for byte as before:

- an axis of `grid.axes` and an entry of `charts` for a per-agent field carry `agent` (the
  id) and `path`, the place of the value in that agent's block of the fault spec:
  `["pose_offset_x"]`, `["sensor_dropout", "<sensor>"]` or
  `["lidar_calibration", "<sensor>", "offset", "yaw"]`. Its `name` (`axis` in a chart) is the
  field, the first item of `path`;
- a cell's `spec` is the recorded version 2 spec when one of its per-agent values is not 0
  (with `format`, `format_version` and `agents`), and `canonical` is then its one-line JSON
  text, the text `--perturb` takes;
- the `unit` of a per-agent axis or chart can also be `m/s` or `deg/s` (the drift of a
  LiDAR calibration); a version 1 axis or chart keeps the units of version 1.

```json
"axes": [
  {"name": "pose_noise_xy", "unit": "m", "values": [0.0, 0.2]},
  {"name": "pose_offset_x", "unit": "m", "values": [0.0, 0.5],
   "agent": "car-2", "path": ["pose_offset_x"]}
]
```

A reader that knows only version 1 should refuse version 2 rather than read
`cells[].spec[axis.name]`, which a per-agent axis does not have.

```json
{
  "format": "coperceive-robustness-sweep",
  "format_version": 1,
  "model": {"plugin": "fake", "model": "degrade", "manifest": ".../sweep-model.yaml",
            "manifest_sha256": "<sha256 of the manifest file>"},
  "dataset": {"scenes_root": "/tmp/demo/scenes", "scene_ids": null},
  "eval": [{"name": "default", "path": null, "config": {"criterion": "iou_bev", "...": "..."}}],
  "grid": {
    "axes": [{"name": "pose_noise_xy", "unit": "m", "values": [0.0, 1.0]}],
    "seeds": [0],
    "combinations": 2,
    "cells": 2
  },
  "cells": [
    {"index": 0, "run_id": "sweep-<digest>", "canonical": "pose_noise_xy=0,seed=0",
     "spec": {"seed": 0, "latency_frames": null, "latency_ms": null, "packet_loss": null,
              "pose_noise_xy": 0.0, "pose_noise_yaw": null, "max_agents": null,
              "agent_dropout": null},
     "eval": {"default": {"criterion": "iou_bev", "thresholds": [0.5, 0.7],
               "mAP": {"mAP@0.5 all": 1.0, "mAP@0.7 all": 1.0},
               "mAP_display": {"threshold": 0.5, "field": "mAP@0.5 all", "value": 1.0}}}},
    {"index": 1, "run_id": "sweep-<digest>", "canonical": "pose_noise_xy=1,seed=0",
     "spec": {"seed": 0, "...": "..."},
     "eval": {"default": {"...": "...", "mAP_display": {"value": 0.536, "...": "..."}}}}
  ],
  "aggregates": [{"index": 0, "spec": {"seed": null, "...": "..."},
                  "eval": {"default": {"mAP_display": {"threshold": 0.5,
                            "field": "mAP@0.5 all", "mean": 0.768, "std": 0.0, "n": 1}}}}],
  "charts": [{"axis": "pose_noise_xy", "unit": "m", "eval": "default",
              "metric": "mAP@0.5 all", "values": [0.0, 1.0],
              "baseline": {"threshold": 0.5, "field": "mAP@0.5 all", "mean": 1.0,
                           "std": 0.0, "n": 1},
              "points": [{"value": 0.0, "mean": 1.0, "std": 0.0, "n": 1},
                         {"value": 1.0, "mean": 0.536, "std": 0.0, "n": 1}]}]
}
```

The fields a reader or the chart UI needs:

- **`cells`** — one per cell, sorted: `index`, `run_id`, `canonical` (the `key=value` spec of
  the perturbation), the full `spec` (including `seed`), and `eval` per config name.
- **`aggregates`** — one per perturbation combination: the same `spec` shape with
  `seed: null`, and per eval config `mAP` per threshold plus `mAP_display` as
  `{mean, std, n}`. `std` is the sample standard deviation over the seeds (`n - 1`, `0.0`
  when a combination has one seed); `n` counts the cells with a value, `0` with `null` mean
  when a metric is unavailable.
- **`charts`** — the degradation data for the v0.1.2 chart. One entry per eval config and
  per swept axis: `values` is the full axis domain, `points` one `{value, mean, std, n}` per
  axis value, `baseline` the all-neutral point (`mean`/`std`/`n` for the combination where
  every swept axis is 0) and `metric` the `metrics.json` field the means come from. The
  points are the slice where **every other swept axis is at its neutral value 0**, so a
  grid that does not contain 0 for the other axes has fewer (or no) points for that axis.
  Axes whose value cannot be 0 are not chart axes: `max_agents` is excluded because its
  valid range starts at 1, so a grid that sweeps it has no neutral 0 slice for the others
  and no chart entries from that grid. The complete grid is always in `aggregates`.

## Repair methods

`--repair NAME`, with `--repair-option K=V` for its options, sends the faulted poses of every
cell through a [repair method](spec/repair-plugin.md) before the model sees them. The built-in
one is `bev-grid-search`, Coperceive's own LiDAR grid search; it is not an implementation of
any published method. `sweep.json` then has a `repair` object (name, version, options with
defaults), each cell's `run.json` has the same object under `provenance.repair`, and each
scene the model ran has a `perturbed/<scene>/repair.json` with the pose error before and
after the repair. A scene answered from the cache keeps that file only when it records the
same repair; otherwise it has none, and the cell's progress line counts it (`without
repair.json`). A cell's run id includes the repair, so a repaired sweep never shares run
folders or cached scenes with one without it; the run ids of sweeps without `--repair` are
unchanged.

```bash
coperceive robustness sweep sweep.yaml --manifest MANIFEST --model MODEL --scenes DIR \
  --out DIR --run-id repaired --repair bev-grid-search
```

To see what the repair changed, run the same sweep without `--repair` under another run id
and compare the two `sweep.json` files cell by cell. In a cell whose values are all 0 the
poses are already right, so a repair can only leave them or make them worse; its
`repair.json` says whether it changed any. A model whose frames carry no LiDAR is refused
with `bev-grid-search` before the first cell.

## Slurm

`--slurm` writes job scripts under `<out>/.slurm/` instead of running the cells. There are
two forms. Both stage, run and copy home in the same way, and both take the same site
values as [`model run --slurm`](models.md): `--slurm-python`, `--slurm-partition` (or
`COPERCEIVE_SLURM_PARTITION`), `--slurm-scratch-template` (or
`COPERCEIVE_SLURM_SCRATCH_TEMPLATE`, normally `/scratch/$USER/$SLURM_JOB_ID`),
`--slurm-logs` and `--slurm-results`. `--slurm-gres` (for example `gpu:typea:1`) and
`--slurm-constraint` (for example `feata|featb`) set the sweep's own GPU request and node
features with the grammar of `model run`; the sweep reads them from the flags only, and
without them the manifest's values are written. `--plugin-python` names the plugin's
interpreter for every cell, as it does for `model run`.

With `--repair`, the `model run` line of every script, and of every task of a job array,
carries the repair words exactly as [`model run --slurm`](models.md) writes them, and the
job spec of every cell names the repair, so a cell's capsule can be exported and run again
([repair methods](spec/repair-plugin.md)). A script's time limit is estimated from the
model's time per sample and does not include the repair, which runs on the CPU while each
frame is built; to give a cell more time, use the per-cell form and submit its script
yourself with a longer limit, for example `sbatch --time=02:00:00 <script>`.

After the jobs copy their runs home, run the same command **without** the Slurm flags, and
without `--force` if the jobs had it: every cell is already complete, so the sweep only
evaluates and writes `sweep.json`. Use the same coperceive and plugin as for the jobs. A
cell's run id includes the SHA-256 of the plugin's manifest file, so after an update that
changed that file the same command names other cells. For a job array the command then
refuses ([Scoring](#scoring-a-job-array)); for the per-cell form there is no record to hold it
to, and the sweep runs the model again for every cell. An update that leaves the manifest file
as it was is not noticed in either form: the cells are scored with the coperceive that is
installed now.

A cell with a per-agent fault passes its version 2 text, one line of JSON, to `model run`
unchanged in both forms: as one single-quoted word after `--perturb` in a cell's own script,
and as one line of the task map in a job array. An agent or sensor id with spaces, quotes,
`$`, backticks or letters outside ASCII reaches the run as it is written in the scene: the
text escapes quotes, backslashes and characters outside ASCII the way JSON does, and nothing
in it is expanded by the job's shell.

### One script per cell

`--slurm` alone emits **one sbatch per cell** and prints each script's path; nothing is
submitted, and `--submit` is refused in this form. Each script is the ordinary
`model run --slurm` plan for the cell's spec: it `rsync -a --files-from` stages exactly the
scene files (and raw/checkpoint files when the model needs them) into the cluster profile's
scratch template, runs the same `coperceive model run --perturb ...` on the node, and
copies the run home before the trap wipes the scratch — results never live in the scratch.
Submit the scripts yourself, under your site's policy.

As for any `model run --slurm` plan, each cell also gets a job spec (`<run_id>.job.json`)
beside its script when its values fit the
[capsule format](spec/repro-card.md#the-job-spec-file). The command prints one `wrote` line
for each script, as before, and then one line that counts the job specs
(`job specs beside the scripts: 4 of 4`). A cell without one gets a line straight after its
`wrote` line that starts with `no <run_id>.job.json written:` and says which value does not
fit and what to change; its script is written all the same.

### One job array

`--slurm --slurm-array` emits **one script for all cells**, a Slurm job array with one task
per cell:

```bash
coperceive robustness sweep sweep.yaml --manifest det.yaml --scenes /data/scenes \
  --out /data/sweeps --run-id noise \
  --slurm --slurm-array --slurm-array-limit 2 \
  --slurm-partition <partition> --slurm-scratch-template '/scratch/$USER/$SLURM_JOB_ID'
```

The command first prints the array's limits, then writes the files, then prints the script
(the sizes here are an example):

```text
array job model-<plugin>-noise: 9 cells, at most 2 running at once
time limit per task: 00:40:00
upper bound: 6.00 GPU hours (9 tasks x 00:40:00 x 1 GPU); a task that ends earlier uses less
wrote /data/sweeps/.slurm/noise.array.sbatch
wrote /data/sweeps/.slurm/noise.array.tasks.txt
wrote /data/sweeps/.slurm/noise.array.json
```

- **Cells** are capped by `--max-cells`, as for every sweep.
- **Running at once** is `--slurm-array-limit`: default 1, at most 8. A number above the
  cell count is written as the cell count. A wider run is the per-cell form.
- **Time limit per task** is the longest of the cells' own estimates (the estimate of
  `model run --slurm`); every task gets it.
- **At the time limit** a task brings its finished scenes home, as a `model run --slurm` job
  does ([Models](models.md#slurm-mode-and-provenance-timings)). Its cell counts as `failed`.
  A task that runs the same cell again runs only the scenes that are missing; when none is,
  it ends with exit code 1 and changes no boxes.
- **Upper bound** = cells x time limit per task x what one task holds: the GPUs of its
  request when it asks for one (GPU hours), otherwise its CPUs (CPU hours), rounded up to
  the next hundredth of an hour. It is the most the array can be charged, not a forecast:
  `9 x 40 min x 1 GPU = 6.00 GPU hours`; `4 x 20 min x 1 CPU` is 1.333 hours and is
  printed as `1.34`.

A grid over the cap or a limit outside 1 to 8 is refused with what to change, before the
limits are printed and before anything is written.

The script is a cell's script with an `#SBATCH --array=0-<cells-1>%<limit>` line and logs
named `%x-%A_%a` (array job id and task index). Each task finds its cell in the **task map**
beside the script, `<run-id>.array.tasks.txt`:

```text
coperceive-array-tasks 1
task	0	noise-<digest>	1
--perturb=pose_noise_xy=0.2,seed=0
task	1	noise-<digest>	1
--perturb=pose_noise_xy=0.2,seed=1
```

The first line names the format and its version. Each task then has one tab-separated line
(`task`, the task index, the cell's run id, the number of arguments) followed by that many
lines, one argument per line, exactly as the cell's `model run` receives it. Task `i` is
cell `i`. A sweep's map is always version 1; version 2, for a grid of experiments over
models that take a checkpoint file, adds each task's checkpoint file ([Experiment grid](spec/experiment-grid.md#one-job-array)). The job reads the lines as text: nothing in the file is run or expanded. A task
whose index is not in the map, or whose map is missing or damaged, stops with a message in
its log before it runs anything. The message says to delete the record
`<run-id>.array.json` once no task of the array is waiting or running, and then to emit the
job again: while the record holds a job id, the array's files are not written again.

A job array keeps the job specs of all its cells in one more file,
`<run-id>.array.jobs.jsonl`, and says so after the script's path. It is what a capsule of a
cell's run needs: `coperceive repro export <cell run id> --capsule` finds the cell's line, and
`coperceive repro rerun` of that capsule gives a single job that runs that one cell with the
same model command. The capsule says which task of which array the run was
([Repro card](spec/repro-card.md#the-job-spec-file)). The job itself never reads this file.
Copy the whole `.slurm` folder along with the runs. The array's record must hold the job number
of the array that made the run, because planning the array again replaces its files. Without the
record, or with a record that holds `null` or another number, the export is refused. An array
written by an earlier version of coperceive has no job specs. In these cases run a cell again,
or export its capsule with `--allow-no-job-spec`, which describes the run and cannot run it
again. A run made with `--repair` gets no capsule without its job spec, so run that cell again.

The array's files are `<run-id>.array.*`, so a single `model run --slurm` refuses a run id
that ends in `.array`: its script would take an array's file names.

**Submitting.** Nothing is submitted unless you add `--submit`, which runs `sbatch` on the
written script once and records the job id. Run the command without `--submit` first to
read the limits and the script. The record is `<run-id>.array.json` (format
`coperceive-sweep-array`, version 1): `script` and `task_map` (relative to `--out`),
`tasks`, `limit`, `time_limit` and `job_id` (`null` until `--submit` has submitted it), and
`made_from`: the version of coperceive that wrote the array, the manifest's SHA-256 and a
digest of each other thing a cell's run id is made from (the model, the scenes, each
`--option`, ...), so that the scoring run can say what changed. It names no folder.

After a submission the files are not replaced, because a waiting task reads the task map
when it starts:

- The same sweep (the same cells in the same order) leaves the files as they are, prints
  `kept` for each, the submitted array's own limits and script, and
  `already submitted as job array <id>`. This holds after cells have come home too: the
  time estimate then follows their timings, but a submitted array keeps its own time limit.
- A second `--submit` is refused.
- Another sweep under the same `--run-id` is refused. Use another `--run-id`, or delete the
  record once the job has ended. Export the capsules of its runs first: they need that record.

An array you submit yourself with `sbatch` has no job id in the record: `status` does not
report it and its files are not protected from a later emission. Put the number `sbatch`
printed into `<run-id>.array.json` right away, in place of `null` (`"job_id": "<digits>"`):
`status`, the protection of the files and the capsules of the runs then work as after
`--submit`. Do not do it once the array was planned again: the files are then another plan's.

`--submit` leaves the file `<run-id>.array.submitting` beside the record from just before
`sbatch` until the job id is in the record. If the record cannot be written after `sbatch`
has answered (a full disk, for example), the command prints the job id, says what to do, and
that file stays: until you have put the id into the record or cancelled the job, and deleted
the file, the array is not written, submitted or reported again, and the scoring run (the
sweep command without the Slurm flags) refuses to start.

When the sweep is evaluated, `sweep.json` repeats the record (without `made_from`) as
`slurm_array`, provided the task map names exactly the sweep's cells. The block says that this
array was emitted for these cells, and its `job_id` that `--submit` submitted it; it does not
prove that a cell's run came from the array:

```json
"slurm_array": {"script": ".slurm/noise.array.sbatch", "task_map": ".slurm/noise.array.tasks.txt",
                "tasks": 9, "limit": 2, "time_limit": "00:40:00", "job_id": "<job id>"}
```

**Status.** `coperceive robustness status --out /data/sweeps --run-id noise` asks the
scheduler (`sacct` and `squeue`, read only) and prints one line per cell, such as
`cell 1: failed noise-<digest> (the scheduler says TIMEOUT)`, then the count per state.
Slurm's word for each task maps to `pending`, `running`, `completed`, `failed` or
`cancelled` exactly as `coperceive experiment status` maps a whole job's: for example
`COMPLETING` is `running` (the task has not ended), `TIMEOUT` and `OUT_OF_MEMORY` are
`failed`, and Slurm's word is shown beside the state when it differs. A word outside that
mapping is `unknown` with the scheduler's own word, and a task the scheduler does not list
is `unknown` too; nothing is inferred from files. Run it on the machine the array was
submitted from. If the site keeps no accounting, a task that has left the queue shows as
`unknown`, and the output says so.

The desktop app writes and submits the same job array from **HPC Workspace → Sweeps**, with an
`agents` block and `--repair` when the viewer's fault studio handed them over, and
reads each task's state with the questions `status` asks (plus the job name and user, to
check the array is yours) and the same mapping: see
[the guide](guides/robustness.md#from-the-desktop-app).

#### Scoring a job array

Start the scoring run (the sweep command without the Slurm flags) only when `status` shows
every cell `completed`. Like any sweep without `--slurm`, it runs the model itself, on the
machine you start it on, for every scene of a cell whose predictions have not come home. When
an array is recorded for the run id it first prints one `warning:` line with the number of
such cells, so that you can stop it.

Leave out `--force` when you score, also when the array was written with it. With `--force`
every cell counts as one that would run here, complete or not, because the cache usually has
no answer for a run that a job brought home ([Results](#results)). For the array's own cells
the command prints the `warning:` line and goes on.

The model runs only for the array's own cells. When a cell that would run here is not a task
of the recorded array, the command stops with exit code 1 before it reads a scene or starts a
model. The usual cause is an update of coperceive or of the plugin, between the array and the
scoring, that changed the plugin's manifest file: its SHA-256 is part of every cell's run id,
so no finished cell would be recognised and all of them would run again. The message says how
many cells are not the array's and what the record shows to be different, for example:

```text
What differs from the array: the plugin's manifest file (sha256 <first 12 digits> for the array, <first 12 digits> now).
```

It names the version of coperceive, the manifest, the model, the scenes and each `--option`
from the record, and the fault values no task of the array has from the task map. A record
written before `made_from` existed holds only the fault values, and the message then says
that the rest is not recorded.

An update that leaves the manifest file as it was changes no run id, so the command does not
notice it: the finished cells are scored with the coperceive that is installed now, and
nothing says that the array was made with another version. A scoring that succeeds is
therefore no proof that nothing changed; `made_from` in the record has the version that wrote
the array.

When the command refuses, you can:

- score with what the array was made with: the same coperceive, plugin manifest, definition
  and options;
- start a new sweep under another `--run-id`;
- run the cells here after all: delete `<run-id>.array.json` once no task of the array is
  waiting or running, and run the command again. There is no flag for it.

Without `--force`, a cell whose run is complete is scored whatever the record names, because
no model runs for it. A grid submitted row by row under one `--out` and run id can therefore
be scored as one sweep.

Do not update coperceive while tasks are waiting either: a task runs the coperceive folder
that wrote the job, as that folder is when the task starts. Nothing checks this.

#### Scoring as a job

`--score-only` makes the scoring run refuse to start the model: when a cell has no complete run
under `--out`, the command names the first one and scores nothing. It also scores nothing when a
scene was prepared again after a cell's boxes were computed: leave out `--score-only` and `--slurm`
and add `--force` to run the model again. `--score-only` cannot be combined with `--force`. With
`--slurm` it does not score here but writes one job that does:

```bash
coperceive robustness sweep sweep.yaml --manifest det.yaml --scenes /data/scenes \
  --out /data/sweeps --run-id noise --score-only --slurm --slurm-partition <partition> --submit
```

The job asks for 1 CPU, no GPU and the memory the model's manifest gives for a cell. Its time
limit is 4 hours unless you give `--slurm-time`; this is a limit, not an estimate. It runs the
same command without the Slurm flags, so `sweep.json` is the same file as when you score by
hand, and each cell's `run.json` keeps the job that made its boxes. The script is
`<out>/.slurm/<run-id>.score.sbatch`. Without `--submit` it is only written and printed. With
it, `<run-id>.score.json` beside the script records the job id, and another `--submit` is
refused while that job is waiting or running, or while the scheduler does not say. When a
submission was cut off before its job id was recorded, `<run-id>.score.submitting` stays there
and the next `--submit` says what to look for before you delete it. The flags of the cells' own jobs
(`--slurm-array`, `--slurm-gres` and so on) are refused with `--score-only`.

## Limitations

- The sweep evaluates one scene split with one eval config set; it does not compare models.
  For a two-run delta use `coperceive eval compare` on the cell run directories.
- `sweep.json` has the pooled mAP only. Distance, occlusion, class and per-scene breakdowns
  are in the cell runs' `metrics.json` and `coperceive eval compare --by`.
- The per-cell Slurm form leaves submission to you, and coperceive does not track those
  jobs. The job array form submits and reports status, for at most 8 cells at once.
- All tasks of a job array share one header: one partition, one resource request and the
  time limit of the slowest cell.
- A chart slice needs the neutral value 0 in every other swept axis; the full grid is always
  available in `aggregates`.
- A sweep varies the seven axes above and, in an `agents` block, the number fields of the
  per-agent faults of version 2 of the
  [perturbation spec](spec/perturbations.md#per-agent-faults-version-2); `drop` is not an
  axis. A per-agent axis is for the scenes that have that agent.
- A sweep of a model that reads raw files itself (the Griffin models) is refused before the
  first cell, because a perturbation of the frames cannot reach it. A plugin whose manifest
  does not say what it reads gets one `warning:` line
  ([Models and faults](spec/perturbations.md#models-and-faults)).
- The per-cell run id is stable but opaque; the mapping from a cell to its run is in
  `sweep.json` (`cells[].run_id`), not the other way round.
