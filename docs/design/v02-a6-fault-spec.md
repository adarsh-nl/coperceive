# v0.2 A6: fault injection at the data loader

Design note for item A6 of v0.2: one fault spec that applies in coperceive's own pipeline and in OpenCOOD runs through the plugin boundary, seeded, deterministic and recorded with the run. The decision record is [ADR 0026](../adr/0026-fault-spec-v2.md); the user-facing definitions are in [Perturbations](../spec/perturbations.md). This note says what existed, what is built in which part, and how it will be verified.

## 1. What exists (release 0.1.x)

- `coperceive/robustness/spec.py`: `PerturbationSpec`, a frozen flat object of eight fields (`seed`, `latency_frames`, `latency_ms`, `packet_loss`, `pose_noise_xy`, `pose_noise_yaw`, `max_agents`, `agent_dropout`) with no version. `to_json()` is the recorded object; `canonical()` is the `key=value` text.
- `coperceive/robustness/apply.py`: `decide(scene, time_us, spec, ego)` returns, per agent, whether it is present, whether its message arrived, the sample time it is read at and the pose that is sent. One generator per frame, seeded from `seed|scene_id|time_us`; draws in a fixed order (dropout, packet loss, noise).
- `coperceive/models/inputs.py` `build_frame`: the parent builds each `frame` message from those decisions. Poses, images and LiDAR sweeps of a non-ego agent come from the decided sample, or are left out. The fault is applied to model inputs only: never to predictions, ground truth or stored scene files.
- Recording: `run.json` `provenance.perturbation`, `<run>/perturbation.json`, `<run>/perturbed/<scene>/frames.json`, the per-scene cache key, the generated job script (`--perturb <canonical text>`), the repro card, and each cell of `sweep.json`. A sweep cell's run id is a digest that includes the canonical text.
- The OpenCOOD plugin builds its per-agent batch from the frame's poses and sweeps, so the existing faults already change what an OpenCOOD model sees, with no modified copy of OpenCOOD. The Griffin plugin answers from an index it builds from the raw files and does not read the frame.

Gaps against A6: no way to name an agent; no fixed (non-random) pose error and no z; no sensor dropout; no calibration fault; no version; the delay is not told to the plugin; the parent and the OpenCOOD plugin can pick different egos; a fault on a model that ignores the frame is accepted silently; `pose_noise_yaw` had no value test.

## 2. The spec

One spec, extended. A spec without an `agents` block is version 1 and nothing about it changes. A spec with one is version 2:

```json
{
  "format": "coperceive-fault-spec",
  "format_version": 2,
  "seed": 7,
  "latency_frames": null, "latency_ms": null, "packet_loss": null,
  "pose_noise_xy": 0.2, "pose_noise_yaw": null, "max_agents": null, "agent_dropout": null,
  "agents": {
    "car-2": {
      "pose_offset_x": 0.5,
      "pose_offset_yaw": 10.0,
      "time_offset_ms": 150.0,
      "sensor_dropout": {"lidar": 0.5},
      "lidar_calibration": {"lidar": {"offset": {"x": 0.5}, "drift_per_s": {"yaw": 10.0}}}
    }
  }
}
```

