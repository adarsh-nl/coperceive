# v0.2 B1: fault injection studio

Design note for item B1 of v0.2: a studio in the viewer where faults of the fault spec are set per agent and the fused detections are recomputed and compared with the clean run, a "Make this a sweep" action, and a repair hook with one simple baseline. The repair extension point is decided in [ADR 0028](../adr/0028-repair-extension-point.md); its contract is [Repair methods](../spec/repair-plugin.md). The fault definitions are the [perturbation spec](../spec/perturbations.md) (A6).

## 1. What exists

- **Faults.** Version 2 of the fault spec names agents (pose, time, sensor and calibration faults). `coperceive/robustness/apply.py` `decide()` gives, per frame and agent, whether it is present, the sample its data is from and the pose that is sent; `coperceive/models/inputs.py` `build_frame()` builds the frame the model receives from those decisions. A run records the spec in `run.json` `provenance.perturbation`, in the cache key and in `<run>/perturbed/<scene>/frames.json`.
- **Which models can be faulted.** A manifest says what a model reads from a frame (`inputs.frame_inputs`). The OpenCOOD models read poses and LiDAR sweeps; the Griffin models read raw files, so a fault is refused for them.
- **Sweeps.** `coperceive robustness sweep` runs a grid of global fault fields; with `--slurm` it writes one sbatch per cell, and with `--slurm-array` one Slurm job array over the cells (the first part of A5), whose tasks each take their cell's `--perturb` from a task map. `--repair` reaches both forms; b1d builds on the array form.
- **App.** The predictions panel shows a run's fault spec in one line; two evaluated runs can be compared; the confirm-command dialog (A3) and the job watcher exist for cluster jobs.
- **Missing.** No studio panel, no per-agent controls, no fault preview, no repair interface and no correction method. No shipped model runs on a laptop: the OpenCOOD models declare a GPU and run in a CUDA environment on the cluster.

## 2. Parts

| Part | Content | Depends on |
| --- | --- | --- |
| b1a (this part) | Repair interface and registry, the `bev-grid-search` baseline, `--repair` on `model run`, `robustness sweep` and their Slurm scripts, provenance, cache key, per-frame diagnostics, this note, ADR 0028, the spec page. No UI. | A6 |
| b1b | Server routes: the fault preview of one frame (`decide()` output, no model) and the list of which models can be faulted and where they run. Token and header rules as the other routes; path confinement. | b1a |
| b1c | Studio panel behind a setting that is off: agent picker (the ego shown and disabled, with the reason), one control per fault with units, seed, reset, the preview overlay, the repair picker, clean versus faulted compare through the existing two-run compare. App side of `--repair`: the desktop shell's job builder and its parity case. | b1b, A3 |
| b1d | Cluster recompute through the confirm-command dialog with the job watcher as progress; "Make this a sweep" as an A5 grid with the cell count shown before submit; the sweep chart; turns the setting on; the user guide. | b1c, A5 |

## 3. Local model for the studio

Options: (a) no local model: the preview is local, detections are always recomputed by a cluster job; (b) a built-in late-fusion model on the CPU that re-fuses an existing run's per-agent boxes under the faulted poses; (c) the OpenCOOD models on the user's CPU.

**Decision: (a).** Reasons:

- B1 asks for local recompute only where a model can run locally, and to say which models are which. "None can; detections are a cluster job" is a valid answer, and the smallest one.
- (b) is not a model plugin as the protocol stands: a plugin gets artefacts of models of its own manifest (`depends_on`), never another run's boxes, so (b) needs a protocol change or an analysis in the parent. Per-agent detections exist only for the demo scene and the Griffin per-side models, and Griffin models cannot be faulted at their inputs, so (b) would re-fuse clean boxes under faulted poses. That is a late-fusion pose-error experiment, not the model under faults, and would have to be labelled as such.
- (c) depends on the user's machine: the pinned OpenCOOD environment is a CUDA build for Linux; whether it runs on a laptop CPU is unverified.
- (a) is reversible: a later local model is an ordinary model plugin with `gpu: false`, and the studio offers local recompute for any model that declares it.

What the studio says per model (b1c): OpenCOOD models "Runs as a cluster job"; Griffin models "Faults cannot be applied to this model" with the reason; the test fixtures are not shipped. The geometric preview (faulted poses and sweeps drawn beside the true ones) is instant and needs no model.

## 4. The repair hook (b1a)

