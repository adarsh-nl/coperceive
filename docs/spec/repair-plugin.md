# Repair methods

A repair method corrects the poses of a faulted frame before the model receives it. It runs inside coperceive, after the [fault spec](perturbations.md) has been applied to the frame and after the frame's LiDAR sweeps are written. It is given what a real system would have, and never ground truth or a true pose. The decision record is [ADR 0028](../adr/0028-repair-extension-point.md).

```bash
coperceive model run --manifest MANIFEST --model MODEL --scenes DIR --out DIR --run-id faulted-repaired \
  --perturb '{"seed": 1, "agents": {"car-2": {"pose_offset_x": 1.0, "pose_offset_yaw": 2.0}}}' \
  --repair bev-grid-search --repair-option window_m=2.4
```

- `--repair NAME` selects one method. Nothing runs a repair without it.
- `--repair-option K=V` sets one option of that method; repeat it for more. The method checks every option before anything runs.
- `--repair` needs `--perturb`. It is refused when the model's frames carry none of the data the method reads (`bev-grid-search` reads LiDAR, so a camera-only model is refused).
- `coperceive robustness sweep` takes the same two arguments and applies the method in every cell.

To compare, run the same scenes three times under different run ids: without `--perturb`, with `--perturb`, and with `--perturb` and `--repair`. Then use `coperceive eval compare` or the viewer's run compare.

## Built-in: `bev-grid-search`

Coperceive's own implementation of a simple grid search. It is not an implementation of, and is not validated against, any published method.

For each agent other than the ego that sent a sweep, the ego's and the agent's LiDAR points are put into the world with the received poses and marked on a grid of `cell_m` cells in world x and y. Points farther than `range_m` from their sensor, and points less than `min_height_m` above the sweep's ground estimate (the 5th percentile of its point heights), are left out. Each candidate correction turns the agent about its received position by a whole number of `yaw_step_deg` steps, up to `yaw_window_deg` either way, and moves it by whole cells, up to `window_m` either way. Its score is the number of the agent's cells that land on a cell of the ego. The best candidate is used only when its score is at least `1 + margin` times the score of no correction and at least `min_gain_cells` above it; otherwise the received pose is sent. Ties go to the smallest turn, then the smallest shift. The search draws no random numbers.

| Option | Default | Allowed | Meaning |
| --- | --- | --- | --- |
| `cell_m` | 0.4 | 0.05 to 5 | Grid cell and translation step, metres. |
| `window_m` | 2 | 0 to 10 | Largest shift tried on x and on y, metres. |
| `yaw_window_deg` | 3 | 0 to 20 | Largest turn tried, degrees. |
| `yaw_step_deg` | 0.5 | 0.05 to 10 | Turn step, degrees. |
| `range_m` | 50 | 1 to 300 | Points farther from their sensor (horizontally) are left out, metres. |
| `min_height_m` | 0.3 | 0 to 5 | Points lower than this above the ground estimate are left out, metres. |
| `margin` | 0.1 | 0 to 10 | Relative gain over no correction that a candidate needs. |
| `min_gain_cells` | 20 | 1 to 1,000,000 | Cells a candidate must gain over no correction; a whole number. |

A search of more than 25 cells or 40 turn steps each way is refused, and so is a `range_m` more than 1,000 cells. The defaults were chosen by us and checked on a synthetic test world only; they are not tuned on any dataset.

**Units and directions.** x and y are world axes, yaw is about the world's up axis, counter-clockwise positive, applied as `Rz(dyaw) @ R` about the agent's own position: the same convention as the fault spec's `pose_offset_yaw`. A fault of +2° is undone by a correction of −2°.

