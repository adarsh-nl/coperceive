# B7: what each agent sends, and accuracy against bandwidth

Design note for v0.2 item B7, part b7a, against `release/v0.2.0` at `b492a0c`, in the same
pull request as the code. User documentation: [Viewer, "What agents send"](../viewer.md#what-agents-send)
and the guide [What agents send](../guides/what-agents-send.md).

## Why

The item asks for what each agent of a cooperative scene sends per frame (boxes, features,
raw points) with its measured size, and for accuracy against bandwidth across runs. Feature
maps of intermediate fusion are measured by another item (A10, [communication
budget](v02-a10-communication-budget.md)); part b7b below reads its sizes. This part
covers what every prepared scene and run already holds: raw points and boxes.

## What exists

| What | Where | Used how |
| --- | --- | --- |
| Point index | `point_index.parquet` (`agent_id, sensor_id, time_us, offset, nbytes, count`), `coperceive/store.py` | Raw-point sizes. The store refuses a row whose `nbytes` is not `count × 16`. |
| Sweeps of a sample | `frame_document`, `coperceive/viewdata.py` | A sweep belongs to a sample when its time equals the sample time. Same rule here. |
| Samples | `pose_times`, `coperceive/viewdata.py` | The time axis: every agent's pose times together. |
| Run boxes | `boxes.parquet` via `read_boxes` (`docs/spec/predictions.md`) | Source `single` is an agent's own detections; `fused` is the output after receiving. |
| Annotations | `read_scene(points=False)` | The boxes when no run is shown. |
| Remote scenes | the SSH mirror (`coperceive/remote_view/scenes.py`) holds `point_index.parquet` | The same reader works on a cluster scene. |
| Charts | `charts.ts`, `LineChart.tsx`, `PoseInspector.tsx`; `agentPalette.ts` | The section follows the pose section: closed until asked, a chart that is a slider, at most ten redraws a second; palette colours and slot order. |

## What "measured" means

Nothing is sent anywhere: scenes and runs are files. A size is the length in bytes of a
**stated serialisation** of data that exists, counted, never estimated or modelled.

- **Raw points**: the agent's sweeps at exactly the sample time as the store keeps them
  (x, y, z, intensity as little-endian float32, 16 bytes a point): the `nbytes` of the point
  index summed over the agent's sensors. `points.bin` is not opened. This is the store's
  layout, not the source files and not a wire format (no compression).
- **Boxes**: one 46-byte little-endian record per box, `cx cy cz length width height qw qx qy
  qz score` as float32 (stored values, stored frame), then the class as a uint16 index into
  the sorted class list (the run's `categories` and every class seen, or the annotation
  classes). An annotation has no score: NaN. Packed with `struct`; the length is reported.
- **Source of boxes**: with a run shown in the viewer, its `single` output per agent;
  without one, the annotations. The viewer always shows one of a scene's runs, so the
  annotations are counted only for a scene without runs. The body says which. They are never
  mixed: an agent with no `single` box in the shown run is "not measured" and does not fall
  back to annotations.

Not measured: feature maps (b7b, from A10), message headers, framing, compression, the link.

## Missing is missing

A value that cannot be measured is `null` with a reason, never 0:

| Case | Shown as |
| --- | --- |
| No `point_index.parquet` | every agent's raw points: not measured |
| An agent has no sweep in the scene, or no `single` box in the run, or no annotation | that payload of that agent: not measured |
| No sweep of the agent at a sample | "no sweep at this sample" |
| Neither a pose nor a box of the agent at a sample | `not_recorded` |
| A pose and no box, and the source has a box of some agent there (for a run, `single`) | 0 bytes (measured) |
| A pose and no box, and the source has no box of any agent there (for a run, no `single`) | `not_covered` |

A run has two writers. `coperceive model run` asks the model for every sample where one of
its agents has a pose and lists each finished scene in `run.json` `provenance.completed_scenes`;
`coperceive predictions import` takes any subset of frames (keyframes only, say), from any
source, and `validate_boxes` only asks that a box sits at a pose time. An imported run can
therefore hold `fused` rows at every sample and `single` rows at keyframes only. A sample is covered
by a run only where it has a `single` row of some agent at that time: a `fused` row says
nothing about what the agents sent, and `completed_scenes` is not per-agent output, so
neither makes a measured 0. For annotations, covered means some agent has an annotation at
that time. A dataset that labels only some pose times, or a run with per-agent rows at some
samples only, then shows missing, not 0, at the others, and so does a sample where no agent
detected or annotated anything (a missing value is the safe error). An agent with no `single` row
anywhere cannot be told apart from one the run did not cover, so it is "not measured". A
point index whose `nbytes` is not `count × 16` is refused (HTTP 422), as the store refuses it.

## Interfaces

- `coperceive/payload_sizes.py`: `measure_payloads(scene_dir, scene_id, *, points_dir,
  predictions_root, run_id) -> dict`, `serialise_boxes`, `check_ids`, `BOX_RECORD`,
  `PayloadError(status)`. No web framework; writes nothing.
- `GET /api/scenes/{scene_id}/payload-sizes[?run_id=]`, response model `PayloadSizes`. Ids
  pass the name rules before a path is built (400); a missing scene, run, predictions root or
  run scene is 404. Per agent `raw_points {note, bytes[], points[], sweeps[]}` and
  `boxes {note, bytes[], boxes[], missing[]}`, one entry per sample of `times_us`.
- `web/src/viewer/payloadSizes.ts` (pure: guard, stacking, read-out, table, CSV),
  `PayloadPanel.tsx`, `payloadPanel.css`.

## Viewer

A right-panel section, closed and idle until **Show** (user docs: `docs/viewer.md`). One
request per scene and run, aborted on a switch; a body for another scene is refused. Raw
points and boxes are alternatives (early against late fusion), never added. A pattern per
palette slot adds shape to colour; a hollow mark under a column says a measured agent has no
value there. The chart is a slider like the pose charts, with a text read-out and a table.

## Parts

| Part | Content | State |
| --- | --- | --- |
| b7a | This note; module and route; viewer section; CSV; docs | this PR |
| b7b | Feature bytes per agent and frame from A10 as a third payload; accuracy against bytes per frame across runs (late, early, intermediate per compression level) with the evaluation-preset warning; export | after A10 |

## Risks

- The raw-point size can be read as what an early-fusion system transmits; the panel and docs
  say "as the store keeps them" and name the layout.
- The box record is this project's choice, not a published format; its size is fixed, so the
  bytes are the box count times 46. It is stated so b7b can compare other layouts.
- The CSV download in the desktop app's webview is not exercised by a test here.
