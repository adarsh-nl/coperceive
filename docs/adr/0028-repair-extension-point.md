# ADR 0028 — Repair methods: an in-process extension point for correcting faulted poses

Status: proposed

## Context

A run can apply faults to the frames a model receives (ADR 0026): pose offsets, delays, sensor faults. The fault injection studio also needs a way to apply a correction method, for example a registration fix of an agent's pose, and to compare the corrected run with the faulted and the clean one. A correction has to see what a real system would have, never the ground truth, and it has to mean the same for every model.

Model plugins are separate processes with their own environment and a line protocol (ADR 0011). A correction method works on poses and point clouds the parent already holds, once per frame, and has to return before the frame is sent.

## Decision

1. **One seam, in the parent.** A repair method is called by the parent while it builds each frame, after the fault spec is applied and after the sweeps are written. Its corrected poses replace the received ones in the frame that is sent. No plugin changes, so a repair reaches every model that reads its frames.
2. **What a method sees.** The received poses, the time each agent's data is from, the sensor mounts as stored and the LiDAR sweeps as sent. Never ground truth or a true pose. It may not change the ego's pose; the parent refuses that, and any other break of the contract, and stops the run.
3. **In-process, from the built-in table or the `coperceive.repairs` entry-point group.** A method is Python code that runs inside coperceive's own process. Installing a package that registers one is installing code the user trusts.
4. **Only the built-in method ships.** `bev-grid-search`, Coperceive's own simple grid search, is the one method in the repository. A package's method is imported only when its name is given, and a package cannot take a built-in name.
5. **Explicit selection.** Nothing runs a repair by default. A run uses one only with `--repair NAME` (and `--repair-option K=V`), and only together with a fault spec.
6. **Recorded like a fault.** The method's name, version and options (defaults filled in) are in `run.json` `provenance.repair` and in the cache key; per-frame diagnostics, with the pose error before and after measured by the parent against the true pose, are written beside the fault's own per-frame record.

## Alternatives

- **A subprocess protocol like model plugins.** Isolated, but a second protocol, environment handling and per-frame round trips for a step that works on data the parent holds. Rejected for this version; a method that needs isolation can start its own process.
- **Repairs inside each model plugin.** Rejected: it would mean something different per model and could only be written for plugins whose code we may change.
- **Enable every installed method by default.** Rejected: installing a package would change what a run does without the user asking.

## Consequences

- A repair method can read anything the parent process can read; the documentation and the command help say to install only methods one trusts.
- A capsule describes a repaired run only through its job: `job.repair` holds the method, its version and its options, and capsule export refuses a repaired run without a job spec that names the same repair.
- The desktop app requests a repaired run from its New experiment screen. It asks the cluster's coperceive to check the name and the options when it builds the plan, and leaves what a package's method reads to `coperceive model run`.
