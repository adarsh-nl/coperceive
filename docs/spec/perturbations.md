# Perturbations

A run can delay, drop, or jitter the messages of every agent except the ego, and it can keep only the first N agents. The ego is the first agent in scene order among the agents the run includes. When no list is passed, that is the first agent in the scene, the same reference agent the dataset index uses. A model whose manifest states an ego rule of its own replaces that default, so that the run and the model always mean the same agent ([Models and faults](#models-and-faults)). Ground truth is not modified. Scoring stays coperceive's own match against the scene annotations.

Version 2 of the spec adds faults for named agents: a fixed pose offset, a time offset, sensor dropout, a LiDAR calibration offset and drift, and leaving the agent out (`drop`). They are described under [Per-agent faults](#per-agent-faults-version-2). A spec that does not use them is a version 1 spec and is read, written and hashed exactly as before.

## Spec

`coperceive model run ... --perturb latency_frames=2,pose_noise_xy=0.2,seed=7`

`--perturb` also takes the spec as one JSON object, which is the only way to write per-agent faults:

```bash
coperceive model run ... --perturb '{"seed": 7, "pose_noise_xy": 0.2, "agents": {"car-2": {"pose_offset_x": 0.5}}}'
```

In that object a key that is left out is off, and `format` and `format_version` are optional. Unknown keys are errors, and so is a key that is written twice in one object.

`coperceive model perturb-inputs --scenes DIR --scene ID --perturb SPEC --out DIR` writes the same inputs for a script that is not a plugin. `perturbation.json` is the spec. `frames.json` lists, per ego pose time, which agents are present, whether their message arrived, the pose time the message was taken from, and the pose that was sent. `ground_truth` in that file is a copy of the scene annotations.

The same object is stored in `run.json` `provenance.perturbation`, in `<run>/perturbation.json`, and under `<run>/perturbed/<scene>/`. A run whose finished scenes were made with another spec, or without one, is refused without `--force`; with `--force`, or when the folder has no finished scene, a run without `--perturb` removes `<run>/perturbation.json`. A `<run>/perturbation.json` beside finished scenes and a `run.json` that names no spec leaves open how those scenes were made, also when no `model run` wrote them (no `provenance`): a run without `--perturb` is refused there without `--force`. A Slurm job cannot remove it, so `--slurm` without `--perturb` is refused while it is there, with `--force` too. A run that goes on from a job's scenes keeps the recorded spec when that is the requested one rounded to six digits, as the job's command line holds it. The predictions panel shows it for the selected run in one line: the flat fields as `key=value`, then the faults of each named agent in words, for example `seed=7; agent car-2: pose offset (x 0.5 m, yaw 10°), lidar dropout 50%`.

## Order

For each frame the generator is `random.Random` seeded by the 8-byte BLAKE2s of `seed|scene_id|time_us`. Draws do not depend on other frames.

1. **Agent dropout.** Each non-ego agent draws one uniform in `[0, 1)` and is removed when the draw is below `agent_dropout`.
2. **`max_agents`.** This count includes the ego. Remaining agents keep scene order, so the ego and the earliest survivors stay.
3. **Latency.** `latency_frames` steps back along that agent's own pose times from the latest pose at or before the query. `latency_ms` keeps the latest pose at or before `query - latency_ms`. If both are set, the earlier of the two is used. No earlier pose removes the agent. The current pose is not reused and nothing is extrapolated.
4. **Packet loss.** Each agent that still has a message draws one uniform and the message is dropped when the draw is below `packet_loss`.
5. **Pose noise.** `pose_noise_xy` is the standard deviation in metres on world x and y. `pose_noise_yaw` is the standard deviation in degrees about world z, applied on the left of the rotation. Each set field consumes Box-Muller draws from `random.Random.random`, not `random.gauss`. A null field draws nothing.

## Per-agent faults (version 2)

The `agents` block is keyed by agent id. Each entry holds the faults of that one agent:

```json
{
  "seed": 7,
  "agents": {
    "car-2": {
      "pose_offset_x": 0.5,
      "pose_offset_yaw": 10,
      "time_offset_ms": 150,
      "sensor_dropout": {"lidar": 0.5},
      "lidar_calibration": {
        "lidar": {"offset": {"x": 0.5}, "drift_per_s": {"x": 1.0, "yaw": 10}}
      }
    }
  }
}
```

Frames follow the scene format and [ADR 0012](../adr/0012-left-handed-sources.md): the world frame is the scene's right-handed world, a pose is `world_from_body`, the body frame is x forward, y left, z up, and a sensor's extrinsic is `body_from_sensor`. A left-handed source was already mirrored when the scene was converted, so a fault is always defined on the converted scene and never in a dataset's own axes. `Rx`, `Ry` and `Rz` are the right-handed rotations of the [geometry conventions](../geometry/conventions.md). Lengths are metres, angles are degrees, times are milliseconds.

| Field | Unit | Accepted | Definition |
| --- | --- | --- | --- |
| `pose_offset_x`, `pose_offset_y`, `pose_offset_z` | m | any finite number | Added to the world x, y and z of the pose that is sent. World axes, not the agent's own axes. The rotation is unchanged. |
| `pose_offset_yaw` | deg | any finite number | The rotation that is sent is `Rz(yaw) · R`: a turn about world z, on the left of the stored rotation `R`. Positive is counter-clockwise seen from world +z. The position is unchanged, so the agent turns in place. |
| `time_offset_ms` | ms | `>= 0` | The agent's pose and sensor data are taken together from its latest recorded sample at or before `query - time_offset_ms`. Nothing is interpolated. No such sample removes the agent from that frame. |
| `sensor_dropout` | fraction, per sensor id | `[0, 1]` | For each frame and each named sensor, one uniform draw `u` in `[0, 1)`. The sensor's image or sweep, and any raw file the model lists for that sensor, is left out of the frame when `u` is below the value. The agent's pose and its other sensors are still sent. |
| `lidar_calibration` | per LiDAR sensor id: `offset` and `drift_per_s`, each with `x`, `y`, `z` (m) and `roll`, `pitch`, `yaw` (deg) | any finite numbers | The sweep is displaced rigidly in the agent's body frame, as if the LiDAR were mounted differently from its recorded extrinsic. See below. |
| `drop` | none | `true` or `false` | `true` leaves the agent out of every frame the spec is applied to (the frames at the ego's pose times; `model run` sends a frame at which the ego has no pose unchanged): no pose and no sensor data, as when agent dropout removes it. It stands alone in its block, because no other fault would have an effect. Agent contribution runs use it ([Agent contribution](../guides/agent-contribution.md)). |

Rules:

- **The ego is never faulted.** The ego is the run's ego as defined at the top of this page: the model's own ego where its manifest states a rule, otherwise the first agent in scene order among the agents the run includes. `ego_agent_id` in `frames.json` records it per scene. A block that names it is an error.
- **Ids must exist.** An agent id that is not in a scene of the run, a sensor id that the agent does not have, and a `lidar_calibration` entry for a sensor that is not a LiDAR are errors. The message names the id and lists the ones the scene has. The whole run is checked before it starts: `coperceive model run` reads every scene it is about to run and refuses the spec before a model starts or anything is written, and with `--slurm` before a job script is written. Agent ids differ between scenes in some datasets, so a spec with an `agents` block is for the scenes that contain those agents; select them with `--scene-ids`.
- **Zero is off.** A value of zero is the same as leaving the field out, and it is recorded that way. A block with nothing left is dropped, and a spec with no block left is a version 1 spec.
- **Steps 1 to 5 run first, exactly as they would without the block.** Adding a per-agent fault never changes which agents drop out, which messages are lost, or what noise is drawn.
- **`drop` is decided after steps 1 to 5.** The dropped agent still makes its step 5 draws, so leaving it out never changes another agent's draws; then it is absent from the frame.
- **Then, for any other agent with a block:** the time offset picks the sample; the noise of step 5 and then the fixed offsets are applied to that sample's pose; sensor dropout and the LiDAR calibration are applied to that sample's sensor data.

### Pose offset: worked example

An agent is at world `(10, 5, 0.5)` and heads along world +y (yaw 90°). With `"pose_offset_x": 1.0, "pose_offset_z": -0.25` the pose that is sent has position `(11, 5, 0.25)` and the same rotation. A point 2 m ahead of the agent (body `(2, 0, 0)`) is truly at world `(10, 7, 0.5)`; placed with the faulted pose it lands at `(11, 7, 0.25)`. It moved by exactly `(1, 0, -0.25)` in world axes. It did not move along the agent's forward axis, which would have given `(10, 8, 0.5)`.

### Yaw offset: worked example

The stored rotation is `R = Rz(30°) · Ry(5°) · Rx(3°)` (yaw 30°, pitch 5°, roll 3°). With `"pose_offset_yaw": 10` the rotation that is sent is `Rz(10°) · R = Rz(40°) · Ry(5°) · Rx(3°)`: yaw 40°, the same pitch and roll. The other order, `R · Rz(10°)`, turns about the agent's own tilted z axis and is a different rotation; it is not what this field does. For an agent with no rotation, `"pose_offset_yaw": 90` turns body +x onto world +y.

### Time offset: worked example

An agent has samples at 0, 100, 200 and 300 ms. For the frame at 300 ms:

- `"time_offset_ms": 150` selects the sample at 100 ms, the latest one at or before 150 ms. Its pose and its sensor data from 100 ms are sent.
- `"time_offset_ms": 100` selects the sample at 200 ms. `"time_offset_ms": 50` also selects 200 ms, the latest one at or before 250 ms.
- With `latency_frames=1` set as well, latency alone gives 200 ms and the offset of 150 gives 100 ms. The earlier one is used: 100 ms.

For the frame at 100 ms, `"time_offset_ms": 150` finds no sample at or before -50 ms, so the agent is absent from that frame. The offset is rounded to whole microseconds.

### Sensor dropout: worked example

`"sensor_dropout": {"lidar": 1}` on agent `car-2` leaves the `lidar` sweep of `car-2` out of every frame. The pose of `car-2` and its cameras are still sent, and every other agent is unchanged. With `0.5` each frame draws once for that sensor and the sweep is left out when the draw is below 0.5.

### LiDAR calibration offset and drift

Let `E` be the sensor's `body_from_sensor` and `p` a stored point of the sweep in the sensor frame. For six values `x, y, z, roll, pitch, yaw`, the displacement is

`D = T(x, y, z) · Rz(yaw) · Ry(pitch) · Rx(roll)`

so roll about body x is applied first, then pitch about body y, then yaw about body z, then the translation. The point that is sent is

`p' = E⁻¹ · D · E · p`

A model that applies the recorded extrinsic `E` therefore sees the point at `D · (E · p)` in the body frame instead of `E · p`. This is what happens when the LiDAR is really mounted at `D⁻¹ · E` while everything downstream still uses `E`. Positive `x` moves every point of the sweep forward in the body frame; positive `yaw` turns the sweep counter-clockwise seen from body +z.

The six values at a sweep are `offset + drift_per_s × s`, value by value, where `s` is the time in seconds from the agent's first pose in the scene to the capture time of the sweep that is sent. A delayed sweep carries the calibration of its own capture time. "Drift" is this linear growth. It is not a random walk, it draws nothing, and the rotation is built once from the six values, not accumulated frame by frame.

Worked example, offset. The LiDAR is mounted 1.5 m up with no rotation, so `E = T(0, 0, 1.5)`. A stored point `(8, -2, 0.25)` is at body `(8, -2, 1.75)`.

- `"offset": {"x": 0.5}` displaces it to body `(8.5, -2, 1.75)`; the point that is sent is `(8.5, -2, 0.25)`.
- `"offset": {"yaw": 90}` turns it to body `(2, 8, 1.75)`; the point that is sent is `(2, 8, 0.25)`.
- Rotation order: with `E` the identity and `"offset": {"roll": 90, "yaw": 90}`, the point `(0, 1, 0)` goes to `(0, 0, 1)` (roll first, then yaw). Yaw first would give `(-1, 0, 0)`.

Worked example, drift. `"offset": {"x": 0.5}, "drift_per_s": {"x": 1.0, "yaw": 10}`, the agent's first pose is at 0 ms. A sweep captured at 0 ms is displaced by `x = 0.5` m. A sweep captured at 200 ms has `s = 0.2`, so `x = 0.5 + 1.0 × 0.2 = 0.7` m and `yaw = 10 × 0.2 = 2°`.

The transform is evaluated in 64-bit floats as a rotation matrix and a translation, and each coordinate is rounded once to the 32-bit float of the sweep. Intensity is copied. Only the copy that is sent to the model is rewritten; the scene's own files are never changed.

### Random streams

The version 1 fields share one generator per frame, in the order above. Each version 2 fault that draws has its own generator per frame, agent and sensor: `random.Random` seeded by the 8-byte BLAKE2s digest, read as a big-endian integer, of the compact JSON array `[seed, scene_id, time_us, "sensor_dropout", agent_id, sensor_id]`. The array is written without spaces, the two numbers as plain integers and the ids as JSON strings exactly as Python's `json.dumps` writes them with `ensure_ascii`: a double quote and a backslash get a backslash in front, a control character is a short escape such as `\n` or `\u00XX`, and a character outside ASCII is a `\uXXXX` escape with lower-case hexadecimal digits (two of them, a surrogate pair, above U+FFFF). For seed 7, scene `faults`, time 300000, agent `car` and sensor `lidar` the hashed text is `[7,"faults",300000,"sensor_dropout","car","lidar"]`. A new fault, a new agent block or a new sensor entry therefore never changes a draw of an existing one. Sensor dropout is the only version 2 fault that draws.

### What is recorded

- A spec without per-agent faults is recorded as the flat object of the eight version 1 fields, with no `format` key. Its `key=value` text, its run ids and its cache keys are unchanged.
- A spec with per-agent faults is recorded with `"format": "coperceive-fault-spec"`, `"format_version": 2`, the eight fields and `agents`. The schema is [fault-spec.schema.json](fault-spec.schema.json).
- `frames.json` has `format_version` 2 for such a spec. An agent entry then carries `sensor_faults` for the sensors its block names: `sensor_id`, `dropped`, and for a LiDAR calibration the six values that were applied to that sweep.

### Canonical text

Every spec has one canonical text, produced only by coperceive's Python code. It is what a job script passes to `--perturb` and what a sweep cell's run id is derived from.

- Version 1: the `key=value` text, for example `latency_frames=2,pose_noise_xy=0.2,seed=7`.
- Version 2: one line of compact JSON. Keys are sorted at every level, the separators are `,` and `:` with no spaces, off fields are left out, and strings are JSON strings in ASCII: a character outside printable ASCII is written as a JSON escape (`\uXXXX`, or a short form such as `\n`), and a double quote and a backslash are written with a backslash in front. Whole-number fields (`seed`, `latency_frames`, `max_agents`, `format_version`) are written as integers and every other number as a float (`1.0`, never `1`, and `0.0`, never `-0.0`). The text starts with `{`.

Agent and sensor ids are free text, so the version 2 text can contain spaces, quotes, `$`, backticks and backslashes. Pass it as one argument and quote it as a whole for a shell. Other programs should pass the text through unchanged and never rebuild it, because another language formats numbers differently and the text would no longer be the canonical one.

### Limits

- A fault changes a model's output only when the model reads the poses and sensor data of the frame it is sent. A model that reads raw files itself is refused ([Models and faults](#models-and-faults)).
- The refusal is all or nothing. A model that declares that it reads only some inputs of a frame (for example poses but no points) is accepted with any spec, and a fault on an input it does not read has no effect on it.
- Calibration faults are for LiDAR sweeps. Camera extrinsics are sent once per scene and are not faulted.
- A time offset selects recorded samples. It cannot express a shift smaller than the agent's sample spacing.
- A robustness sweep varies the version 1 fields and, in an `agents` block of the sweep definition, the number fields of a named agent's block; `drop` is not a sweep axis ([Axes over one agent's faults](../robustness.md#axes-over-one-agents-faults)).
- A run made with a 0.1 release on a scene whose first agent is a roadside unit, with an OpenCOOD model, applied its spec around the roadside unit: the model's own ego vehicle was perturbed. `ego_agent_id` in that run's `frames.json` shows it. Run it again to get the faults on the cooperating agents.
- A run that needs another model's output first (`depends_on`) starts that model without the fault spec.
- `coperceive eval failures --latency-run` accepts a run as a latency run when its spec sets `latency_frames` or `latency_ms`, or a `time_offset_ms` above 0 for a named agent.

## Models and faults

The parent applies every fault to the frame it sends, so a fault reaches a model only through what the model reads from its frames. A plugin's manifest says what that is, with the key `inputs.frame_inputs` ([model plugin spec](model-plugin.md#frame-inputs-and-faults)):

- **A model that reads frame inputs** (the OpenCOOD models read the poses and the LiDAR sweeps) runs with a spec. It is also told what was applied: the ego the faults were applied around, and for every frame how old each agent's data is.
- **A model that reads raw files itself** (the Griffin models answer from the staged raw files) is refused. `coperceive model run --perturb`, with or without `--slurm`, and `coperceive robustness sweep` stop before a scene is read, a model is started or a job script is written. The message names the model and says what to do: run it without a perturbation (no `--perturb`, no robustness sweep), or choose a model that reads frame inputs. `coperceive model inspect <plugin>` shows `frame_inputs` for every model.
- **A model whose manifest does not say** runs as it did before, and the command prints one line on stderr that starts with `warning:` and names the missing key. Whether the spec changed anything is then for you to check.

**One ego.** A manifest can also state the model's ego rule (`inputs.ego`). The OpenCOOD models use the agent named by `--option ego_agent`, else the first vehicle of the run in scene order. A run with a spec uses that same rule, per scene, so on a scene whose first agent is a roadside unit the ego is the first vehicle and the roadside unit is a cooperating agent that can be delayed, dropped, jittered or named in `agents`. The run is refused before it starts when a scene has no ego for the model (no vehicle among the run's agents, or an `ego_agent` that is not one of them); the message names the scene. The plugin checks the same thing from its side and refuses a scene whose ego differs from the one it is told.

**In an OpenCOOD run** the faulted poses and sweeps go through the plugin's usual conversion to OpenCOOD's left-handed frame, where a scene `+y` offset is `-y` and a `+yaw` offset is `-yaw`. Each agent's applied delay is passed to OpenCOOD's own per-agent delay input in whole steps of 100 ms, and the run records `eval_noise: "coperceive-fault-spec"` in place of `"none"`. [The OpenCOOD model page](../models/opencood.md#with-a-fault-spec) has the details and what is not emulated.

## What published work measures

These are the axes cooperative-perception papers report, not their code or their configs:

- Xu et al., "OPV2V: An Open Benchmark Dataset and Fusion Pipeline for Perception with Vehicle-to-Vehicle Communication", ICRA 2022. Localization noise and communication delay.
- Xu et al., "V2X-ViT: Vehicle-to-Everything Cooperative Perception with Vision Transformer", ECCV 2022. Time delay and localization error.
- Yu et al., "DAIR-V2X: A Large-Scale Dataset for Vehicle-Infrastructure Cooperative 3D Object Detection", CVPR 2022. Temporal offset between vehicle and infrastructure.
- Hu et al., "Where2comm: Communication-Efficient Collaborative Perception via Spatial Confidence Maps", NeurIPS 2022. How many agents' messages are worth sending.

coperceive does not reuse those implementations. The definitions above are the ones the tests check.

## Sweeps

`coperceive robustness sweep` crosses a grid of these fields with a list of seeds, runs one
`model run --perturb` per cell, evaluates every cell and writes `sweep.json` with the mAP
per cell, the mean and standard deviation over seeds and the mAP-versus-value chart data.
The sweep definition, the `sweep.json` contract and the Slurm emitter are documented in
[Robustness sweeps](../robustness.md); the output data schema is
[robustness-sweep.schema.json](robustness-sweep.schema.json).
