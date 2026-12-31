# B2: failure miner

Design note for v0.2 item B2, against `release/v0.2.0` at `d5ea9b5` (b2c: at `7384023`). It is
kept up to date by each part. User documentation: [Evaluate, "Failure groups and lists"](../eval.md#failure-groups-and-lists).

## Why

`coperceive eval failures` ranks the worst frames of a run and tags them. It cannot say
where the run's failures are concentrated (far away, on one class, when agents disagree),
it cannot list "the frames where run B is worse than run A", and nothing in the app shows
the ranking. B2 adds the grouping, the lists and, in later parts, the app view.

## What exists (read from the code)

| What | Where | Used how |
| --- | --- | --- |
| Ranking by badness, eight rule tags with evidence, weights file | `coperceive/evaluation/failures.py` | Unchanged. Every frame was already computed before the cut to `--top`, so a whole-run grouping needs no second pass. |
| One record per ground-truth box and prediction, with distance, visibility, agent count, class, single and fused status | `OutcomeRecord` in `outcomes.py`; stored per scene as `outcomes.json` by `eval run` | The input of every stored-score cause. |
| Distance and occlusion bins | `distance_bin`, `occlusion_bucket` in `outcomes.py` (the bins of `eval compare --by`) | Reused, so the two commands label a box the same way. |
| Run-independent ground-truth key `gt:<scene>:<agent>:<time_us>:<row>` | `outcomes.py` | The join of the two-run delta. |
| Shared track ids and world placement | `scene.objects`, `associate`, `annotation_center_world` | The definition of pose disagreement. |
| Nearest pose in time | `query_agents` in `coperceive/query.py` | The definition of timing gap. |
| Protocol label and the refusal to compare across protocols | `protocol_label` in `report.py`, `eval compare` | The same refusal, same wording, for the delta. |
| Readers of `failures.json` | the paper export (`_load_named`, version 1 only) and the bundle exporter's `worst:N` (reads `frames`) | Both must keep working on old and new files. |

Missing before this part: any grouping, any named list, a pose or timing measure per
frame, and a record loader that leaves point data on disk (`load_run_records` read every
scene with its point sweeps).

## Definitions

A **frame** is one output at one scene time: `(scene_id, time_us, agent_id, source)`. Its
id is `frame:<scene_id>:<agent_id>:<source>:<time_us>`; it does not include the run.

A **failure** is one operating-point miss or one false positive, exactly one term of the
badness sum `class_weight × distance_weight`. Groups count failures, over the whole run,
before the cut to `--top`. A frame that only carries a tag (for example a loose true
positive) is ranked but holds no failure.

A **cause** is a rule that puts every failure in exactly one **bucket**. So for each cause
the buckets add up to the run's misses, false positives and badness, and the misses and
false positives equal the `miss` and `fp` totals of the run's `metrics.json` files. A
cause is a label for where failures were counted. It is not a causal claim: "most misses
are in `50m+`" does not say distance made the model miss.

| Cause | Bucket of a failure | Unit, default edges | Number comes from | Needs |
| --- | --- | --- | --- | --- |
| `distance` | `distance_bin` of the box's horizontal distance from the scene's reference agent (its first agent). `[lo, hi)`: 30 m is in `30-50m`, 50 m in `50m+`. `unknown` without a distance. | m; 0, 30, 50 | `OutcomeRecord.distance_m` | stored scores |
| `occlusion` | Of a miss: `heavy` below 0.2, `partial` below 0.6, `clear` up to 1, from the box's `visibility` fraction; `unknown` when the dataset records none (never guessed); `visibility:<v>` for a number outside `[0, 1]`. Of a false positive: `no_object`. | fraction; 0.2, 0.6 | `OutcomeRecord.visibility` | stored scores |
| `agents` | Of a miss: how many agents annotate the object at that time, the annotating agent included (`1`, `2`, …; `2+` or `unknown` when only the match table was available). Of a false positive: `no_object`. | agents | `OutcomeRecord.agent_bin` | stored scores |
| `class` | The category of the missed box, or of the false positive. | none | `OutcomeRecord.category` | stored scores |
| `pose_disagreement` | The frame's value, shared by all its failures. Take every object the frame's agent and another agent both annotate at exactly the frame time under a shared track id (a row of `scene.objects`). For each such pair, the 3D distance between the two box centres in the world frame, each box placed with its own agent's pose at that time (a box stored in the world frame is taken as stored). The value is the median over the pairs. `unknown` when there is no pair. | m; 0, 0.1, 1 → `0-0.1m`, `0.1-1m`, `1m+` | poses and annotations of the scene | scene tables |
| `timing_gap` | The frame's value, shared by all its failures. For every other agent of the scene that has poses, the absolute gap between the frame time and that agent's nearest pose time; the value is the largest gap. `unknown` in a scene with one agent. | ms; 0, 1, 50 → `0-1ms`, `1-50ms`, `50ms+` | pose times of the scene | scene tables |

The pose and timing edges are our choices: 0.1 m separates agreement to centimetres from a
visible offset, 1 m is the default limit of the `localisation_error` tag; under 1 ms means
a shared timestamp, and 50 ms is half the period of a 10 Hz sensor. The Python function
takes every edge as an argument and the document echoes them.

Where each scene-table cause means something:

- **Pose disagreement** needs two agents that label the same object under one id. The
  OPV2V, V2XSet and Griffin adapters map the source's object id to `track_id` for every
  agent. On V2V4Real the per-file keys are paired across cars without the dataset's
  association id ([V4R-10](../geometry/conventions.md#v4r-10)), so a large value there may
  be two different objects. DAIR-V2X-C stores one cooperative list on the vehicle, so there
  is no pair and the bucket is `unknown`. On Griffin the shared boxes agree to rounding
  error ([Griffin details](../datasets/griffin-details.md)), so everything lands in `0-0.1m`.
- **Timing gap** is 0 wherever the adapter derives one clock from the frame index (OPV2V,
  V2XSet, V2V4Real, Griffin: `time_us = stem × constant`). It separates frames only where
  agents carry their own timestamps (DAIR-V2X-C, whose time unit is unverified, and
  bring-your-own scenes), or where an agent has no pose near the frame time.
- **V2X-Real**: the adapter follows the OPV2V pattern for ids and clock, unchecked against
  an extracted release, so both causes are unverified there.

Both are **measured on the dataset**, not on what the model was fed. A run made with a
pose-noise or latency perturbation has the same measured values as a clean run, so the
document also echoes the run's recorded perturbation (`groups.run_perturbation`) beside
them. Grouping failures by an injected fault is done by comparing runs (the delta below).

## Named lists

Every list is deterministic: largest `value` first, then scene, time, agent and source.
Each row has `value` (what the list ranks by), `badness`, `reference`, the frame's tags
and the ground-truth keys involved.

| List | Rows | `value` |
| --- | --- | --- |
| plain ranking (`frames`, unchanged) | the worst `--top` frames | frame badness |
| `tag:<tag>` | frames of the whole run that carry the tag | frame badness |
| `bucket:<cause>=<bucket>` | frames with a failure in that bucket | the badness inside the bucket |
| `fusion-worse` | fused frames worse than the same agent's single output | restricted fused badness minus single badness |
| `run-delta` (`--against RUN`) | frames where this run is worse than `RUN` | this run's badness minus `RUN`'s |

**Fusion made it worse** is restricted, not refused. Under the default ground-truth scope
(`connected_union`) the fused output is scored against the agent's own boxes plus boxes
only connected agents annotate, and the single output against the agent's own boxes only.
A plain "fused badness minus single badness" would count every miss on the added boxes
against fusion. The list compares the agent's own boxes that both outputs scored (the
fused rows whose single status is a hit or a miss), plus each output's false positives,
counted as each output was scored: under `connected_union` a single-output detection of an
object only other agents annotate counts against the single output, so a frame can be
missing from the list. Under `ego_only` nothing is left out and both sides are judged
alike. It refuses a run that does not store both a single and a fused output for any agent.

**Two-run delta.** For every frame of an output both runs have (same scene, agent and
source): badness of this run minus badness of the reference run. Rows are the frames with
a positive difference; `object_ids` are the ground-truth keys missed here and not in the
reference run; the summary counts worse, better and unchanged frames and the outputs only
one run has. It refuses two runs with different thresholds or evaluated under different
protocols, with the rule and wording of `eval compare`, and, with `--from-scores`, a run
without `outcomes.json` for a scene: its records have no distance, so a box both runs miss
would get two badness weights. Every refusal that needs no record comes before the load. Runs
it compares get a `note:` for another config and a `warning:` for another evaluation preset.

The example this item was specified with, "the 20 worst frames where adding agent k made it
worse", **needs two runs**: one without agent k and one with it. No single run records which agent contributed
what. `eval failures WITH_K --against WITHOUT_K --top 20` is that list once both runs
exist; the agent-contribution item (A9) is what produces such pairs one agent at a time.

## Document and versions

The default output is unchanged: `coperceive-failures` version 1, byte for byte. A request
for groups or a list writes **version 2**: the same keys and the same `frames`, plus
`distance_source`, `totals`, `groups` (per cause: what it needs, unit, edges, buckets with counts, badness
and `frame_ids`; and `failing_frames`, one entry per frame with a failure anywhere in the
run) and `list`. One schema file describes both versions. The paper export and the bundle
exporter read both. Options considered: new keys at version 1 (breaks a closed published
schema), a second document format (two files to keep consistent and a second reader), or
version 2 on request. Version 2 on request leaves every existing file and default command
as it is and keeps the list, the totals and the groups of one request in one object.

## Cost

- No path reads point data. `load_run_records` now opens scenes without their sweeps.
- Stored-score causes: one pass over the records. With `--from-scores` the records come
  from `outcomes.json` and no scene is opened, so a route can serve these causes from the
  stored files alone (b2c's route does; their size on real runs: unverified until measured).
- Scene-table causes: one more read of each evaluated scene's pose and annotation tables
  (the only read with `--from-scores`) and one linear pass (a dictionary of poses, one of
  shared boxes per time, a binary search per pose time). They do not depend on the run, so
  the app part caches them per scene.
- The agent count is computed when `eval run` writes `outcomes.json`, and again by this
  command without `--from-scores`; it is quadratic in a scene's annotations: never in a route.
- Size: `failing_frames` and the `frame_ids` grow with the run's failing frames. Measured
  numbers on a real run are reported in the pull request once the verification job has run.

## Parts

- **b2a**: the open-viewer-at-a-place action, described in `docs/design/v02-b2a-open-at-frame.md`.
- **b2b**: cause buckets, group document, named lists, the two-run delta, the
  `--group-by`, `--list` and `--against` flags, schema version 2, docs.
- **b2c**: the run-level route, the viewer's Failures section, rows that open
  the frame through b2a's action, and per-request bin flags on the command (below).
- **b2c2**: CSV export of the list and of the grouping from the Failures section (split off
  to keep b2c's size), described in "The CSV files (b2c2)" below.

## The app part (b2c)

**One code path.** The command's body is `failures_document(root, predictions, request,
say=…, measure=…)` in `coperceive/evaluation/commands.py`. The command passes its flags as
a `FailuresRequest` and prints what `say` receives on standard error; the route
`GET /api/predictions/{run_id}/failures` passes its query, always with `--from-scores`, and
answers `{failures, notes, against_without_agent}`. A test holds the route's document and
notes equal to the command's output, request by request. Options were a second
implementation in the app (two places to keep equal) or a subprocess per request (text
parsing); one function is the smallest and the easiest to check.

**Ids and statuses.** Every run id named (the run, `against`, `latency_run`) passes
`check_run_id` and the predictions-root confinement (400), and must name a run with
`run.json` and an evaluated scene of the library (404), before a record is read. A request
the command refuses is 400 with the command's words; an unknown query parameter is 422.

**Scene tables cached per scene.** `load_measures` takes an optional `measure` for one scene
directory. The app's cache holds a scene's measures while the modification time and size
of `manifest.json`, `poses.parquet`, `annotations.parquet` and `objects.parquet` are
unchanged (at most 256 scenes, oldest out first). The measures do not depend on the run.

**Bins and weights per request.** The command gains `--distance-bins`, `--visibility-bins`,
`--pose-bins` and `--timing-bins`, so every request the app sends has a command that prints
the same document. Each needs its cause in `--group-by`; distance, pose and timing edges
start at 0, because a value below the first edge would land in `unknown` ("no value").
Weights come as the JSON text of a weights file. The document echoes both; nothing keeps them.

**Where adding agent k made it worse** is the delta of the run with k against the run
without k (A9's leave-one-out run). The route names k (`against_without_agent`) when the
reference run's recorded fault spec leaves out exactly one agent (`dropped_agent`) and this
run recorded none. It is a label from `run.json`; `eval contribution report` is what checks
that the two runs share model, checkpoint and options.

**The viewer.** `web/src/viewer/failures.ts` is pure (request, query, rows, where a row
opens); `FailuresPanel.tsx` is a right-panel section, closed until asked. A row calls
`goToViewLocation` with its scene, time, run and output, and for a two-run list the other
run as the compared run: one history entry. The section keeps its request and answer while
another scene's run list loads, and each Show list sends its request, also an unchanged one.

## The CSV files (b2c2)

`web/src/viewer/failuresCsv.ts` writes the answer on screen, without another request: a
route would answer again, and the stored scores may have changed since. Every line repeats
the request, so a line copied into another table still says what it is; a comment block
above the header would break readers that expect a plain table. The request is the one the
answer belongs to, never the form, which may have been edited since. The document echoes
all its weights; the file holds only the text sent, because the echo is long, on every
line, and the desktop app refuses to write more than 10 MB from the page. The section has
no score or IoU threshold of its own (those are the run's evaluation config), so the limits
in the file are the bucket edges and the weights.

`saveCsv.ts` saves as the dataset report does: the desktop app's save dialog, else a
download. The formula rule is `csvField` of "What agents send", used as it is. The app keeps
one chosen destination, so both buttons are off while a save runs. The section itself holds
that state: a new request, another run or hiding the section neither offers a second save
nor loses the sentence the first one ends with.

## Risks

- A cause read as a causal claim. The docs, the help text and the document say "rule label".
- `unknown` dominating: occlusion on every dataset but Griffin, pose disagreement without
  shared ids. The bucket is shown, never hidden or redistributed.
- Stale stored scores: `--from-scores` after a partial re-evaluation. The command compares
  its counts with `metrics.json` and prints a warning when they differ.
- Stored scores without distances (a scene evaluated before `outcomes.json` existed): the
  groups print a note and the document's `distance_source` is `unavailable`; the delta refuses.
- Two runs with different configs under one protocol are compared, as in `eval compare`, with a `note:`.
- Runs scored under different evaluation presets: the delta prints a `warning:` when the two
  runs do not record the same preset id and hash. `failures.json` itself records no preset.
