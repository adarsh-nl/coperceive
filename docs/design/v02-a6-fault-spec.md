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
| a6a (this part) | Spec version 2, schema, definitions, `decide`, `build_frame`, the LiDAR sweep rewrite, derived random streams, `frames.json` version 2, the version 1 golden test, docs, ADR 0026. Parent side only. |
| a6b | Plugin boundary: an optional fault block in the `frame` message (applied delay per agent), the OpenCOOD plugin sets its delay field and reports the applied faults instead of "none", one ego rule (the parent adopts the plugin's rule, the plugin refuses a mismatch), a manifest declaration of what a model reads from the frame and a refusal of `--perturb` for a model that reads nothing (Griffin), the viewer's summary of a nested spec. Then the real verification. |
| a6c | Sweep axes and `sweep.json` schema for the new fields, the latency check of `eval failures` for per-agent time offsets, Slurm argv tests for the version 2 text, the capsule's fault field and the parity fixture row for the experiment builder. |

a6a changes nothing for a version 1 spec. The command line needs no parser change to accept version 2 (`--perturb` already reads a JSON object). The two `--perturb` help texts now name the JSON form, and the CLI reference is regenerated for them.

## 5. Plugin contract planned for a6b

- `frame` gains an optional `faults` object: per agent `delay_us` (query time minus the sample time that was sent) and the spec's version. It is sent only to a model whose manifest declares that it reads frame inputs, so a third-party child that rejects unknown keys is not broken.
- Manifest: `inputs.frame_inputs`, a list out of `poses`, `points`, `images`. An empty list means the model reads raw files itself; a fault on such a model is refused before any child starts. A manifest without the key keeps running, with one warning that names the key.
- Ego: the manifest states its ego rule (for OpenCOOD: the `ego_agent` option, else the first vehicle); the parent uses that rule for the fault ego and sends its choice in `configure`; the plugin refuses a different ego.
- OpenCOOD mapping: the plugin converts `delay_us` to OpenCOOD's delay field and reports the fault spec in place of "noise-free". A schema-frame `+y` and `+yaw` arrive as `-y` and `-yaw` in OpenCOOD's left-handed pose; a test pins that sign through the plugin's own conversion functions. No OpenCOOD source is copied.

## 6. Risks

1. **Ego mismatch (existing).** On a scene whose first agent is a roadside unit, the parent's fault ego is the roadside unit while the OpenCOOD plugin's ego is the first vehicle, so today's faults land on the plugin's ego. Fixed in a6b; the real verification waits for it.
2. **Faults that do not reach a model (existing).** A Griffin run with `--perturb` records a spec and produces clean detections. Stated in the perturbations page now; refused in a6b.
3. **Nested object in flat readers.** The predictions panel prints a version 2 `agents` value as text, and `eval failures --latency-run` does not see a per-agent time offset. Both only for version 2 specs; a6b and a6c.
4. **Platform float differences.** Pose noise uses `log` and `cos`; the golden digests therefore hash only uniform-draw documents, and noise is pinned by re-derivation.
5. **Per-scene agent ids.** A per-agent spec cannot run over a scene without that agent. The run, or the job script, is refused before it starts; the message says which scene and which ids it has, and the user selects the scenes that have the agent.
6. **Sweep rewrite cost.** One pass over each faulted sweep per frame in the parent (NumPy, already a dependency).
7. **Not a paper protocol.** These faults are coperceive's own definitions. Numbers under them are not comparable with a paper's noisy-setting numbers.

## 7. Verification

- Unit level (this part): each fault against its definition on synthetic data, determinism, stream independence, the sensor dropout stream rebuilt from its written definition and pinned by a recorded pattern, schema positive and negative cases, round trip of the canonical text, and the version 1 golden file, which passes on the code before the change.
- Real verification (after a6b, **unverified until then**): one evaluation of a registered OpenCOOD LiDAR checkpoint that was trained without noise, on a small prepared scene split, on one GPU, once clean and once with a pose fault on the cooperating agents (for example `pose_noise_xy=0.4,pose_noise_yaw=0.4,seed=0`, and one fixed per-agent offset). Expected direction: average precision of the faulted run is not above the clean run, and the drop is larger at IoU 0.7 than at 0.5. In the same jobs: the ego's pose in the faulted frames equals the clean one; a repeat of the faulted run gives the same boxes. The numbers are reported as measured, with command, date, job id and hardware in general terms, and no claim beyond them.