**Limits.** LiDAR only; x, y and yaw only; it needs structure that both the ego and the agent see; a fault larger than the window is not found; it does not undo a delay (a delayed agent's sweep and pose are both from the earlier sample, so they agree); repeating structure, such as a row of parked cars or a long wall, can give a wrong best candidate. The ego is never moved.

## What is recorded

- `run.json` `provenance.repair`: `{"name", "version", "options"}`, the options with their defaults filled in, in one spelling (`window_m=2.0` and `window_m=2` are the same). The same object is part of the per-scene cache key, so a repaired run never reuses a scene computed without the repair or with other options.
- `<run>/perturbed/<scene>/repair.json`, beside the fault's `frames.json`, for every scene the model ran (below). It only ever describes this run's repair. A scene run without `--repair` has none (an older file is removed). A scene answered from the cache keeps the file only when it records the same method, version and options and the run that wrote it had the same `--agents`; otherwise the file is removed and `model run` prints `scene <id>: no repair.json: ...`: the boxes are this repair's (the cache key says so), but its diagnostics are not available. Add `--force --no-cache` to compute them.
- `sweep.json` of a repaired sweep has a `repair` object of the same form as `provenance.repair` ([robustness-sweep.schema.json](robustness-sweep.schema.json)).
- A run folder written with another repair, or without one, is not added to: `model run` refuses it before anything runs, because its finished scenes would be skipped and then recorded under this run's `provenance.repair`. Use `--force` to run its scenes again, or another `--run-id`. `--slurm` refuses it before the script is written, with `--force` too, because the job would replace `run.json` without seeing those scenes.
- A Slurm job script carries `--repair=NAME` and one `--repair-option=K=V` per option, each one shell-quoted word. The repair is checked when the script is written. The job's time limit (`#SBATCH --time`) is estimated from the model's time per sample and does not include the repair, which runs on the CPU while each frame is built. For a repaired job on long scenes, write the script with `--slurm` and without `--submit`, then submit it with a longer limit, for example `sbatch --time=02:00:00 <script>` (a limit given to `sbatch` takes the place of the script's own line).
- The job spec that `--slurm` writes beside the script, and so the capsule of the run, hold the repair in [`job.repair`](repro-card.md#job-and-its-bindings): the method, its version, all its options as it checked them, and the options as you gave them. `coperceive repro export --capsule` refuses a repaired run without a job spec, and one whose job spec names another repair than `run.json`. `coperceive repro rerun` writes the same repair words again; it refuses a method that is not installed, in the words of `model run`, and one that now has another version or other checked options, unless you pass `--accept-changed repair`. An option value that is a path does not fit the format, so such a plan gets no job spec (one line says why).

### `repair.json`

```json
{
  "format": "coperceive-repair-diagnostics",
  "format_version": 1,
  "scene_id": "...",
  "ego_agent_id": "...",
  "repair": {"name": "bev-grid-search", "version": "1", "options": {"cell_m": "0.4", "...": "..."}},
  "frames": [
    {"time_us": 0, "agents": [
      {"agent_id": "car-2", "changed": true,
       "error_before": {"xy_m": 1.2, "yaw_deg": 2.0},
       "error_after": {"xy_m": 0.0, "yaw_deg": 0.0},
       "diagnostics": {"accepted": true, "score_zero": 31, "score_best": 140,
                       "dx_m": -1.2, "dy_m": 0.0, "dyaw_deg": -2.0,
                       "agent_cells": 160, "ego_cells": 210}}
    ]}
  ]
}
```

The numbers only show the shape. Each frame lists every agent other than the ego whose pose was sent. `error_before` and `error_after` compare the pose that was received and the pose that was sent with the true pose of the sample the agent's data is from: horizontal distance in metres, and the yaw difference in degrees, signed, from −180 to 180. Coperceive computes them; the method never sees the true pose. `diagnostics` is what the method returned. For `bev-grid-search`, `dx_m`, `dy_m` and `dyaw_deg` are the best candidate and were applied only when `accepted` is true; `score_zero` and `score_best` are the scores of no correction and of that candidate; an agent without usable points has `accepted: false` and a `reason`.

## Writing a method

A method is a Python object with:

- `name` (text, the name users pass to `--repair`), `version` (text; change it whenever the output can change, since it is part of the cache key) and `modalities` (a tuple of the modality names it reads, such as `("lidar",)`; empty when it reads none);
- `check_options(options)`: takes the `--repair-option` values as text and returns every option, defaults included, as text in one spelling; raises `coperceive.robustness.repair.RepairError` with a message that says what to change;
- `repair(frame, options)`: takes a `RepairInput` and the checked options and returns a `RepairOutput`. The frame's mappings are read-only: a method changes a pose only by returning it, and an attempt to change the frame raises an error that stops the run.

`RepairInput` (in `coperceive.robustness.repair`) holds `scene_id`, `time_us`, `ego_agent_id`, `poses` (agent id to the received world-from-body pose, `coperceive.se3.SE3`), `source_times_us` (agent id to the sample time its data is from), `sensors` (the frame's sensors with their mounts as stored) and `points` (`(agent id, sensor id)` to the sweep as sent: little-endian float32 `x, y, z, intensity` in the sensor frame). `RepairOutput` holds `poses` (agent id to the corrected pose; an agent left out keeps its received pose) and `diagnostics` (agent id to a mapping of text keys to text, whole numbers, finite numbers or booleans).

Coperceive stops the run, as `partial` with the reason `repair_error: ...`, when a method raises (an attempt to change the frame included), returns a pose for the ego or for an agent the frame does not carry, or returns a diagnostic of another type. What it returned is copied when it is checked, so a later change to the returned mappings changes nothing.

A package registers a method in the `coperceive.repairs` entry-point group. The entry point names a class, or another callable without arguments, that returns the method; the method's `name` must equal the entry point's name:

```toml
[project.entry-points."coperceive.repairs"]
my-registration = "my_package.repair:MyRegistration"
```

**Security.** A method runs inside coperceive's own process, with your account's rights, unlike a model plugin, which runs as a separate process. Install only methods you trust. A package's method is imported only when you name it with `--repair`, and a package cannot take the name of a built-in method.
