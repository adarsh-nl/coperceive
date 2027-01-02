# Run a model

`coperceive model` drives a detection model as an isolated subprocess in its own Python environment over schema 1 scenes and writes a predictions format 1 run (`run.json` with `provenance` plus one `boxes.parquet` per scene). Every [step A consumer](eval.md)—`eval run`, `eval report`, `eval compare`, `serve --predictions` and `export bev --run`—reads the output unchanged. The normative contract is [the model-plugin spec](spec/model-plugin.md); the architectural decisions are in [ADR 0011](adr/0011-live-model-plugin.md).

```bash
coperceive model list
coperceive model inspect griffin
coperceive model check fake --manifest tests/fake_model_plugin/model.yaml
coperceive model run fake --manifest tests/fake_model_plugin/model.yaml \
  --scenes /path/scenes --out /path/predictions --run-id demo
coperceive model cache prune --out /path/predictions --plugin fake
```

## Commands

- `coperceive model list` enumerates installed plugins registered under the `coperceive.models` entry-point group (`name  source  location`) and, indented under each, its models: the key to pass as `--model` and, where the plugin's manifest states them, the dataset the model was trained on, its fusion kind, method, modalities and title. `--json` gives the same to programs ([spec](spec/model-plugin.md#cli)).
- `coperceive model inspect <plugin> [--manifest FILE] [--plugin-python PATH]` validates the manifest, prints it as canonical YAML, and reports the resolved interpreter path (or why it cannot be resolved) with where it came from: `interpreter_source: manifest environment.<kind>` or `interpreter_source: --plugin-python`.
- `coperceive model check <plugin> [--manifest FILE] [--model NAME] [--keep] [--work DIR] [--raw-root DIR] [--option k=v ...]` builds a synthetic cooperative scene (vehicle and UAV, four pose times, camera PNGs and lidar sweeps as requested by the model's modalities) and verifies the ten conformance rules of [the spec](spec/model-plugin.md#conformance-coperceive-model-check):
  1. `hello` arrives first with `protocol: 1`, matching plugin name and version, every manifest model, and a 32-hex `environment.checkpoint_md5`.
  2. `configure` is answered with `configured` (or `error` code `unsupported`, which marks the model `skipped`).
  3. Every `frame` is answered in order within `frame_timeout_s`.
  4. Every box passes `PredictionBox` and `validate_boxes` with a declared source and category.
  5. No files are written outside `{work_dir}`.
  6. The child does not read ground truth (`annotations.parquet` is `chmod 000` during the check).
  7. Clean exit `0` within `grace_s` of `bye`.
  8. Two passes over the same scene return identical boxes (unless `outputs.deterministic: false`).
  9. `cancel` on an outstanding frame is answered with `cancelled` when `capabilities.cancel` is true.
  10. Nothing but protocol JSON lines appears on `stdout`.
- `coperceive model run <plugin> --scenes ROOT --out PREDICTIONS --run-id ID` runs a model in batch mode over every scene (or `--scene-ids a,b`), validates every returned box, writes `<out>/<run_id>/<scene_id>/boxes.parquet` and `<out>/<run_id>/run.json`, and populates the per-scene cache. When a plugin defines multiple models, `--model NAME` selects one (or the model keyed `default` is chosen implicitly). Exit codes: `0` when all selected scenes complete, `1` on a user or configuration error, `3` on a protocol violation or early child exit (leaving a `partial` run), `4` on a frame or run timeout (`partial`).
  - `--evaluate` then scores the run exactly as `coperceive eval run <run-id> --root ROOT --predictions PREDICTIONS` would, on the run's scenes (its `--scene-ids` become `--scenes`, as the job stages only those) (complete or partial; `metrics.json` per scene and `evaluation.json` for the run). The protocol is the run's own (`--protocol`, recorded in `run.json`) unless `--eval-config PATH` names one; a config that disagrees with `--protocol`, or one that does not load, is refused before the model runs or a job is written. `--eval-preset ID` scores under a built-in evaluation preset instead, as `eval run --preset ID` does ([Evaluate, Evaluation presets](eval.md#evaluation-presets)): the result records the preset and what `run.json` says about each requirement it declares. It is refused, before the model runs or a job is written, without `--evaluate`, with an id that is not a built-in preset, and with a `--protocol` or `--eval-config` that says something else than the preset locks. Exit `5` means the run completed but scoring failed; a model failure keeps its own code ([spec §Exit codes](spec/model-plugin.md#exit-codes)).
  - `--agents a,b` runs the model for the listed agents only; without it, for every agent of a type the model takes. `run.json` records the list as `provenance.agents` (null without `--agents`). Without `--force`, `model run` refuses a run id whose finished scenes were written with other agents and names both lists; with `--force` it writes the selected scenes again, from the cache only when the cached scene was computed for the same agents. With `--slurm`, a run id whose finished scenes were written with other agents is refused before the script is written, also with `--force`: the job replaces `run.json`, which also stands for the scenes already there. A job that is still queued has made no run folder yet, so a second job with the same run id and other agents is not noticed: give each list its own run id. See [runs made before the agents were recorded](#runs-made-before-the-agents-were-recorded). A list without an id (`--agents ,`, or an empty shell variable) is refused.
  - **The same run id again.** The same command goes on where it stopped: finished scenes are skipped, the others run, and `completed_scenes` in `run.json` lists all finished scenes of the folder. `run.json` has one record for the whole folder, so without `--force` a run id whose finished scenes were made with another `--model`, `--option`, `--perturb` or `--source` is refused before anything is written, and the message names what differs. Give the new settings their own `--run-id`, or use `--force` to run the scenes again. `--force` with `--scene-ids` leaves the other scenes as they were; `run.json` then names them in `scenes_with_other_settings`. With `--slurm` such a run id is refused with `--force` too. `1` and `1.0` are the same value, and a checkpoint is compared by its content, so a copy under another path is the same checkpoint and a file that was overwritten since is another one. A fault with more than six digits goes on with the rounded value when a job recorded that, because a job gets the faults as a short text.
  - **After you prepare a scene again.** The boxes of a run belong to the scene the model saw, and each `boxes.parquet` records it ([the recorded scene](spec/predictions.md#the-recorded-scene)). When a finished scene has other sensor data, poses, calibration or manifest entries now, `model run` refuses the run id before anything is written and names the scenes: use `--force` to compute them again, or another `--run-id` to keep the earlier boxes. A scene without that record (made by an earlier version, or imported) is refused in the same way, because it is not known whether it changed. Corrected labels alone refuse nothing: score the run again. With `--slurm` such a run id is refused with `--force` too. A copy of the scene in another folder is the same scene; a change inside an image file is not noticed.
  - `--capture-features` also saves feature maps for a plugin and model that support it: per frame, one reduced map per agent before fusion, one of the fused features and, for models whose fusion has one, each agent's share in the fusion, under `<out>/<run_id>/<scene_id>/features/`, at most `--capture-max-bytes` bytes per run (256 MiB by default). The boxes do not change; the result cache is not read. A run id may be used again with or without the option: finished scenes are skipped as they are, so add `--force` to get maps for them. With `--slurm` the job's run line gets `--capture-features` (and `--capture-max-bytes` when given), and the run folder comes home with its `features` folders ([jobs](models/opencood.md#capture-feature-maps)). Such a job goes on with the maps the run folder already holds, and they count against its budget. Only a job with `--force` starts without them: its `run.json` lists just the maps it saved itself. The files are specified in [Feature capture](spec/feature-capture.md), and [the OpenCOOD model page](models/opencood.md#capture-feature-maps) says which models can be captured. The request and the answers travel in optional `capture` keys of `configure`, `configured` and `result`, which a run without the option never carries.
- `coperceive model train <plugin> --out RUNS --run-id ID ...` starts a training through a plugin whose manifest has a `train` block, `coperceive model checkpoints <plugin> --out RUNS --run-id ID` lists what it wrote, `coperceive model curve <plugin> --out RUNS --run-id ID` shows its loss and validation values, and `coperceive model package <plugin> --out RUNS --run-id ID --to DIR` writes one checkpoint into the archive `model run` loads; see [Training](#training) below.
- `coperceive model cache prune --out PREDICTIONS [--run-id ID] [--plugin NAME] [--model NAME]` removes cached scene directories and prints `pruned <count>`.

## Training

A plugin that can train says so in its manifest's `train` block ([spec §Training](spec/model-plugin.md#training)): the command of its training entry, what the entry needs, and what it writes. The OpenCOOD plugin has one; the Griffin plugin and the fake plugin do not, and `model train` refuses them by name. The task page is [Train a model](guides/train-a-model.md).

- **What runs.** The parent starts the entry as a child process in the plugin's interpreter, with an argv list, no shell, and the allow-listed environment of a model run. The manifest's secrets are not passed to it. The parent never imports the plugin or its dependencies.
- **The run folder** `<out>/<run-id>/` holds `train.log` (the training's own output), `curves.jsonl` (the [training curve file](spec/training-curve.md): loss terms per step and validation values per epoch, read from the log while the training runs), `coperceive-code.json` (the coperceive version and commit that trained) and the checkpoint files, written there directly.
- **Checkpoints.** `model checkpoints` lists them with epoch, size and time and names the best one by the validation value of its epoch in the curve file; of equal values the earliest wins, and without a validation value none is called best.
- **Curve.** `model curve` reads the curve file once, also while the training runs, and prints its values thinned to `--points` ([Train a model](guides/train-a-model.md#read-the-curve)).
- **Packaging.** `model package` writes the best checkpoint, or one named with `--checkpoint`, with the run folder's files the `train` block's `writes.package` names into `<to>/<run-id>-<checkpoint>.zip`, and a provenance file without paths beside it. A checkpoint that is empty or, where the plugin says its checkpoints are zip archives, does not read as a whole one is refused. `--reuse` takes an archive that is already there when it holds exactly this checkpoint ([Train a model](guides/train-a-model.md#package-a-checkpoint-for-evaluation)).
- **From an experiment.** `coperceive experiment train` plans the same training job from an experiment file with a `train` block, and `experiment fetch` writes its run record ([Run an experiment on a cluster](guides/experiments.md#train)).
- **Resume** is the same command with `--resume-from CHECKPOINT`: the entry's arguments and the job script gain that one pair. The curve file is appended to and never repeats a point. Without it, a run folder that already holds checkpoints is refused, also when a job is planned (no script is written); a folder that holds no checkpoint (only the log and curve file of a refused or failed start) is used again, and both are appended to.
- **Slurm.** `--slurm` writes `<out>/.slurm/<run-id>.train.sbatch` through the planner `model run --slurm` uses: the same header rules, the same guarded module lines, the same `--slurm-gres` and `--slurm-constraint` for one run, and `--submit` to submit. CPUs and memory come from the `train` block. `--slurm-time` is required, because nothing estimates a training run. Without `--slurm`, `--submit`, `--stage-data` and `--slurm-time` are refused with a message that names the option, and the options that only describe the job (`--slurm-partition`, `--slurm-gres`, `--slurm-constraint`, `--slurm-logs`, `--slurm-python`, `--slurm-scratch-template`) are ignored, as `model run` ignores them. The job runs the same `model train` in place: it writes into the run folder directly, so a job stopped at its limit keeps every finished epoch, and it ends with `model train`'s exit code 4 (the script passes the scheduler's TERM on to `model train`, also where only the job's shell gets it, and waits until the training is stopped, which takes up to about 11 s; a site that kills the job sooner ends it without that status: [what you see at the limit](guides/train-a-model.md#at-the-time-limit-or-after-a-cancel)); scratch holds temporary files and, with `--stage-data`, a copy of the two data folders. No job spec (`<run-id>.job.json`) is written beside a training job: that format describes `model run` jobs.
- **From the desktop app.** HPC Workspace → Training runs `coperceive experiment train` on the server for you, one confirmed command at a time, draws the curve and opens a checkpoint as a new evaluation ([Train a model](guides/train-a-model.md#from-the-desktop-app)).

## Worked example: the fake plugin

`tests/fake_model_plugin/` is a complete, dependency-free plugin that runs in `coperceive`'s own interpreter (`environment: {current: true}`) and finishes in under a second on a login node. Its manifest (`tests/fake_model_plugin/model.yaml`):

```yaml
spec_version: 1
name: fake
version: "0.0.1"
licence:
  notice: "fixture, no licence"
environment:
  current: true
models:
  default:
    description: one car box five metres ahead of each requested agent
    inputs:
      modalities: [camera, lidar]
      frames: single
    outputs:
      categories: [car, pedestrian]
      score_note: constant 0.9
      sources:
        single: fake constant offset
    resources:
      gpu: false
      cpus: 1
      memory_gb: 2
      seconds_per_sample: 0.01
    options:
      extra: {type: bool, default: false, description: emit a pedestrian too}
      misbehave: {type: str, default: "", description: fault injection for tests}
  known-answer:
    description: the ground truth of every requested agent, shifted by offset_m along x (tests only)
    inputs:
      modalities: [camera]
      frames: single
    outputs:
      categories: [car, pedestrian, sign, truck, pole, cone]
      score_note: constant 0.9
      sources:
        single: ground truth shifted by offset_m
    resources:
      gpu: false
      cpus: 1
      memory_gb: 2
      seconds_per_sample: 0.01
    options:
      offset_m: {type: float, default: 0.0, description: shift along world x in metres}
      scramble_labels: {type: bool, default: false, description: rotate each box category to a different class}
commands:
  batch: ["{python}", "{plugin_dir}/worker.py", "--model", "{model}"]
```

### Writing a manifest

Every manifest has `spec_version: 1`, `name`, `version`, `licence` (`notice` required, optional `spdx` and `citation`, copied into `run.json` `notes`), `environment`, `models` and `commands`. Unknown keys anywhere fail validation with their dotted key path.

- **`environment`** picks the interpreter without activating a shell:
  - `conda: <name or prefix>` resolves `<prefix>/bin/python` under `$CONDA_ENVS_PATH` or `~/.conda/envs/<name>`.
  - `python: <path>` uses a specific interpreter path.
  - `current: true` uses `coperceive`'s own `sys.executable`.
  - `modules: [...]` lists HPC environment modules for the Slurm emitter (`module load ...`).
  - `secrets: [VAR_NAME, ...]` names environment variables to pass through from the parent process; values are never stored in manifests, `run.json`, cache entries, logs or sbatch files, and any secret value of 4 or more characters is redacted to `[redacted]` in `parent.log`, `plugin.log` and error strings.
  - `inherit_ld_library_path: true` forwards `LD_LIBRARY_PATH` when required by CUDA modules.

#### Plugin interpreter (`--plugin-python`)

The manifest's `environment` is the default. When your environment has another name or lives elsewhere (a conda env called something else, a venv, a module-provided Python), pass its interpreter instead of editing the manifest:

```bash
coperceive model run <plugin> --plugin-python /path/to/envs/<your-env>/bin/python ...
```

- `model run` (with or without `--slurm`), `model check` and `model inspect` take it.
- It is one full path to an interpreter, for conda and venv alike (a conda env's is `<prefix>/bin/python`; `conda run -n <your-env> which python` prints it). Nothing is activated, as for the manifest's `conda:`.
- It is checked before anything runs or is submitted: the path must be an absolute path to an executable file, or the command stops with `--plugin-python: give a full path`, `--plugin-python: no interpreter at <path>` or `... is not executable`.
- `--slurm` writes it into the job's `model run` line exactly as given, so the compute node uses the same path; the job checks it again when it starts.
- `run.json` records it as `provenance.plugin_python`. A run without it has no such key.
- A dependency the run starts (`depends_on`) is the same plugin and uses the same interpreter.
- A `model run` from a registered codebase's clone folder (the OpenCOOD plugin's `code_dir`) that gives no `--plugin-python` takes the interpreter `coperceive model clone --python` recorded beside the clone, prints `interpreter: <path>, recorded with the clone <folder>` on its error output and then behaves exactly as if the flag named it ([Bring your own model](guides/own-model.md#run-a-model-from-the-clone)).
- **In the desktop app:** New evaluation has an optional **Plugin interpreter** field for a built-in model. It starts from the server's default (Settings → Model runs → Plugin interpreter for built-in models), and each run can change or clear it. The app refuses a path that does not start with `/` (`--plugin-python: give a full path`) or that contains a line break, before a plan is saved or a job is submitted. The plan records the path, and the job's `model run` line ends with `--plugin-python <path>`, shell-quoted exactly as the CLI's. Empty means the manifest's `environment`, and the line is unchanged.
- **`inputs`** declares `modalities` (`camera`, `lidar`, `radar`), `agents` (agent types or `any`), `sensors` (glob patterns), `frames` (`single` or stateful `sequence`), and optional `raw` path templates (with `{scene}`, `{agent}`, `{agent_root}`, `{sensor}`, `{time_us}`, `{frame}` plus `raw_agent_roots` and `raw_clock`). Every path sent to the child is resolved through `confine` against `--scenes`, `--raw-root` or `--media-root`.
    - **`frame_inputs`** says what your worker reads from each `frame` message: a list out of `poses`, `points` and `images`. Write it. `--perturb` changes exactly these inputs, so the list decides whether a fault can reach your model: with a non-empty list the run goes ahead and your worker is told what was applied; with `frame_inputs: []` (a worker that reads raw files itself) a run with `--perturb` is refused; without the key the run goes ahead and prints a warning that names the key.
    - **`ego`** states which agent your model treats as the ego, for example `ego: {option: ego_agent, first_of_type: vehicle}`: the agent id in that option when it is set, else the first agent of that type. A fault spec never touches the ego, and with this key the run leaves your model's ego alone. Without it the ego is the first agent of the run. Both keys are specified in [Frame inputs and faults](spec/model-plugin.md#frame-inputs-and-faults).
- **`outputs`** sets `categories`, `score_note`, `sources`, `agent` (`request` or a fixed agent type such as `vehicle` for fused outputs), `artifacts`, `transient_artifacts`, and `deterministic`.
- **`resources`** sets `gpu`, `cpus`, `memory_gb`, `seconds_per_sample`, `staging_seconds`, `conversion_seconds`, `frame_timeout_s`, `run_timeout_s`, `grace_s`, `slurm_constraint` and `max_inflight`.
- **`commands.batch`** is an argv template using only `{python}`, `{plugin_dir}`, `{work_dir}` and `{model}`, executed with `shell=False`.

## Protocol

The parent and child communicate over `stdin` and `stdout` with UTF-8 newline-delimited JSON (`protocol: 1`, max 16 MiB per line). `stderr` is written to `<work_dir>/plugin.log`, and every protocol line goes to `<work_dir>/parent.log` after secret redaction.

1. **`hello` (child → parent, first line):** reports `plugin`, `version`, `models`, `capabilities` (`live`, `cancel`, `max_inflight`), `git_commit`, and `environment`. `environment.checkpoint_md5` (32 lowercase hex chars) is mandatory; when `environment.checkpoint_path` is given, the parent hashes the file on disk itself and rejects any mismatch as a protocol violation. Models without weights hash their own worker source file.
2. **`configure` (parent → child, once per scene):** sends `model`, `scene_id`, `agents`, `source`, validated `options`, `work_dir`, `scene_dir`, optional `raw_root` and `artifacts` (`{model: {artifact: path}}`), `device`, calibrated `sensors`, and the ordered `samples` list (`time_us`). Ground truth is never sent. A run with `--perturb` adds `faults` (the spec's version and the ego it was applied around) for a model that declares frame inputs.
3. **`configured` (child → parent):** confirms setup for `scene_id` and may attach `timings` (`{"conversion_s": ..., "inference_s": ...}`). The child may emit `progress` messages before `configured` while a dataset-level toolkit initializes.
4. **`frame` (parent → child, in increasing `time_us`):** sends `id`, `scene_id`, `time_us`, `poses` of all agents present at that timestamp, confined camera `images`, and lidar `points` extracted into `<work_dir>/inputs/<id>/` as little-endian float32 `x, y, z, intensity` (`xyzi_f32le`, removed once the frame is answered). In a run with `--perturb`, a model that declares frame inputs also gets `faults`: how old each agent's data is, in microseconds.
5. **`result` (child → parent):** returns `id`, `boxes` (`agent_id`, `source`, `category`, `score`, `track_id`, `center`, `size_lwh`, `quaternion`, `frame` in `{body, world}`), and any finished `artifacts`. Every box is validated with `PredictionBox` and `validate_boxes`, and boxes for an unrequested agent fail the scene as a protocol violation.
6. **`bye` (parent → child):** closes the session; the parent waits `grace_s`, then sends `SIGTERM` and `SIGKILL` to the child's process group if needed.

## Caching and transient artefacts

Completed scenes are cached under the run directory at:

```text
<predictions root>/<run_id>/cache/<plugin>/<model>/<checkpoint_md5>/<scene_id>/
  result.json
  artifacts/
```

Before sending `configure` for a scene, `model run` checks the cache. On a rerun, the parent never trusts the old `run.json` digest alone: it checks `provenance.checkpoint` (`path`, `size`, `mtime_ns`, `md5`) against the file on disk, re-computing the MD5 whenever the file's size or mtime changed. When `manifest_sha256`, the effective `options`, the agents the scene is run for, the source (for a model with several), the fault spec, the repair and the content of the scene match and all cached rows validate, `boxes.parquet` is written directly from the cache without starting the child process (`cache_hits` increments in `provenance`). `--no-cache` disables reading and writing the cache. A cached scene that was prepared again since, or that an earlier version cached without recording the scene, is computed again, and `model run` prints a line that says so.

`manifest_sha256` is the hash of the manifest file's bytes, so any change to a manifest has two effects on the runs made before it, and an upgrade of coperceive that changes a shipped manifest is such a change. `model run` into a run folder that was written with the earlier manifest stops with `was written with manifest_sha256 ...`, and the cached scenes of that folder no longer match. Use a new `--run-id` and keep the old run as it is, or pass `--force` to write into the old folder; either way the scenes are computed again. The manifests of the Griffin and OpenCOOD plugins both changed when they gained `inputs.frame_inputs` (see `inputs` above).

### Transient artefacts (`outputs.transient_artifacts`)

Some intermediate artefacts are too large to duplicate into every scene's cache directory or copy back from node-local scratch to `$HOME`. In Griffin, the drone-side pass writes 1,490 `track_query` pickle files (11 GB across the 10 val scenes) that only the `instance-fusion` pass in the same job reads. Listing `transient_artifacts: [track_query]` under `outputs`:

- keeps `track_query` in `<work_dir>/artifacts/drone-side/track_query/` for dependent models in the same run;
- skips copying `track_query` into `<run_id>/cache/.../artifacts/`;
- adds `--exclude='artifacts/drone-side/track_query/***'` to the Slurm job's copy-home `rsync`.

If a later run needs a dependent model whose cached dependency no longer has its transient artefact on disk, `model run` automatically bypasses the cache for the dependency and re-runs it to regenerate the artefact. With `--force` it does the same when a scene was prepared again after the dependency ran.

### Runs made before the agents were recorded

Earlier versions neither recorded `--agents` nor compared them, so a rerun of a run id with another list could keep or return the boxes of the earlier list. A run is affected only if its run id was used more than once with different `--agents` (one of the times may be without the option). To check a run whose `run.json` has no `provenance.agents`:

- Look for `model run` command lines, in your shell history and scripts, that share an `--out` and a `--run-id` and differ in `--agents`. The first one that finished a scene filled its cache. A later one with `--force` got those boxes back, unless it also had `--no-cache`, another option, another fault spec or another `--repair`; one without `--force` kept the boxes that were there.
- In `run.json`, any `cache_hits` above 0 means that this many scenes came from the cache, whatever `frames_run` is. A scene folder with a `boxes.parquet` that `completed_scenes` does not list was not written by the last command and holds the boxes of an earlier one (these versions listed only the scenes of the last command). Both are normal when every command used the same agents, and wrong when they differed.
- The `agent_id` column of a scene's `boxes.parquet` names the agents with boxes. An agent that was not asked for shows that the boxes are of another list. A missing agent proves nothing by itself: the model may have found nothing for it, and a fused model reports boxes for the ego only.

If in doubt, run the command again with `--force` and then score the run again (`--evaluate`, or `coperceive eval run`). The cached scenes of earlier versions do not say which agents they hold, so they are not used: this first `--force` runs the model again. Without `--force`, a folder that does not record its agents is refused when `--agents` is given; without `--agents` its finished scenes are kept as they are, with a warning, and the record stays without `agents`. That needs boxes that record the scene they were computed from: a folder whose boxes an earlier version wrote does not, and is refused in both cases (**After you prepare a scene again**, above). A job written with `--slurm` does the same. With `--slurm --force` the job cannot keep it that way: without `--agents` it is planned with a warning, and its `run.json` then says for the whole folder that no agents were named. Choose another run id if an earlier command may have used `--agents`.

### Runs made before other settings were refused

Earlier versions kept the finished scenes of a run id that was asked for again with another `--model`, `--option` or `--perturb`, but wrote the new values into `run.json` and `perturbation.json`. For a model with several sources (none of the shipped plugins has one), `--force` with another `--source` could return the cached boxes of the earlier source, and `run.json` did not record the source.

One case shows in the folder: `perturbation.json` is there, but `run.json` has no `provenance.perturbation`. A command without `--perturb` then replaced the record of a faulted run, and the boxes may be the faulted ones. (A `--perturb` command with `--force` that was stopped before its first scene leaves the same two files.) `model run` refuses such a folder without `--force`; with `--force` and without `--perturb` it runs the scenes again and removes `perturbation.json`, which `eval run` and `repro export` otherwise take for the fault of the run.

The other cases cannot be seen in the folder. If your shell history or scripts have `model run` lines that share an `--out` and a `--run-id` and differ in one of these, run the last one again with `--force`, add `--no-cache` to leave out every cached box, and score the run again. A run id that was always used with the same settings is not affected; neither are sweeps and the desktop app, which make a run id of their own for each request.

## Dependencies (`depends_on`)

A model that consumes another model's artefacts declares `depends_on` in the manifest (`tests/fake_model_plugin/model-two.yaml` and Griffin's `instance-fusion`):

```yaml
depends_on:
  - {model: drone-side, artifact: track_query}
```

When `model run` needs a child for the dependent model:

1. If `--artifacts DIR` is given, it looks up `DIR/<model>/<artifact>` and passes that path in `configure.artifacts`.
2. Otherwise (unless `--no-auto-dependencies` is set), it runs the dependency model first as a standalone predictions run named `<run_id>-<model>` sharing the same `--work` directory, so both runs get their own `boxes.parquet` and `run.json` provenance. The dependency gets the value of each `--option` that it requires (one without a default, such as Griffin's `ckpt_root`); its other options keep their defaults.
   An artefact that is already in the `--work` directory is used only when the run `<run_id>-<model>` computed every selected scene as it is now. Otherwise the dependency runs first here too; with `--no-auto-dependencies` the command stops and says so. What `--artifacts` names is used unchecked: make sure it was computed from these scenes.
3. The artefact path reaches the dependent child exclusively through `configure.artifacts["drone-side"]["track_query"]`, and is recorded in `provenance.dependencies`. If the dependent model itself is served completely from the cache, no dependency is run.

## Slurm mode and provenance timings

Adding `--slurm` emits `<out>/.slurm/<run_id>.sbatch` along with the exact `rsync --files-from` lists (`.scenes.txt` and `.raw.txt`) for the selected scenes and prints the script without running the model; adding `--submit` submits it via `sbatch`.

- **Staging and scratch:** jobs use `SCRATCH="/local/$SLURM_JOB_ID"` with an `EXIT` trap, stage only the scene files (omitting `points.bin` for camera-only models) and the raw files expanded from `inputs.raw` across thedependency closure, and time the `rsync` wall clock (`--staging-seconds "$STAGING"`).
- **Job spec:** beside the script, `--slurm` writes `<out>/.slurm/<run_id>.job.json` and prints `wrote <path>` for it. It is the job as data: the selection, the model options in order, the flags, the resolved `#SBATCH` values with the time limit that was written, and a named binding in place of every path (`manifest`, `scenes`, `out`, `python`, ...). It also records the estimate that the script's opening comment states, because that comment changes once an earlier run lies under `--out`. Together with the files the bindings stand for (the manifest and the scenes among them), it holds what the job script was written from, and it is the `job` block of a [reproducibility capsule](spec/repro-card.md#the-job-spec-file). When a value of the job does not fit that format (for example a scratch template that does not start with `/`, or a module name with `@`), the script is written exactly as before, no job spec is written, and one line that starts with `no <run_id>.job.json written:` names the value, says why and says what to change. Planning never fails because of the job spec: if the file itself cannot be written, the script is still written and printed, and the same kind of line says so.
- **Fault-tolerant copy home:** the script runs `coperceive model run` under `set +e`, captures `RC=$?`, copies the finished scenes to `<out>/` first, then `run.json`, which names them, and then the rest of the run folder and every dependency run `<run_id>-<dep>`. After that `$SCRATCH/out/` and the `<work>/` logs and non-transient artefacts (`*.log`, `artifacts/***`) go to `~/results/$SLURM_JOB_ID/`, and the script exits with `$RC`. A signal that comes during these copies does not cut one off: `rsync` runs again. A partial or failed run never loses its completed scenes or logs to the scratch trap.
- **At the time limit or after a cancel:** the script asks the scheduler for a signal before the time limit (`#SBATCH --signal=B:TERM@<seconds>`): a tenth of the limit, at least 60 and at most 300 seconds, and none for a limit below 5 minutes. The job's shell passes the signal on to the run. The run drops the scene it is in, writes `run.json` as `partial` with the reason `cancelled: ...`, and ends with exit 4. The job then copies as above, scores nothing, and exits with 4. So the last part of the time limit is not for new scenes; `--time` is not raised for it. A run that had just ended counts as complete; with `--evaluate` the job then exits with 5, because it was not scored.
- **The same job again:** without `--force` the job first copies the run folder `<out>/<run_id>` into its scratch folder when there is one, so the same command submitted again runs only the scenes that are not finished, and then scores when it was asked to. The scores of an earlier scoring are not copied: they stay in `<out>/<run_id>`, and scoring that you do there while the job runs is kept unless the job scores the run itself. Finished scenes of the folder that the job does not select are kept as they are and stay in `completed_scenes`; the job neither runs nor scores them. When every selected scene is finished already, the model is not started and the job exits with 1 and `already has every selected scene` (with `--evaluate` it is scored again first). A model that this one depends on runs again for all selected scenes when a scene is missing, because the job does not have its artefacts. With `--force` the job starts from an empty folder and runs every selected scene again; when new boxes replace earlier ones at home, the record of their scores (`evaluation.json`) is removed there first.
- **Scoring in the job (`--evaluate`):** the model's run line is unchanged. After the run has been copied home, the job runs `coperceive eval run "$RUN_ID" --root "$SCRATCH/scenes" --predictions "$SCRATCH/out"` (with the run's `--protocol`, the absolute `--eval-config` path as `--config`, and the `--eval-preset` id as `--preset`, in that order) on the scenes it staged, then copies the run directory home again with `metrics.json` and `evaluation.json`. A scoring step stopped by `--time` or memory never costs the run, and the files of a scoring that was stopped or killed half-way are not copied home. When scoring fails for a run that has good scores already, those stay and only `evaluation.failed.json` comes home, with the reason; this also holds with `--force`, as long as the job brought no new boxes for a scene that has boxes there ([Predictions](spec/predictions.md#evaluationfailedjson)). The job exits with the model's code, or `5` when the model completed and scoring failed, including when the run left no `run.json` to score (reported on stderr, never skipped silently). The `--time` estimate below does not include scoring. In the desktop app, New evaluation's **Score the run after it finishes** writes the same step into the app's job ([Evaluate a run](guides/evaluate.md#score-a-model-run-in-one-step)). The app's saved plan can carry an evaluation preset too (`eval_preset`), and its job then ends the scoring line with the same `--preset <id>`; the form has no field for it yet, and a job without one is the job it was. The app checks only that the value has the shape of a preset id and that the run is scored: whether the id is a built-in preset, and whether it agrees with the AP protocol, is decided by `eval run` in the job, which exits 5 with the reason and leaves the model's output in place.
- **Wall-time estimation (`--time`):** computed as:
  $$\text{staging\_s} + \text{conversion\_s} + \text{per\_sample\_s} \times N_{\text{samples}}$$
  summed over the model's dependency closure, rounded up to the next 10 minutes, and doubled for safety margin. On the first run, the three parts come from the manifest's `resources` (`staging_seconds`, `conversion_seconds`, `seconds_per_sample`). Once a run under `--out` has recorded a timing split in `provenance.timings` (`staging_s` from the parent's `rsync`, `conversion_s` and `inference_s` from the child's `configured.timings`, and `per_sample_s = inference_s / frames_run`), subsequent emissions automatically use the newest run's measured values.
- **GPU request and node features for one run (`--slurm-gres`, `--slurm-constraint`):** by default the job asks for `--gres=gpu:1` when the manifest says `gpu: true` and writes the manifest's `slurm_constraint`, if it has one. When your environment needs one class of GPU (for example a torch build that has no kernels for the newest cards), say so for the run instead of editing the manifest:

  ```bash
  coperceive model run <plugin> ... --slurm \
    --slurm-gres gpu:typea:1 \
    --slurm-constraint 'feata|featb'
  ```

  - `--slurm-gres` takes `gpu:<count>` or `gpu:<type>:<count>`. `--slurm-constraint` takes node feature names joined by `&` (all of them) or by `|` (any of them), not both in one expression. A GPU type or a feature name is up to 64 letters, digits, `_`, `.` or `-`, starting with a letter or digit; a count is 1 to 999; at most 16 names. `typea`, `feata` and `featb` are placeholders: use the GPU type and feature names your cluster lists (`sinfo -o "%P %G %f"`).
  - Each value wins over the manifest. The order is: the flag, then `COPERCEIVE_SLURM_GRES` or `COPERCEIVE_SLURM_CONSTRAINT` (as `--slurm-partition` and `COPERCEIVE_SLURM_PARTITION`), then the manifest, then the default. Spaces around a value are dropped, and a flag or variable that is empty or blank counts as not given. The command prints `--gres from ...` and `--constraint from ...` for a value the run set itself, and the script says so in a comment.
  - Both values go into `#SBATCH` lines, which honour no quoting. Anything else (spaces, quotes, `$`, backticks, a leading `-`, a line break, non-ASCII, lists, node counts, brackets) is refused with a message that names the allowed forms, and no script is written. The manifest's own `slurm_constraint` keeps its wider syntax.
  - A typed request beside the manifest's own constraint must be a type that constraint names (`gpu:typeb:1` beside `slurm_constraint: "typea"` is refused). If your site names GPU types and node features differently, pass `--slurm-constraint` as well: a pair you set yourself is not checked, the scheduler judges it.
  - The desktop app has the same two values under **Advanced** in **Submit this run** ([Evaluate on HPC](guides/evaluate-on-hpc.md#4-submit-this-run)), with the same rule.
- **Environment modules in the job:** `module` is a shell function, and a batch job's shell has it only when the shell you submitted from exported it or a start-up file defines it. A job that loads modules (the interpreter's `python/<version>` or the manifest's `environment.modules`) checks for it first. Without it the job stops at once with exit 1 and a message that says so, instead of `module: command not found` (exit 127). Submit it again from a login shell: by hand, for example `bash -lc 'sbatch <script>'`, or by running `coperceive model run ... --slurm --submit` there. If the login shell has no `module` either, or the desktop app submitted the job, ask the cluster's administrators how batch shells get `module`. A job that loads no modules skips `module purge` in that case and runs on (the desktop app writes no module line for such a job).
- **GPU provenance and constraints:** `provenance.gpu` records the GPU model name (from `hello.environment.gpu` or `nvidia-smi`). Griffin acceptance runs pin `slurm_constraint: "a40"` so kernel execution matches the reference A40 runs byte for byte; `"a40|a100"` remains a supported manifest setting for non-acceptance runs (both carry compatible SASS in `torch 1.9.1+cu111`, whereas L40S `sm_89` does not).

## Experiments (`coperceive experiment`)

An experiment file is the `experiment` block of a [reproducibility capsule](spec/repro-card.md#experiment): dataset, scenes, model and checkpoint, evaluation rules and faults, with no paths. `coperceive experiment plan <file> --bind scenes=PATH --bind out=PATH ...` turns it into the `model run --slurm --evaluate` command line above, prints that line, and lets `model run`'s own parser and planner write the job script and job spec, so the two commands write the same files byte for byte. `experiment submit` does the same and then calls `sbatch` only after a yes (a question on a terminal whose answer defaults to no, or `--yes`), always for a new run id and never with `--force`. `experiment status` reads the job's state from Slurm (`squeue`, then `sacct`), `experiment cancel` shows the `scancel` command of a pending or running job and runs it only after a yes, and `experiment fetch` copies the finished run's small files and writes its run record. The plugin's `configured` message may name the model it loaded (`loaded_model`), which `run.json` records and the run record keeps, so a checkpoint run under another model's key shows there. Step by step: [Run an experiment on a cluster](guides/experiments.md).

## Griffin plugin (`plugins/griffin/`)

The Griffin plugin (`coperceive-griffin-model`) wraps the four released Griffin-25m camera-only Agile/UniAD checkpoints in the `~/.conda/envs/griffin` Python 3.8 environment. Because HPC compute nodes have no internet access, build the wheel on the login node into `~/wheelhouse` and install from there with `--no-index`:

```bash
.venv/bin/pip wheel plugins/griffin --no-deps --no-build-isolation --no-index -w ~/wheelhouse
.venv/bin/pip install --no-index --find-links ~/wheelhouse coperceive-griffin-model
```

| Model key | Agent & source | Cameras | Checkpoint MD5 | Dependency |
| --- | --- | --- | --- | --- |
| `vehicle-side` | `vehicle · single` | 4 vehicle | `1201f5692e390a75e5b5ab0efa0cae19` | none |
| `drone-side` | `drone · single` | 5 drone | `41734b8d764d1213935a231a3419f655` | writes transient `track_query` |
| `instance-fusion` | `vehicle · fused` | 4 vehicle | `7e1448188b6e99ca6303575c3466b97f` | `drone-side` `track_query` |
| `early-fusion` | `vehicle · fused` | 4 vehicle + 5 drone | `ccf39651d3e4381ec06e4d0709821949` | none (`--early_fusion` tables) |

Each model also accepts `--option det_json=<path>` and `--option nusc_root=<dir>` to index an existing `results_nusc_det.json` without a GPU, which is what `coperceive model check` and login-node verification use.

The Griffin models answer from the staged raw files and read nothing from the frames they are sent (`inputs.frame_inputs: []` in the manifest). A perturbation cannot reach them, so `coperceive model run griffin ... --perturb` and a robustness sweep of a Griffin model are refused before anything starts ([Perturbations](spec/perturbations.md#models-and-faults)).

Every Griffin model declares the required parameter `ckpt_root`: the root folder of the released 25m checkpoints (the folder that holds `griffin_50scenes_25m/`). It has **no default**, because the released checkpoints live wherever your cluster keeps them. Pass it as `--option ckpt_root=<dir>`; without it `model run`/`model check` stop with a message naming `ckpt_root` before writing a script or starting a run. The worker receives it as `--ckpt-root`.

## Reproducing the Griffin numbers

The four Griffin-25m camera-only Agile models can be reproduced and evaluated on an HPC cluster with Slurm and NVIDIA A40 GPUs using the `coperceive model run --slurm` commands below. The val split contains 10 scenes (1,490 frames).

### Slurm execution commands

Staging requires the converted val scenes, the raw Griffin release, and an output directory for predictions:

```bash
# 1. Vehicle-side single model (job ~24m wall on A40)
coperceive model run griffin --model vehicle-side \
  --scenes /path/to/staged-scenes \
  --raw-root /path/to/griffin-release \
  --media-root /path/to/griffin-release \
  --option ckpt_root=/path/to/griffin-ckpts \
  --out /path/to/predictions \
  --run-id griffin25m-vehicle-plugin \
  --slurm --submit

# 2. Drone-side single model (job ~20m wall on A40)
coperceive model run griffin --model drone-side \
  --scenes /path/to/staged-scenes \
  --raw-root /path/to/griffin-release \
  --media-root /path/to/griffin-release \
  --option ckpt_root=/path/to/griffin-ckpts \
  --out /path/to/predictions \
  --run-id griffin25m-drone-plugin \
  --slurm --submit

# 3. Instance-fusion cooperative model (job ~40m wall on A40; auto-runs drone-side dependency)
coperceive model run griffin --model instance-fusion \
  --scenes /path/to/staged-scenes \
  --raw-root /path/to/griffin-release \
  --media-root /path/to/griffin-release \
  --option ckpt_root=/path/to/griffin-ckpts \
  --out /path/to/predictions \
  --run-id griffin25m-instance-plugin \
  --slurm --submit

# 4. Early-fusion cooperative model (job ~32m wall on A40; num_cams=9)
coperceive model run griffin --model early-fusion \
  --scenes /path/to/staged-scenes \
  --raw-root /path/to/griffin-release \
  --media-root /path/to/griffin-release \
  --option ckpt_root=/path/to/griffin-ckpts \
  --out /path/to/predictions \
  --run-id griffin25m-early-plugin \
  --slurm --submit
```

### Reference paths

On the HPC, canonical read-only acceptance runs are preserved under:
`/home/cluster-user/results/reference-stepb-20261020/predictions/`

- `griffin25m-vehicle-plugin/` (Slurm job 629288, 7,930 boxes)
- `griffin25m-instance-plugin-drone-side/` (Slurm job 630818, 12,093 boxes)
- `griffin25m-instance-plugin/` (Slurm job 630818, 8,294 boxes)
- `griffin25m-early-plugin/` (Slurm job 630821, 8,971 boxes)

### Expected mAP per evaluation config

All metrics are pooled across the 10 val scenes, within 50 m range, operating point score threshold 0.40, minimum prediction score 0.05.

| Output | IoU unmapped (0.5 / 0.7) | IoU mapped (0.5 / 0.7) | Centre unmapped (4 / 2 / 1 / 0.5 m) | Centre mapped (4 / 2 / 1 / 0.5 m) |
| --- | --- | --- | --- | --- |
| `vehicle · single` | `0.088 / 0.074` (model: `0.175 / 0.149`) | `0.150 / 0.106` | `0.127 / 0.117 / 0.100 / 0.081` (model: `0.255 / 0.234 / 0.200 / 0.163`) | `0.345 / 0.296 / 0.228 / 0.148` |
| `drone · single` | `0.010 / 0.001` (model: `0.020 / 0.002`) | `0.040 / 0.003` | `0.097 / 0.069 / 0.028 / 0.006` (model: `0.193 / 0.138 / 0.055 / 0.011`) | `0.252 / 0.176 / 0.068 / 0.012` |
| `vehicle · fused` (instance) | `0.071 / 0.057` (model: `0.141 / 0.114`) | `0.132 / 0.088` | `0.114 / 0.102 / 0.081 / 0.062` (model: `0.229 / 0.203 / 0.162 / 0.123`) | `0.309 / 0.247 / 0.159 / 0.099` |
| `vehicle · fused` (early) | `0.081 / 0.062` (model: `0.163 / 0.124`) | `0.180 / 0.108` | `0.118 / 0.113 / 0.101 / 0.077` (model: `0.236 / 0.226 / 0.203 / 0.153`) | `0.378 / 0.365 / 0.302 / 0.146` |

## OpenCOOD plugin (`plugins/opencood/`)

The OpenCOOD plugin (`coperceive-opencood-model`) runs an OpenCOOD checkpoint — first model:
`cobevt-lidar-v2xset`, CoBEVT LiDAR intermediate fusion on the V2XSet/OPV2V release layout —
over schema-1 scenes. Unlike Griffin, the checkpoint is **not pinned in the manifest**: pass
it at run time and the worker reads the checkpoint's own `config.yaml` for the architecture,
fusion method, voxel size, anchor range, box order and score threshold.

The plugin registers thirteen LiDAR models (three trained on V2XSet, ten on OPV2V; intermediate
and early fusion). `coperceive model list` prints them with their dataset and fusion, the
[OpenCOOD model page](models/opencood.md#registered-models) says what is and is not verified
for each, and `--model <key>` chooses one (it is required, because there are several):

```bash
coperceive model list
coperceive model run opencood \
  --scenes /path/to/staged-scenes --out /path/to/predictions --run-id opencood-cobevt \
  --model cobevt-lidar-v2xset \
  --option checkpoint=/path/to/cobevt_lidar.zip
```

- The worker runs in the user's own OpenCOOD conda environment (`environment: {conda: opencood}`)
  and imports OpenCOOD from it at runtime: OpenCOOD is a runtime dependency, not vendored.
  **Its licence is the UCLA Academic Software License, not Apache-2.0** (the plugin's own code
  is Apache-2.0); see [the OpenCOOD model page](models/opencood.md#licence).
- `--slurm` stages the checkpoint archive into the job's scratch and rewrites the inner
  `--option checkpoint=…` to the staged copy; the shared path is not read by the compute node.
- Fused rows are attributed to the first vehicle in the scene's agent order (`outputs.agent:
  vehicle`), `source: fused`, category `vehicle`; a frame whose ego has no lidar gives no
  boxes. A run with `--perturb` leaves that same ego untouched, passes each agent's delay to
  OpenCOOD and records `eval_noise: coperceive-fault-spec`
  ([With a fault spec](models/opencood.md#with-a-fault-spec)).
  Options: `checkpoint` (required), `checkpoint_config`/`checkpoint_weights` (when the
  archive is ambiguous; a registered model whose archive holds two models sets them by
  default), `score_threshold`, `device`, `transmit_bits` to measure or quantise the features
  agents transmit ([Measure and quantise transmitted features](models/opencood.md#measure-and-quantise-transmitted-features)),
  and `code_dir`/`code_package` to import the model's
  code from a clone of `coperceive model clone` ([Bring your own model](guides/own-model.md)).
- Fusion is limited to the checkpoint environment's `COM_RANGE` and the checkpoint config's
  `max_cav`; the mapping from schema 1 (inverse ADR 0012 reflection, OpenCOOD `x_to_world`)
  is unit-tested and marked for a cluster check.
- Setup on the cluster (login node, no internet on compute nodes), the archive's unverified
  contents, the read-only `unzip -l`/`unzip -p` checks and the run/eval commands are in
  [the OpenCOOD model page](models/opencood.md). Expected AP is **to be measured**: no
  published number is a claim about this archive's exact epoch/config.

## Perturbations

`coperceive model run ... --perturb latency_frames=2,pose_noise_xy=0.2,seed=7` delays, drops, or jitters every agent except the ego before the frame is sent. Ground truth is unchanged. The spec is stored in `provenance.perturbation` and in `perturbation.json`. The definitions and the order are in [Perturbations](spec/perturbations.md). Faults for one named agent (a fixed pose offset, a time offset, sensor dropout, a LiDAR calibration offset and drift) are written as a JSON object with an `agents` block; that page defines them. `coperceive model perturb-inputs` writes the same inputs for a script that is not a plugin.

A perturbation reaches a model through the frames it is sent. A model whose manifest says that it reads raw files itself (the Griffin models) is refused with `--perturb`; a model whose manifest does not say runs with a warning; and the ego that is left untouched is the model's own where its manifest states the rule (the OpenCOOD models: `--option ego_agent`, else the first vehicle). See [Models and faults](spec/perturbations.md#models-and-faults).

With `--repair NAME` the faulted poses go through a repair method before the frame is sent, for example `--repair bev-grid-search`, Coperceive's own LiDAR grid search. The method's name, version and options are stored in `provenance.repair`, and the pose error before and after the repair in `perturbed/<scene>/repair.json`. A method from an installed package runs inside coperceive, so install only methods you trust. See [Repair methods](spec/repair-plugin.md).

## Live mode (designed, deferred)

Live mode (`coperceive serve --model <plugin>` streaming per-frame matches over SSE and freezing a live session into a stored run) is specified in [the model-plugin spec](spec/model-plugin.md#live-session) and [ADR 0011 decision 4](adr/0011-live-model-plugin.md#4-live-mode-a-session-started-by-post-results-pushed-over-sse) so that batch mode's protocol, cache and provenance fit it without changes. Its server routes and viewer controls are deferred to a later step after batch mode.

## What was checked

- `tests/test_model_spec.py` and `tests/test_model_protocol.py` test manifest validation, key-path errors, entry-point discovery, argv rendering, and the newline-delimited JSON protocol codec.
- `tests/test_model_runner.py` tests the environment allow-list, conda interpreter resolution, timeouts, cancellation, process-group cleanup, and secret redaction across `parent.log`, `plugin.log` and error messages.
- `tests/test_model_batch.py` tests batch runs, `provenance` fields (including `gpu` and the `staging_s` / `conversion_s` / `inference_s` split), partial runs in `metrics.json` and `eval report|compare`, the `known-answer` model at offset `0 m` (exact match, `AP = 1.0`) and `10 m` (all misses), and the scrambled-label check (`scramble_labels=true` collapses `AP` from `1.0` to `0.0`).
- `tests/test_model_cache.py` and `tests/test_model_dependencies.py` test cache hits without starting a child, on-disk checkpoint re-hashing when bytes change, `depends_on` automatic `<run_id>-<model>` runs, `--artifacts`, and `transient_artifacts` exclusion.
- `tests/test_model_check.py`, `tests/test_model_cli.py`, `tests/test_model_slurm.py` and `tests/test_model_end_to_end.py` test all ten conformance rules, CLI exit codes, Slurm script generation (`bash -n`, dependency closure, `rsync` filter), and the full chain from `model run` through `eval run`, `/api/scenes/{id}/predictions`, `eval compare` and `--slurm`.
- On the HPC (NVIDIA A40), `griffin25m-vehicle-plugin` (job 629288) reproduced job 627093's `boxes.parquet` byte-for-byte across all 10 val scenes (7,930 boxes, `+0.000` across all four evaluation configs).
- The OpenCOOD plugin is covered by `tests/test_opencood_convert.py` (inverse ADR 0012 reflection, `x_to_world`, per-CAV batch mapping, both box formats including the `hwl` 7-vector reorder, order-independent corners), `tests/test_opencood_checkpoint.py` (archive hash/extraction/discovery, relative and absolute checkpoint resolution) and `tests/test_opencood_plugin.py` (manifest, no vendored OpenCOOD, `model check` skip without a checkpoint, engine conversion of the injected frame to the ndarray types the real dataset needs, the full `model run` → `eval run` chain against a fake OpenCOOD whose dataset/corner writer transcribe upstream, sbatch with the checkpoint staged into scratch). The real OpenCOOD run, the archive's contents and AP are unverified here.

## Custom pipelines on a cluster (the smoke example)

A cluster without an installed model plugin still needs a way to exercise **plan → submit → watch → history**. `examples/pipelines/smoke/` is a dependency-free pipeline for that: one Python file and its `coperceive-pipeline.json`. It uses only the standard library, requests no GPU, declares a `path` argument (`--split`) and an `int` (`--sleep-seconds`, default 30), then writes:

- `predictions.jsonl` with one valid progress line (no model, so no boxes), and
- `metrics.json` with the `coperceive-pipeline-metrics` schema and version 1.

The contract check passes `--max-frames 3`; the smoke pipeline caps its sleep at one second in that mode. The split file's first non-empty line is reported as the run's scene.

Copy the directory under a code root the server profile already trusts (do not put cluster paths in the repository):

```bash
cp -R examples/pipelines/smoke /path/to/your/code-root/smoke
```

Then in **New evaluation**, choose **Custom pipeline script**, enter the registration path on the cluster, for example:

```text
/path/to/your/code-root/smoke/coperceive-pipeline.json
```

and press **Load**. Fill the smoke split argument with an existing scene/split path inside the profile's data roots, optionally change the sleep, build the plan, and submit it. The generic Checkpoint and Test split fields are not shown for this pipeline: it declares neither role, so they are neither required nor recorded. The pipeline only sleeps and writes the two contract files; replace its body with your model when you have one.