- **Seam.** `build_frame()`, after the fault decisions and after the sweeps are written, so the method gets the sweeps as sent (a LiDAR calibration fault included) and its corrected poses replace the received ones in the frame. This is the only place that works for every model that reads its frames, and it is in the parent, so no plugin changes.
- **What a method gets** (`RepairInput`): scene id, frame time, ego id, the received poses (world from body), the sample time each agent's data is from, the sensor mounts as stored, and the LiDAR sweeps of the model's selected sensors as sent. Never ground truth or a true pose; a test runs a method on a scene whose annotations fail when read. The mappings are read-only copies: the parent takes its own snapshot before the call and builds what it sends and records from it, so a method changes a pose only by returning it.
- **What it returns** (`RepairOutput`): corrected poses (an agent left out keeps its pose) and per-agent diagnostics (text, numbers, booleans). The parent refuses a pose for the ego, for an agent the frame does not carry, a non-finite diagnostic and any exception; the run then stops as `partial` with reason `repair_error: ...` (exit 3).
- **Registry.** A built-in table plus the entry-point group `coperceive.repairs` (as `coperceive.models` for model plugins). A package's method is imported only when its name is given; a package cannot take a built-in name. In-process means trusted code (ADR 0028).
- **Selection.** `--repair NAME` and `--repair-option K=V`, two separate arguments, on `model run` and `robustness sweep`. Explicit only; nothing runs a repair by default. `--repair` needs `--perturb` in this version: the diagnostics are measured against an injected fault, and a repair of recorded (unfaulted) poses would need another reference. A method must read what the model's frames carry (`bev-grid-search` reads LiDAR), or the run is refused before it starts.
- **Records.** `run.json` `provenance.repair` = `{name, version, options}` with the defaults filled in; the same object in the cache key, so a repaired run never reuses a scene computed without the repair or with other options; `<run>/perturbed/<scene>/repair.json` beside `frames.json`: per frame and agent whether the pose was changed, the method's diagnostics, and the error of the pose before and after against the true pose of the sample sent, computed by the parent. The file only ever describes this run's repair: a scene run without `--repair` has none (an older one is removed), and a scene answered from the cache keeps the file only when it records the same method, version and options; otherwise the file is removed and `model run` prints one line saying that the diagnostics of that scene are not available (`--force --no-cache` computes them). Adding to a run written with another repair, or none, is refused without `--force`, so finished scenes are never recorded under a repair that did not make them. `sweep.json` gains an optional `repair` object and a cell's run id includes the repair only when one is given, so every existing sweep id stays.
- **Slurm.** The job's `model run` line gets `--repair=NAME` and one `--repair-option=K=V` per option, each one shell-quoted word, so a value that starts with `-` stays a value. The repair is checked when the script is planned, not on the compute node.
- **Capsules.** The capsule format has no field for a repair. A repaired plan gets no job spec (one line says why) and `repro export --capsule` refuses a repaired run, so no capsule describes another run. Adding a capsule field is a format change for the capsule format's maintainers to decide.

## 5. The baseline: `bev-grid-search`

Coperceive's own implementation of a simple grid search. It is not an implementation of, and is not validated against, any published method.

For each non-ego agent with a sweep: every LiDAR point of the ego and of the agent is put into the world with the received poses. Points farther than `range_m` from their sensor, and points less than `min_height_m` above the sweep's ground estimate (the 5th percentile of its heights), are left out. The rest mark cells of a `cell_m` grid on world x and y. Each candidate turns the agent's points about the agent's received position by `dyaw` (whole `yaw_step_deg` steps up to `yaw_window_deg`) and moves them by whole cells up to `window_m`; its score is the number of the agent's cells that land on an ego cell. The best candidate is accepted only when its score beats the zero shift by the relative `margin` and by `min_gain_cells`; otherwise the pose is sent as received. Ties go to the smallest turn, then the smallest shift. No random sampling, so the result is the same on every run.

| Option | Default | Range |
| --- | --- | --- |
| `cell_m` | 0.4 | 0.05 to 5 |
| `window_m` | 2 | 0 to 10 |
| `yaw_window_deg` | 3 | 0 to 20 |
| `yaw_step_deg` | 0.5 | 0.05 to 10 |
| `range_m` | 50 | 1 to 300 |
| `min_height_m` | 0.3 | 0 to 5 |
| `margin` | 0.1 | 0 to 10 |
| `min_gain_cells` | 20 | 1 to 1,000,000, whole |

At most 25 cells and 40 yaw steps each way, and `range_m / cell_m` at most 1,000, which bounds the work per agent and frame to (2 × 40 + 1) × (2 × 25 + 1)² cell look-ups per occupied cell. The defaults are our choice, checked only on the synthetic test world; they are not tuned on any dataset.

Limits: LiDAR only; x, y and yaw only (no z, roll or pitch); it needs structure both agents see; a fault outside the window is not found; it does not compensate latency (a delayed agent's sweep and pose are from the same earlier sample, so they agree); the ground estimate is a heuristic; the ego is never moved.

## 6. Tests (b1a)

`tests/test_repair.py`: the baseline on a ray-cast two-agent world built with `tests/geomworld` (an offset inside the window corrected within one cell; +2° corrected by −2° and −2° by +2°; an offset outside the window and a world without overlap leave the pose unchanged; deterministic; options checked and written one way); unknown method refused with the known names; a package method loaded only when named and never replacing a built-in; a method never sees ground truth (sealed annotations) or a true pose; contract violations refused; a run sends corrected poses and writes `provenance.repair` and `repair.json`; a repaired run never reuses a cache filled without the repair; `model run` refusals; the Slurm line carries the selection through spaces, quotes, `$`, backticks, a leading `-` and non-ASCII; a sweep records the repair, changes only repaired cell ids and passes `--repair` to its scripts.

## 7. Real verification (b1a)

Three GPU evaluation runs of the CoBEVT LiDAR V2XSet checkpoint on the two prepared smoke scenes, one at a time: clean; a pose fault on one non-ego agent; the same with `--repair bev-grid-search`. Reported: the measured AP of the three and the median pose error before and after from `repair.json`, with no claim beyond those numbers. Scenes whose first agent is a roadside unit use the model's own ego rule (A6), so the faulted agent is never the model's ego.

## 8. Risks

1. A repair method runs inside coperceive: installing one is installing trusted code (ADR 0028, Security).
2. CPU cost per frame grows with the window and the number of occupied cells; it is bounded by the option limits and measured in the real verification. The Slurm time estimate does not include it (the docs say so and how to give a longer limit).
3. The baseline can make a pose worse where structure repeats (a row of parked cars, a long wall); the margin and the minimum gain reduce, not remove, this. Its diagnostics show what it did.
4. A repaired run has no capsule until the capsule format gains a field.
5. The app cannot request a repaired run until b1c; no plan-parity case changes in b1a because the app never sends `--repair`.
6. A cluster recompute takes minutes; the studio must say that the preview is instant and the detections are a job.