Schema: `docs/spec/fault-spec.schema.json` (checked in tests with the repository's own small schema checker, which gained `dependentRequired` and `minProperties`; no new dependency).

Rules:

- The version is written only when `agents` is non-empty. Zero values are dropped, empty blocks are dropped, so a spec without effect per agent is a version 1 spec with the version 1 text and hash. A version 2 spec stores its five number fields as floats without a negative zero, so equal specs have one recorded object and one text; a version 1 spec keeps the values it was given.
- The ego is immune. A block naming the ego, an unknown agent, an unknown sensor or a non-LiDAR sensor under `lidar_calibration` is an error that names the id and lists the scene's ids. The check runs in `decide`, so every path (model run, sweep, `perturb-inputs`) has it. A model run also checks every scene it is about to run before a model starts or anything is written, and the job-script planner checks every selected scene before a script is written, so a wrong id does not fail a job on the compute node or leave a run half done.
- Input is more lenient than the recorded form: `--perturb '{...}'` may leave keys out and may omit `format`. A `format_version` above 2 is refused with advice to update. A key written twice in one JSON object is refused in both versions (before, the last one won silently).

### Canonical text and quoting (for the Slurm part)

`PerturbationSpec.canonical()` is the only producer.

- Version 1: `key=value,...` as before.
- Version 2: `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)` over the object with null fields removed, integer fields as `int`, every other number as `float` (never `-0.0`). One line, printable ASCII only, starts with `{"`, so it never starts with `-`.
- It can contain `"`, `'`, `$`, backticks, `\`, spaces, `!`, `#`, `*`, `;` and `&` (ids are free text). It must travel as one argv element, quoted as a whole with `shlex.quote`, never interpolated inside double quotes and never rebuilt outside Python.
- `load_perturbation(canonical)` returns an equal spec (tested with such ids through `shlex.quote` and `shlex.split`).
- Its length grows with the number of agent blocks; no limit is enforced.

## 3. Definitions

World is the scene's right-handed world frame; a pose is `world_from_body`; body is x forward, y left, z up; a sensor has `body_from_sensor` (scene format, ADR 0012: mirrored sources are already right-handed in a scene). Rotations are `SE3.from_rpy_deg`: `R = Rz(yaw) · Ry(pitch) · Rx(roll)`, degrees.

| Fault | Definition | Draws |
| --- | --- | --- |
| `pose_offset_x/y/z` (m) | `t' = t + (x, y, z)` on world axes | none |
| `pose_offset_yaw` (deg) | `R' = Rz(yaw) · R`, counter-clockwise from world +z, position kept | none |
| `time_offset_ms` (ms, `>= 0`) | sample = latest recorded at or before `query - offset`; with latency set too, the earliest candidate; none means absent | none |
| `sensor_dropout` (per sensor id, `[0, 1]`) | per frame one uniform `u`; data left out when `u < p`; pose still sent | own stream per (agent, sensor) |
| `lidar_calibration` (per LiDAR id) | six values `v = offset + drift_per_s · s`, `s` seconds from the agent's first pose to the sweep's capture time; `D = T(x, y, z) · Rz(yaw) · Ry(pitch) · Rx(roll)`; sent point `p' = E⁻¹ · D · E · p` with `E = body_from_sensor` | none |

Order for a version 2 spec: the five version 1 steps are evaluated first, as if `agents` were absent (including the noise draws of an agent that the time offset later removes). Then per agent with a block: time offset, noise added to the selected sample's pose, fixed offsets, sensor dropout, calibration. This is what keeps version 1 draws stable under any `agents` block.

Decisions inside the definitions:

- **World axes for offsets**, like the existing noise. Body-frame offsets would be new fields.
- **Time offset is a per-agent delay to an earlier recorded sample.** It reuses the latency rule (no interpolation, no extrapolation). A sub-sample clock offset would need pose interpolation and has no sensor data to pair with.
- **Calibration direction is "apparent displacement in the body frame"**: positive `x` moves the points forward. The equivalent physical statement is that the LiDAR is mounted at `D⁻¹ · E`.
- **Drift is linear in the six values**, measured from the agent's first pose in the scene. It is deterministic.
- **Sweep rewrite arithmetic** is fixed (64-bit matrix form, coordinates summed left to right, one rounding to 32-bit) so the test can require equal bytes.
- **No z noise field** in this part: the listed faults are the fixed offsets; a `pose_noise_z` would be one more seeded field on its own stream.

## 4. The three parts

| Part | Content |
| --- | --- |
| a6a (done) | Spec version 2, schema, definitions, `decide`, `build_frame`, the LiDAR sweep rewrite, derived random streams, `frames.json` version 2, the version 1 golden test, docs, ADR 0026. Parent side only. |
| a6b (done, section 5) | Plugin boundary: a `faults` object in `configure` and `frame` (the ego, and the applied delay per agent), the manifest keys `inputs.frame_inputs` and `inputs.ego`, the refusal of a fault on a model that reads nothing from its frames (Griffin) and the warning for a manifest that does not say, one ego rule shared by the parent and the OpenCOOD plugin, the plugin's delay field and its `eval_noise` report, the viewer's summary of a nested spec. The real verification of section 7 follows it. |
| a6c (done, section 8) | Sweep axes for the per-agent fields and `sweep.json` version 2 with its schema, the check of every scene before the first cell, the latency check of `eval failures` for per-agent time offsets, Slurm argv tests for the version 2 text in both sweep forms, the rule of the capsule's fault text, and a test that a repeat of a faulted run gives the same boxes. The per-agent fields as axes of a grid of experiments are part a5b of item A5 (`coperceive experiment grid`), through each cell's experiment fault spec. |
| a3e (done) | The parity fixture row for the experiment builder: the plan parity case `experiment_fault_v2`, which came with the experiment builder's part a3e. |

a6a changes nothing for a version 1 spec. The command line needs no parser change to accept version 2 (`--perturb` already reads a JSON object). The two `--perturb` help texts now name the JSON form, and the CLI reference is regenerated for them.

## 5. Plugin contract (a6b, as built)

The normative text is in the [model plugin spec](../spec/model-plugin.md#frame-inputs-and-faults); the user-facing rule is in [Perturbations](../spec/perturbations.md#models-and-faults). What was built, and what was decided on the way:

- **Manifest, `inputs.frame_inputs`.** A list out of `poses`, `points`, `images`. The Griffin manifest declares `[]`, the OpenCOOD manifest `[poses, points]`. The fake plugins of the tests declare nothing, which keeps every existing perturbation test on the "does not say" path.
- **Refusal and warning.** A fault on a model that declares `[]` is refused by `model run` (before a scene is read), by the job-script planner and by `robustness sweep` (before the first cell), with one message. A manifest without the key gets one `warning:` line on stderr from the command; the library function that runs a batch prints nothing. Decision: the check is all or nothing. Matching each kind of fault against the declared list (a calibration fault needs `points`, and so on) was left out: it needs the scene to know a sensor's modality, and the empty list is the case that exists today.
- **Messages.** `configure.faults = {format_version, ego_agent_id}` and `frame.faults = {format_version, agents: {<id>: {delay_us}}}`, both only for a faulted run of a model with a non-empty `frame_inputs`. `agents` lists every agent whose pose is in the frame, zeros included, so a child never has to guess whether a missing entry means "not delayed". A frame without the key is encoded exactly as before; a test holds the bytes. The spec itself is not sent to the child: the parent applies every fault (ADR 0026), and a child that had the spec could apply it a second time.
- **One ego, `inputs.ego`.** `{option, first_of_type}`. The parent works the ego out with that rule in one function, used by the run, by the up-front check of every scene and by the job-script planner. Without the key the ego is the first agent of the run, as before, so plugins without an ego of their own see no change. A scene without an ego for the model is refused before the run starts. The OpenCOOD worker compares `configure.faults.ego_agent_id` with its own choice and refuses the scene when they differ.
- **OpenCOOD delay.** The worker turns `delay_us` into OpenCOOD's per-CAV `time_delay`, which counts whole data frames of 100 ms; a remainder is dropped (floor), because the field only ever holds whole frames. The unit was read in an OpenCOOD installation at the commit the zoo design note names, and nothing was copied. The spatial correction stays the identity: emulating delayed-ego geometry would be a second fault model, and the models that read it are not in the shipped set. The plugin's batch builder takes the delays by agent id (a new argument, `time_delays`) and writes each one into that agent's CAV, so the mapping does not depend on the order in which the CAVs are built; without the argument every delay is 0, as before. The two modules this touches were made clean under the strict type check in the same change (annotations and casts only), because the pre-push check runs it on every changed file.
- **OpenCOOD noise report.** The zoo design's option B keys are kept: `eval_noise` and `trained_with_noise`. A faulted run reports `eval_noise: "coperceive-fault-spec"` (the spec's format name) in place of `"none"`; the spec is beside it in `provenance.perturbation`. The manifest's `zoo.eval_noise` stays `none`: it describes the plugin, not a run. The value names the spec's format for both versions, although a version 1 spec is recorded without a `format` key. The viewer's training-noise line keeps its option B wording for `none` and gets a second lead for a faulted run, "fault spec applied (trained with delay + location noise)", so the information that a checkpoint was trained with noise does not disappear when a fault spec is applied. A run that starts no child (every scene answered from the cache) restores `eval_noise` from the stored run only when that run recorded the same fault spec; otherwise the key is left out, never guessed.
- **Signs.** A faulted pose goes through the unchanged `carla_pose_from_schema`. The worked example (a CAV at `(10, 5, 0)`, `pose_offset_y: 2`, `pose_offset_yaw: 10`, OpenCOOD pose `[10, -7, 0, 0, -10, 0]`) is in the docstring of the plugin's `opencood_faults` module and on the OpenCOOD model page, and `tests/test_opencood_faults.py` pins it through `carla_pose_from_schema`, `x1_to_x2` and `build_base_data`. A second example there pins the order of rotations: a CAV stored with yaw 30° and pitch 20° gets `pose_offset_yaw: 10` and arrives as `[10, -5, 0, 0, -40, -20]`, with no roll, which the other order of the two rotations would not give.
- **Viewer.** The predictions panel's summary moved into its own module and reads `agents` as words. A version 1 object gives the text it always gave.

## 6. Risks

1. **Ego mismatch (fixed in a6b).** On a scene whose first agent is a roadside unit, the parent's fault ego was the roadside unit while the OpenCOOD plugin's ego is the first vehicle, so faults landed on the plugin's ego. Both now use the manifest's rule, and a test runs such a scene. A run recorded by an earlier release keeps what it recorded.
2. **Faults that do not reach a model (fixed in a6b).** A Griffin run with `--perturb` recorded a spec and produced clean detections. It is refused now. A third-party manifest that does not declare its frame inputs still runs, with a warning.
3. **Nested object in flat readers.** The predictions panel now reads a version 2 spec as words (a6b). `eval failures --latency-run` takes a per-agent time offset as a delay (a6c).
4. **Platform float differences.** Pose noise uses `log` and `cos`; the golden digests therefore hash only uniform-draw documents, and noise is pinned by re-derivation.
5. **Per-scene agent ids.** A per-agent spec cannot run over a scene without that agent. The run, or the job script, is refused before it starts; the message says which scene and which ids it has, and the user selects the scenes that have the agent.
6. **Sweep rewrite cost.** One pass over each faulted sweep per frame in the parent (NumPy, already a dependency).
7. **Not a paper protocol.** These faults are coperceive's own definitions. Numbers under them are not comparable with a paper's noisy-setting numbers.

## 7. Verification

- Unit level (a6a): each fault against its definition on synthetic data, determinism, stream independence, the sensor dropout stream rebuilt from its written definition and pinned by a recorded pattern, schema positive and negative cases, round trip of the canonical text, and the version 1 golden file, which passes on the code before the change.
- Unit level (a6b): the bytes of a frame without faults; the two `faults` objects; the manifest keys; the refusal, the warning and the ego rule through whole runs with the tests' fake plugin on a scene that lists a roadside unit first (three of them in a test file that imports nothing new, so that it also runs against the release before this part and fails there); the same rule in the job-script planner; the OpenCOOD worker's ego check, delay field, noise report and signs; and one faulted run through the fake OpenCOOD package, where the stand-in dataset fails a frame whose delay is not the stated one.
- Real verification (after a6b, **unverified until then**): one evaluation of a registered OpenCOOD LiDAR checkpoint that was trained without noise, on a small prepared scene split, on one GPU, once clean and once with a pose fault on the cooperating agents (for example `pose_noise_xy=0.4,pose_noise_yaw=0.4,seed=0`, and one fixed per-agent offset). Expected direction: average precision of the faulted run is not above the clean run, and the drop is larger at IoU 0.7 than at 0.5. In the same jobs: the ego's pose in the faulted frames equals the clean one; a repeat of the faulted run gives the same boxes. The numbers are reported as measured, with command, date, job id and hardware in general terms, and no claim beyond them.
- Unit level (a6c): the grid of an `agents` block, its order and its refusals; `sweep.json` version 2 against its schema, and a version 1 document that names an agent refused; the check of every scene before the first cell and before the first script; both Slurm forms with an agent id that has both quotes, `$`, a command substitution, backticks, spaces, a `-` after a space and letters outside ASCII, each script run by a real bash with stand-in programs, the run checked for exactly that spec; the rule of `job.perturbation` (every text it took before, every escape canonical JSON writes, a path straight after an escape, escapes canonical JSON never writes, a property test over short ids without `/`, `~`, `@` or a backslash, and the bound of 2048 characters counted on the text with its escapes); a job spec, a capsule that passes `repro check` and a rerun that writes the same script for such an id; a text over the bound without a job spec; and the same faulted sweep run twice without the cache, with equal box files, frames and `sweep.json`.
- Real verification (a6c, ran on 2026-12-25 and 2026-12-26; the results are in the a6c pull request): in a CPU job, a 2-cell sweep over one cooperating agent's `pose_offset_x` on two prepared scenes, emitted in both Slurm forms, with the `--perturb` text of each form compared word for word, and a capsule of a run whose agent id holds a quote checked with `repro check`; then one GPU job array (the 2 cells on one zoo model) and a repeat of the faulted cell, with the sha256 of each scene's box file compared.

## 8. a6c as built

What was decided, in words (the user pages are [Robustness sweeps](../robustness.md#axes-over-one-agents-faults), the sweep schema and [Repro card](../spec/repro-card.md#what-a-capsule-must-never-contain)):

- **An axis is one value list in an `agents` block** with the shape of the spec's own block: `agents: {car-2: {pose_offset_x: [0, 0.5], sensor_dropout: {lidar: [0, 0.5]}, lidar_calibration: {lidar: {offset: {yaw: [0, 1]}}}}}`. The number fields are axes; `drop` is not, because an axis is a list of numbers and `agent_dropout`, `max_agents` and the contribution runs already cover leaving an agent out. A dotted name (`car-2.pose_offset_x`) was not used, because an id may hold a dot.
- **Order.** The version 1 axes first, then by agent id, field (the order of the spec's block), sensor id, calibration part (`offset`, `drift_per_s`) and axis (`x, y, z, roll, pitch, yaw`). The YAML order does not matter. A cell's values are keyed by the field for a version 1 axis and by the JSON list `[agent, *path]` for a per-agent one, which no field name can be.
- **Zero is no fault.** A cell whose per-agent values are all 0 is a version 1 spec, with its version 1 text and run id: the spec's own rule, unchanged. Run ids of cells with a per-agent fault hash the version 2 text, as every cell's id hashes its canonical text.
- **Ids are text.** YAML reads `641:` as a number; such a key is refused with the advice to quote it, never turned into text, because YAML has already changed some keys (`0641:` is the octal number 417, `on:` is true), so the text of the value would be another id. For the same reason the refusal says what kind of value YAML made of the key, not the value itself.
- **`sweep.json` version 2 only for a grid with a per-agent axis.** Options were (i) keep version 1 and add optional keys, as `preset`, `repair` and `slurm_array` were added, or (ii) version 2 when a per-agent axis is present. Chosen (ii): those keys were new top-level facts, while a per-agent axis changes what existing fields mean (an axis `name` is no longer a key of `cells[].spec`, and `canonical` can be JSON), so a version 1 reader would read it wrongly instead of refusing it. It is the fault spec's own rule: the version is raised only when the new feature is used, and every other document is written byte for byte as before. The schema refuses a version 1 document that names an agent.
- **Every scene is checked before the first cell.** A cell whose per-agent values are all 0 has no block, so a wrong id would otherwise be found only by the first cell with a value. The sweep checks the agent and sensor ids of every per-agent axis, whatever its values (also an axis whose only value is 0), against every selected scene before it runs anything or writes a script, and the per-cell Slurm form now plans every cell before it writes a file (the array form already did).
- **The capsule's fault field: the rule is widened, the field stays text.** Options were (a) allow in `job.perturbation` exactly the escapes canonical JSON writes, on top of the rule for free text, or (b) store the job's fault as a structured object. Chosen (a): the job spec records what the script was rendered from, and the script carries the text; the rerun already reads the text and refuses one that reads back as another spec; an id stays inside a string, where the leak scan looks for paths (it does not look at object keys); and a second form of the same fault in the job block would need its own size rule and a rule for which of the two a rerun uses. Every text the field took before still fits and the bound stays 2048 characters, so `schema_version` stays 2 and every capsule keeps its bytes and ids. An id that looks like a path, an account or an address with a port still does not fit, as for every free text of a capsule. Because the rule reads the text as written, it counts each escape as the character it stands for, which is never an ASCII letter or digit: a path straight after an escape (`\u00e9/data`) is refused as after a space, and a `\u` escape that canonical JSON never writes (of a printable ASCII character, or with upper-case hex digits) is refused, so a hand-edited capsule cannot hide a `/` or an `@` that way.
- **`eval failures --latency-run`** takes a run as a latency run when a named agent's `time_offset_ms` is above 0, as well as for `latency_frames` and `latency_ms`.
- **Not in this part:** the parity fixture row of the experiment builder: it came with part a3e (the plan parity case `experiment_fault_v2`, section 4).
