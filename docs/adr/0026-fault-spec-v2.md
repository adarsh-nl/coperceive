# ADR 0026 — Fault spec version 2: one spec, per-agent faults, applied by the parent

Status: proposed

## Context

A run can already perturb the inputs of a model: latency, packet loss, pose noise, an agent cap and agent dropout, for every agent except the ego ([Perturbations](../spec/perturbations.md)). The spec is a flat object of eight fields with no version. It is applied by the parent process to the frame before the frame is sent to a model plugin, and it is recorded with the run.

Three things are missing for fault studies: naming one agent, faults that are fixed values and not random (so that "this agent is 0.5 m off" can be said), and faults of a sensor (dropout, calibration). At the same time every existing run id, cache key and recorded document depends on the current text and JSON of a spec.

## Decision

1. **One spec, extended.** The existing spec gains an optional `agents` block, keyed by agent id. There is no second spec type. The name "perturbation" stays in the code, the files and the command line.
2. **A version only when it is needed.** A spec without `agents` is a version 1 spec. Its JSON object, its `key=value` text, its hashes and its sweep cell ids stay byte-identical, and a golden test pins them. A spec with `agents` is recorded with `format: coperceive-fault-spec` and `format_version: 2`. A zero value is the same as an absent field and is recorded as absent, so a spec with no effect per agent is a version 1 spec.
3. **Faults of version 2**, per named agent: fixed pose offsets on world x, y, z and yaw; a time offset; sensor dropout per sensor; a LiDAR calibration offset and a linear drift; and leaving the agent out of every frame the spec is applied to (`drop`), which stands alone in its block. Frames, rotation order, units and signs are fixed in the perturbations page, and each has a test on synthetic data that checks the definition.
4. **The parent applies every fault.** Poses, the choice of sample and the choice of sensor data are changed in the frame the parent builds. A LiDAR calibration fault rewrites the copy of the sweep that is sent. Nothing is applied inside a plugin, so a fault means the same for every model that reads the frame, and no third-party code is modified or copied.
5. **The ego is never faulted.** A block that names the ego is refused. A block that names an agent or a sensor the scene does not have is refused, with the ids the scene has, before a run starts or a job script is written.
6. **Random streams.** The eight version 1 fields keep their one generator per frame and their draw order. They are evaluated first, as if the `agents` block were absent. Every version 2 fault that draws has its own generator per frame, agent and sensor. Adding a fault never changes a draw of an existing one.
7. **One canonical text, produced only in Python.** Version 1 keeps `key=value`. Version 2 is one line of compact JSON with sorted keys and ASCII escapes. Other programs (the desktop shell, the web app) pass the text through and never rebuild it.

## Alternatives

- **A new `FaultSpec` type beside the old one.** Rejected: two specs to record, hash and document, and a migration for every reader.
- **A version field on every spec.** Rejected: it changes the JSON of every existing spec, and with it the cache keys of existing runs.
- **Agent ids inside the `key=value` text.** Rejected: agent ids are free text and cannot be embedded safely in a comma and equals grammar.
- **Faults applied inside each plugin.** Rejected: the same spec would be implemented once per plugin, in environments as old as Python 3.7, and could mean different things per model.
- **Body-frame pose offsets.** Not chosen now: the existing noise is defined on world axes, and one rule is easier to state and test. Along-track and cross-track offsets can be added as new fields later.
- **Camera calibration faults.** Not built: camera extrinsics are sent once per scene, so a drift would need a new per-frame channel in the plugin protocol.

## Consequences

- Existing runs, sweeps and caches are unaffected.
- A version 2 object has nested values. Readers that assumed a flat object of scalars (the predictions panel's one-line summary, the latency check of `eval failures`, the sweep schema) see version 2 only when a user asks for a per-agent fault, and are updated in the parts that follow.
- A fault reaches a model only if its plugin reads the frame. The plugin protocol does not yet say which plugins do. The follow-up to this ADR adds that declaration, the applied delay per agent in the frame, and one ego rule shared by the parent and the plugin; this ADR is extended, not replaced, when that lands.
- Agent ids differ between scenes in some datasets, so a per-agent spec is tied to the scenes that have those agents.

## Addendum: the plugin contract

The follow-up named above extends this ADR with four decisions.

8. **A manifest says what a model reads from a frame** (`inputs.frame_inputs`: a list out of `poses`, `points`, `images`). A fault on a model that declares an empty list is refused before anything starts, because the run would record a fault over clean detections. A manifest without the key keeps running with a warning: `--perturb` was accepted for every plugin before, and refusing an undeclared manifest would break plugins that do read their frames.
9. **One ego rule.** A manifest can state its model's ego rule (`inputs.ego`). The parent applies that rule to pick the agent it never faults and tells the child its choice; a child that would use another agent refuses the scene. Without the key the ego is the first agent of the run, as before.
10. **The child is told what was applied, not what to apply.** `configure.faults` carries the spec's version and the ego, `frame.faults` the applied delay of every agent in the frame. Both are sent only for a faulted run of a model that declares frame inputs; every other message is byte for byte what it was. The spec is not sent, so decision 4 holds: no plugin applies a fault.
11. **A faulted run says so in the noise record.** A child that was told about faults reports `eval_noise: "coperceive-fault-spec"` in place of `"none"`. The keys of the noise record do not change.

Rejected: sending the whole spec to the child (it invites a second application, and a Python 3.7 plugin would have to parse it); deriving the ego in the parent from the child's `configured` answer (the parent would learn it after the first frame was planned, and a mismatch could not be refused up front); refusing a manifest that does not declare its frame inputs (see decision 8).
