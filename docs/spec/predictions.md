# Predictions and evaluation, format 1

This is the contract for model output next to schema 1 scenes, and for the match table and metrics file `coperceive eval run` writes. The decision is [ADR 0010](../adr/0010-eval-predictions.md). Schema 1 is unchanged: nothing here is written into a scene directory.

Every rule a result depends on is in this document or in the config copied into `metrics.json`. A reader that has `metrics.json` can say which rules produced a number.

## Layout

```text
<predictions root>/
  <run_id>/
    run.json
    evaluation.json          written by `coperceive eval run` and `model run --evaluate`
    evaluation.failed.json   written by the same commands when a scoring failed and an earlier one was kept
    <scene_id>/
      boxes.parquet          written by the model or by `coperceive predictions import`
      matches.parquet        written by `coperceive eval run`
      metrics.json           written by `coperceive eval run`
      features/              written by `coperceive model run --capture-features`
      transmitted.json       written by `coperceive model run` for a plugin that measures it
```

The predictions root is `<scenes root>/predictions` when that directory contains a child with `run.json`. `--predictions` overrides it for `eval`, `predictions import`, `export bev` and `serve`. A `run_id` and a `scene_id` follow the scene-id rule: non-empty, not `.` or `..`, no slash or backslash, no leading dot. Every path a reader opens is resolved and must stay under the predictions root. `cache` is a reserved child name of a run directory (the model-plugin cache, model-plugin spec §Cache): it is never a scene id and readers skip it. `features` inside a scene's folder holds that scene's captured feature maps ([feature capture](feature-capture.md)); it exists only for a run that asked for them. `transmitted.json` holds the bytes of features each agent transmitted ([transmitted features](transmitted-features.md)); it exists only for a scene whose model reported them.

## `run.json`

One UTF-8 JSON object.

| Key | Type | Meaning |
| --- | --- | --- |
| `format` | string | `coperceive-predictions`. |
| `format_version` | int | `1`. |
| `run_id` | string | Equal to the directory name. |
| `model` | string | Free text: name, checkpoint, commit. Not interpreted. |
| `created_utc` | string | ISO 8601 with a `Z` or an offset. |
| `score_note` | non-empty string | What `score` is (sigmoid, calibrated probability, logit, …). Required, like `clock.scale_note`. |
| `categories` | list of string | Every class the model can emit, in the ground-truth vocabulary. A class listed here with no prediction still gets a row in the metrics. A class in the evaluated ground truth or in the predictions that is not listed here is still evaluated; `eval run` prints one `warning\t<scene_id>: category '<name>' is not in run.json categories` line per scene and class. |
| `sources` | object string → string | Each `source` value the run uses, with a one-line description. `single` and `fused` are the conventional names. |
| `notes` | string, optional | Free text. |
| `provenance` | object, optional | Written by `coperceive model run` (model-plugin spec §Provenance): plugin, model, manifest digest, environment, status `complete` or `partial`, timings, `agents` (the ids given with `--agents`, or null) and `source` (the source asked for) when one value holds for the whole run, `completed_scenes` (every finished scene of the run folder), and `eval_protocol` when `model run --protocol` recorded the AP protocol the run was made for. `coperceive eval run` uses `eval_protocol` when neither `--protocol` nor the config file chooses one. Readers that do not know it ignore it. |

Unknown keys are ignored. A missing required key, a different `format` or `format_version`, or a `run_id` that does not match the directory is an error.

## `evaluation.json`

One UTF-8 JSON object in the run directory, written each time the run is scored (`coperceive eval run`, or `coperceive model run --evaluate`). It records that scoring ran and how; the numbers stay in each scene's `metrics.json`. It is the last file a scoring writes, so it always describes the `metrics.json` files beside it. A scoring that failed is recorded here too, unless the run has the results of an earlier one: those are kept, and the failure goes to [`evaluation.failed.json`](#evaluationfailedjson). When boxes of the run are written again (`--force`), both files are removed: the run is then not scored. Readers that do not know it ignore it.

| Key | Type | Meaning |
| --- | --- | --- |
| `format` | string | `coperceive-evaluation`. |
| `format_version` | int | `1`. |
| `run_id` | string | Equal to the directory name. |
| `command` | string | `eval run`, `model run --evaluate`, or `robustness sweep` for a sweep cell scored under `--preset`. A Slurm job's scoring step is `eval run`. |
| `created_utc` | string | ISO 8601, `Z`. The `created_utc` of the `metrics.json` files it wrote. |
| `status` | string | `ok` (every scene scored or skipped), `errors` (some scenes failed, listed in `errors`), or `failed` (scoring did not run: `error` says why). |
| `error` | string or null | Why scoring failed, when `status` is `failed`. |
| `protocol` | string or null | The protocol line `eval report` prints (`docs/eval-spec.md` A.12). |
| `ranking_scope`, `gt_scope` | string or null | The resolved config's values. |
| `config_sha256` | string or null | SHA-256 of the resolved config as `metrics.json` writes it under `config`, serialised as JSON with sorted keys and no spaces. |
| `preset` | object or null, optional | The evaluation preset the config came from: `{"id": "<preset id>", "sha256": "<preset hash>"}`, or null when the run was scored without `--preset` (also when scoring failed). The hash is the SHA-256 of `{"id", "config", "requirements"}` of the preset as JSON with sorted keys and no spaces ([ADR 0025](../adr/0025-evaluation-presets.md)). Absent in a record written before v0.2; a reader treats absent and null alike. Never part of `config` or `config_sha256`. |
| `preset_requirements` | list of object, optional | When the run was set against an evaluation preset: one entry per requirement the preset declares, in the order `dataset`, `split`, `classes`, `noise`, `min_prediction_score`, with what `run.json` says about it. Each entry has `requirement` (the key), `declared` (the preset's label, unchanged), `result` (`matches`, `contradicts`, or `not reported` when `run.json` records nothing to compare with), `recorded` (the value read from `run.json`, or null) and `detail` (one sentence: where the value was read, or what is missing). Empty for a preset that declares nothing. What can be compared is listed in [Evaluate, Requirements against the run](../eval.md#requirements-against-the-run). Present beside a `preset` object, and in the `failed` record of a run that `eval run --strict-requirements` refused because it contradicts a requirement: there `preset` is null, since nothing was scored under it, and `error` names the preset. Absent when the run was scored without a preset, when scoring failed for any other reason, and in a record written before the key existed. |
| `config_file`, `config_file_sha256` | string or null | The config file given (`--config`, `--eval-config`) and the SHA-256 of its bytes; null without one. |
| `evaluated`, `skipped`, `errors` | list of string | As `eval run` prints them: scene ids, and `"<scene_id>: <message>"` lines. |

## `evaluation.failed.json`

The same object as `evaluation.json`, for a scoring that replaced nothing. A scoring changes all the results of a run or none:

| `evaluation.json` from before | This scoring | Result |
| --- | --- | --- |
| `ok` or `errors` | did not run (`failed`) | Every file stays as it was. The failure is written to `evaluation.failed.json`. |
| `ok` or `errors` | scored no scene, because none of the selected ones has boxes or each of them failed | The same. Without a failed scene it counts as `failed`, and the command exits with an error. |
| `ok` | a scene failed (`errors`) | The same, also for the scenes that could be scored. |
| `errors` | some scenes failed (`errors`) | The scenes that could be scored are replaced, and `evaluation.json` is. |
| none, `failed`, or unreadable | any | As for a first scoring: `evaluation.json` says how it ended. |
| any | `ok` | The results and `evaluation.json` are replaced, and `evaluation.failed.json` is removed. |

A reader ignores the file when `evaluation.json` is missing or has a later `created_utc`.

## `boxes.parquet`

One row per predicted box. Arrow types as in schema 1. Extra columns are ignored. A missing column from this list is an error.

| Column | Type | Null | Meaning |
| --- | --- | --- | --- |
| `agent_id` | string | no | The agent whose output this is. Must be an agent of the scene. |
| `source` | string | no | Which pipeline on that agent produced the box. Must be a key of `run.json` `sources`. |
| `time_us` | int64 | no | A pose time of that agent. |
| `category` | string | no | Class label in the ground-truth vocabulary. |
| `score` | float64 | no | Confidence, finite. Higher is more confident. |
| `track_id` | string | yes | Tracker id, or null. |
| `cx`, `cy`, `cz` | float64 | no | Box centre, metres, in `frame`. |
| `length`, `width`, `height` | float64 | no | Box size, metres, positive. |
| `qw`, `qx`, `qy`, `qz` | float64 | no | Pure rotation of the box in `frame`. Unit norm within 1e-6. |
| `frame` | string | no | `body` (the agent body at `time_us`) or `world`. |

Validation (`coperceive predictions import`, `coperceive eval run`, and `write_run`): every row is checked against the scene before anything is written or matched; the first failing row is reported with its row number.

### The recorded outputs

A row says what a model found. It cannot say that a model was asked for an agent's boxes and found none. The file therefore records the outputs the model was asked for, in the key-value metadata of the Parquet file (the metadata of its schema, not a column). The key is `coperceive`; the value is one JSON object in UTF-8, with sorted keys and no spaces:

```json
{"outputs":[["cav-1","fused"]]}
```

| Key | Type | Meaning |
| --- | --- | --- |
| `outputs` | list of `[agent_id, source]` | The outputs the model was asked for in this scene, each once, whether or not it has a row. Both are strings; the agent is an agent of the scene and the source a key of `run.json` `sources`. An empty list means that the model was asked for nothing in this scene. |

The record is optional. A file without the metadata key, or whose object has no `outputs`, has no record. Unknown keys of the object are ignored. A value that is not such an object, or an `outputs` of another form, is an error, as a file that cannot be read is. How an evaluator uses the record, and what it does without one, is in `docs/eval-spec.md` A.0.

It is in this file and not in `run.json` because it belongs to one scene and has to travel with its boxes: a later job of the same run writes `run.json` again. The columns are the same with and without it, and a reader that does not know the key ignores it. A tool that writes a `boxes.parquet` again for the same scene keeps the metadata.

`coperceive model run` records, for each scene it finishes, the source the run asked for with these agents; a scene whose boxes come from the cache gets the same record:

- **`fused`**: the model's ego in that scene, by the [ego rule of the model-plugin spec](model-plugin.md#frame-inputs-and-faults) (the manifest's `inputs.ego`; without the key the first agent of the run in scene order). A model whose `outputs.agent` is an agent type has an ego of that type: the rule then looks at those agents only, and a run without one asks for no output. When the scene's rows hold `fused` boxes of other agents, those agents are recorded as well.
- **Any other source**: every agent of the run in that scene that has the model's input. The agents of the run are those given with `--agents`, or else every agent of a type the model takes. An agent has the model's input when its type is one the model takes (the manifest's `inputs.agents`, or the type in `outputs.agent`) and it has a sensor that `inputs.modalities` and `inputs.sensors` select. For a model that reads raw files (`inputs.raw`) the type alone decides.

Only the source the run asked for is recorded. A model may return boxes of its other sources as well; those are evaluated where they have a row, and are not counted as missed in a scene where they have none.

### The recorded scene

Boxes belong to the scene the model saw. `coperceive model run` therefore records that scene in the same metadata object, under the key `scene`, as two SHA-256 digests of 64 lowercase hex characters:

```json
{"outputs":[["cav-1","fused"]],"scene":{"labels":"<sha256>","sensors":"<sha256>"}}
```

Either key may be there without the other. `predictions import` writes no `scene`, because it cannot know what the other tool read; a file without it does not say which scene its boxes were computed from. A `scene` of another form is an error. The digests are computed from the content of the prepared scene:

- **`labels`**: the rows of `annotations.parquet`, then those of `objects.parquet`.
- **`sensors`**: everything else a model is given: `manifest.json`, the rows of `poses.parquet`, `images.parquet` and `point_index.parquet`, then the bytes of `points.bin`.

Each part is a sequence of lines, each a JSON value in ASCII with sorted keys, no spaces and a line feed. The manifest is one line. A table is the line `[<file name>, <number of rows>]` and one line per row in file order: the list of the values of the [format 1](format.md) columns in schema order, with a float written as its exact hexadecimal text (Python's `float.hex`). The points are the line `["points.bin", <number of bytes>]` and then the bytes themselves; the number is `null` when the file is missing although the index lists sweeps. A scene without sweeps has the same digest with an empty `points.bin`, without the file, and without `point_index.parquet`.

The folder's name and place, file times, `COMPLETE.json` and the encoding of the Parquet files do not count, so a copy of the scene has the same digests. An image file is not read: the scene only names it, so a change inside an image is not seen.

What uses it:

- `model run` refuses to keep a finished scene whose `sensors` changed since, or whose file records no scene, and takes a scene from its cache only when both digests are the same ([model plugins, Cache](model-plugin.md#cache)).
- `eval run` refuses to score boxes on a scene with other `sensors`. When only `labels` differ it scores them on the labels the scene has now and prints a `warning` line. Boxes that record no scene are scored without one. In an opened result bundle the scene is an excerpt of the one the model saw, so there `eval run` scores the boxes and prints a `warning` line instead.
- `eval compare`, `eval budget` and the other comparisons of runs warn when a scene was not the same for both ([Evaluate](../eval.md#comparing-runs-of-a-scene-that-was-prepared-again)).

### Import

`coperceive predictions import <file> --run <run_id> --root <scenes> [--scene <scene_id>] [--predictions <root>] [--model TEXT] --score-note TEXT [--categories a,b] [--source-note NAME=TEXT ...]`

`<file>` is JSON lines (one object per box with the column names above) or a Parquet file with those columns. An optional `scene_id` column names the scene per row; without it `--scene` is required. The command validates every row, writes `boxes.parquet` per scene and `run.json`, and refuses to overwrite a scene that already has `boxes.parquet` unless `--force`. `categories` defaults to the set of categories seen; `sources` defaults to the set of sources seen with the note `imported`.

With `--scene` and a file without a row, the scene gets an empty `boxes.parquet`: the model ran and found nothing. The command records its outputs ([above](#the-recorded-outputs)) when they are certain: the scene has exactly one agent and `--source-note` names at least one source. The record is then that agent with each named source, in the order given. Otherwise it writes no record. It writes none for a scene with rows either, because the rows do not say which other outputs were looked for. An empty scene without a record is evaluated for the outputs of the run's other scenes, and is an error in `eval run` when none of them has an agent here (`docs/eval-spec.md` A.0).

`coperceive ros2 convert` writes a run in this format too, for the boxes a detector published in a ROS 2 recording ([ROS 2 recordings](../guides/ros2-recordings.md#detected-boxes)), and so does **Record** in a live session ([Live ROS 2 topics](../guides/ros2-live.md#recording)); its `run.json` says that they are a detector's output.

`coperceive.evaluation.predictions.write_run(root, run_id, meta, rows)` is the same for a training script: `meta` is a `RunMeta`, `rows` an iterable of `PredictionBox`, grouped by scene by the function.

## Evaluation config

`coperceive eval run` reads a YAML file (`--config`), or uses these defaults. The parsed config is copied into `metrics.json` under `config`, with every key present.

```yaml
criterion: iou_bev                   # iou_bev | centre
thresholds: [0.5, 0.7]               # IoU for iou_bev, metres for centre; strictly increasing for iou_bev, strictly decreasing for centre; required with centre
display_threshold: 0.5               # must be one of thresholds; statuses in matches.parquet use it
class_thresholds: {}                 # class -> list, same length as thresholds, e.g. {pedestrian: [0.25, 0.5]}
ignore_gt_visibility_below: null     # null, or a number: GT with visibility below it is ignored; GT with null visibility is kept
max_range_m: null                    # null, or metres from the agent body origin at that time, measured horizontally; GT and predictions farther are ignored
score_threshold: 0.3                 # operating point for statuses and per-sample counts
gt_class_map: {}                     # optional: ground-truth class -> class, applied before matching, e.g. {truck: car, bus: car, motorcycle: bicycle}
ranking_scope: per_frame             # per_frame | pooled: the order of the AP walk
gt_scope: connected_union            # connected_union | ego_only: the ground truth of a fused output
comm_range_m: 70.0                   # metres, horizontal: the range of connected_union
protocol: default                    # default | legacy: a preset of ranking_scope and gt_scope; not copied into metrics.json
```

`protocol: legacy` sets `ranking_scope: pooled` and `gt_scope: ego_only`, the rules of v0.1.1 and earlier; `eval run --protocol legacy` does the same. A config that also sets either key to another value is an error, and so is a `--protocol` that differs from the file's `protocol`. `metrics.json` records the two keys it set, not `protocol`.

Unknown keys are errors. `display_threshold` not in `thresholds` is an error. `criterion: centre` without `thresholds` is an error: the default thresholds are IoU values.

## Geometry

All matching is in the scene world frame. A `body` box is placed with the agent pose at `time_us` through `lookup_pose` with `max_gap_us = 0`; a time that is not a pose sample is an error at validation.

**Yaw** of a world rotation `R` is the yaw of `R = Rz(yaw) @ Ry(pitch) @ Rx(roll)`, as `coperceive.validate` computes it.

**Footprint** of a box: the rectangle in the world XY plane with centre `(cx, cy)`, extent `length` along the box x axis and `width` along the box y axis, rotated by the yaw. Roll and pitch are ignored.

**BEV IoU** of two boxes: the area of the intersection of the two footprints divided by the area of their union. The intersection of two convex quadrilaterals is computed by clipping one against each edge of the other (Sutherland–Hodgman); its area by the shoelace formula. A union of area 0 gives IoU 0.

**Horizontal centre distance** is `hypot(cx_a - cx_b, cy_a - cy_b)` in the world frame.

**Yaw error** of a pair is the absolute difference of the two yaws wrapped into `[0, 180]` degrees.

Normative values, all in metres:

- Two identical 4 × 2 boxes: IoU `1.0`.
- A 4 × 2 box at the origin and the same box at `x = 2`: intersection 4, union 12, IoU `1/3`.
- A 4 × 2 box and a 2 × 4 box, both at the origin, both yaw 0: IoU `1/3`.
- A 4 × 2 box at yaw 0 and the same box at yaw 90°: the footprints are a 4 × 2 and a 2 × 4 rectangle, IoU `1/3`.
- A 4 × 2 box at the origin and a 4 × 2 box at `x = 4`: they touch along an edge, intersection 0, IoU `0.0`.
- A 4 × 2 box at the origin and a 1 × 1 box at `(0.5, 0.25)`: intersection 1, union 8, IoU `0.125`.
- Centre distance between boxes at `(0, 0, 0)` and `(3, 4, 10)` is `5.0`; `z` does not count.
- Yaw error between 10° and −10° is `20°`; between 170° and −170° is `20°`.

## Matching

Done per scene, per **output** of the scene (an `(agent_id, source)` pair that its rows or its record name, or that a scene without a record takes from the run: `docs/eval-spec.md` A.0), per `time_us`, per `category`. An output without a row is matched too: every ground-truth box of it that is not ignored is a miss. Ground truth is the agent's own `annotations` at that time.

0. Ground-truth categories are renamed through `gt_class_map` (a class not in the map keeps its name). Predictions are never renamed: a model that emits `car` for trucks is evaluated against ground truth that says `car` only when the map says so. For Griffin, the Griffin toolkit does this in code: `tools/griffin_data_converter/trans_kitti2nuscenes.py`, `obj_type_mapping` (`"truck": "car"`, `"bus": "car"`, `"motorcycle": "bicycle"`), and `projects/mmdet3d_plugin/datasets/griffin_dataset.py`, `class_names_nuscenes_mappings` (`'Truck': 'car'`, `'Bus': 'car'`), commit `9c02ba4a`.
1. Ground-truth boxes are **ignored** when `ignore_gt_visibility_below` is a number and the box's visibility is a number below it, or when `max_range_m` is a number and the box centre is farther than that from the agent body origin at that time. The distance is horizontal: `hypot` of the x and y differences in the world frame. A box exactly at `max_range_m` is kept. Predictions farther than `max_range_m` are ignored before matching.
2. Predictions are sorted by `score` descending; equal scores keep file order.
3. Each prediction in turn considers the ground-truth boxes of its category that are not yet matched, ignored ones included, and takes the best one under the criterion: the largest BEV IoU, or the smallest centre distance. The pair's threshold is the class's entry in `class_thresholds` or else the global `thresholds` entry, at the index of `display_threshold`.
   - If the best box is not ignored and passes the threshold (IoU `>=`, distance `<=`): **tp**, and the box is matched.
   - If the best box is ignored and passes the threshold: the prediction is **ignored**; the box stays unmatched.
   - Otherwise: **fp**.
4. A ground-truth box that is not ignored and was not matched is a **miss**.
5. Categories never cross: a pedestrian predicted as a cyclist is one `fp` and one `miss`.
6. Statuses and per-sample counts use predictions with `score >= score_threshold`; a prediction below it is written with status `below_threshold` and does not take a box.
7. AP is computed separately at every entry of `thresholds`, over every prediction regardless of `score_threshold`, by running steps 2–4 with that threshold.

Normative cases, one agent, one sample, criterion `centre`, thresholds `[2.0, 1.0]`, display 2.0, score threshold 0.3:

- One GT car at `(0, 0)`, one prediction car at `(1.5, 0)` score 0.9: at 2.0 `tp`; at 1.0 `fp` and the GT is a `miss`.
- One GT car, two predictions on it (0.9 at 0.2 m, 0.8 at 0.4 m): one `tp` (the 0.9) and one `fp`.
- One GT car, one prediction `truck` on top of it: `fp` and `miss`.
- One GT car with visibility 0.1, `ignore_gt_visibility_below: 0.5`, one prediction car on it: prediction `ignored`, GT `ignored`; `tp`, `fp` and `miss` are 0 and `ignored_gt` is 1.
- One GT car, one prediction car at 0.1 m with score 0.2: prediction `below_threshold`, GT `miss` at the operating point; AP at 2.0 is still `1.0`.

## Metrics

For one output (an `(agent_id, source)` pair):

- **Per sample** (`samples[]`, one row per pose time of the agent, in time order): `time_us`, `tp`, `fp`, `miss`, `ignored_gt`, `precision = tp / (tp + fp)` (null when the denominator is 0), `recall = tp / (tp + miss)` (null when 0).
- **Totals**: the sums over samples, plus `gt` (non-ignored ground-truth boxes) and `predictions` (all rows of the output), and the same `precision` and `recall` from the sums.
- **AP** per threshold per category, with two means: `mean` over every category that has an AP (the union of `run.json` `categories`, the agent's ground-truth categories after `gt_class_map`, and the predicted categories), and `mean_model` over the `run.json` `categories` that have an AP. A category with ground truth and no prediction is `0.0` in both; a category with no ground truth is `null` and enters neither.
  1. Take every prediction of that category in the scene with its status at that threshold (steps 2–4 above, ignoring `score_threshold`), in the order of `config.ranking_scope`: `per_frame` (the default) by time, earliest first, then by score descending within one time; `pooled` by score descending. Ties are in file order (`docs/eval-spec.md` A.5).
  2. Walk the list accumulating `tp_i` and `fp_i`; `recall_i = tp_i / n_gt`, `precision_i = tp_i / (tp_i + fp_i)`; ignored predictions are skipped.
  3. Make the precision envelope monotone from the right: `p'_i = max(precision_j for j >= i)`.
  4. `AP = Σ_i (recall_i − recall_{i−1}) · p'_i` with `recall_0 = 0`.
  5. The categories of the table are the union of `run.json` `categories`, the categories of the agent's ground truth and the categories the output predicted. A category with `n_gt = 0` in the scene (listed or predicted only) has AP `null` and does not enter the mean; it is never `0`. A category with ground truth and no prediction has AP `0.0`.
- **`tp_errors`** over the true positives at the operating point: `centre_m` (`mean`, `median`), `yaw_deg` (`mean_abs`), `size_m` (`length`, `width`, `height`, each the mean absolute error), `iou_bev` (`mean`). All null when there is no true positive.
- **`cooperative`** counts (below).

Normative AP values:

- One GT, one `tp` at any score: `1.0`.
- One GT, one `fp` with a higher score than the one `tp`: `0.5`.
- One GT, one `tp` with a higher score than one `fp`: `1.0`.
- Two GT, one `tp`, no `fp`: `0.5`.
- A category with ground truth and no prediction: `0.0`; a category with no ground truth: `null`.

### Pooled AP

The AP in `metrics.json` is per scene and is a diagnostic. The headline AP of a run, per output `(agent_id, source)` and per class, pools every detection across scenes into one curve. Under `ranking_scope: per_frame` (the default) the detections are not sorted over the whole list, following OpenCOOD's default, which sorts them only locally ([OpenCOOD README](https://github.com/DerrickXuNu/OpenCOOD), "Test the model"); under `pooled` they are sorted once, as KITTI does over its split ([Simonelli et al. 2019](https://arxiv.org/abs/1905.12365), Sec. 1). See `docs/eval-spec.md` A.5 and A.8. The pooled AP is: one precision/recall curve per class over the predictions of every evaluated scene of that output, with `n_gt` summed over the scenes.

1. Take, for every evaluated scene in scene-id order, the prediction rows of the output and the category from `matches.parquet` with their `status_at_<i>` (below) for the threshold, in `boxes.parquet` row order; concatenate them. `n_gt` is the sum over those scenes of the output's non-ignored ground-truth boxes of the category (`gt` rows with a status other than `ignored`).
2. Order the list: under `pooled`, sort by score descending with a stable sort (ties keep scene order, then file order); under `per_frame`, order each scene's part by time, then by score descending within one time, and keep the scenes in scene order with no sort over the whole list. Then walk, envelope and area as in steps 2–4 of **AP**. A class whose pooled `n_gt` is 0 has no pooled AP (`null`, rendered `n/a`); a class with ground truth and no prediction has `0.0`.
3. The pooled **mAP** at a threshold is the mean over the classes that have a pooled AP. The classes are the union, over the pooled scenes, of the categories of their `ap` tables.
4. Pooling over several outputs (the `all` row of `eval report`) is the same rule over the rows of every output: `n_gt` and the records are summed over outputs too. `recovered` and `lost_by_fusion` are the exception: they belong to an agent and are the same on each of its outputs (§Cooperative views), so that row takes them once per scene and agent.
5. Every pooled scene must have been evaluated with the same config. A run whose `metrics.json` files carry different `config` objects is refused by `eval report`, `eval compare` and the robustness sweep.

Normative case: two scenes, each with one ground-truth car. Scene A has one `tp` at score 0.9; scene B one `fp` at 0.8 and one `tp` at 0.7. Pooled, `n_gt = 2` and the walk is tp, fp, tp: precisions 1, 1/2, 2/3 at recalls 1/2, 1/2, 1; the envelope is 1 at recall 1/2 and 2/3 at recall 1; AP `= 1/2 · 1 + 1/2 · 2/3 = 5/6 ≈ 0.833`. The mean of the per-scene APs (1.0 and 0.5) would be 0.75; that number is not reported anywhere.

## Cooperative views

Computed per ground-truth box of agent X at time t, written on its `gt` row in `matches.parquet` and counted per output in `metrics.json`:

| Column | Meaning |
| --- | --- |
| `status_single` | The box's status under X's `single` output; null when the scene has no `single` output for X. |
| `status_fused` | The same under X's `fused` output; null when absent. |
| `seen_by_other_gt` | True when another agent annotates the same object at t: a shared track id (`scene.objects`), else a `computed` pair from `coperceive.assoc.associate` with `max_center_m = 2.0`, `size_fraction = 0.5`, `max_gap_us = 0`. |
| `other_kind` | `shared_track`, `computed`, or null. |
| `other_agent_tp` | True when the other agent's `single` output has a `tp` on that other box at t. Null when there is no other box or no other `single` output. |

Counts in `cooperative` for an output `(X, source)`, over X's ground-truth boxes with a non-null `status_single` and `status_fused`:

- `recovered`: `status_single = miss` and `status_fused = tp`.
- `lost_by_fusion`: `status_single = tp` and `status_fused = miss`.
- `only_other_agent`: `status_single = miss` and `other_agent_tp` true.
- `nobody`: `miss` on every non-null status of X and `other_agent_tp` is not true.
- `recovery_rate = recovered / (recovered + boxes that are miss under both)`; null when the denominator is 0.

These four are the same numbers for the `single` and `fused` outputs of one agent; they are reported on both.

## `matches.parquet`

One row per prediction and one per ground-truth box of every evaluated output, in this order: outputs in the order of `docs/eval-spec.md` A.0 (those with rows first, by their first row in `boxes.parquet`), then time, then `gt` rows before `prediction` rows, then file order.

| Column | Type | Null | Meaning |
| --- | --- | --- | --- |
| `kind` | string | no | `gt` or `prediction`. |
| `agent_id`, `source`, `time_us`, `category` | as in `boxes.parquet` | no | |
| `row` | int64 | yes | For a prediction, its row index in `boxes.parquet`; for GT, its row index in `annotations.parquet`. |
| `score` | float64 | yes | Null for GT. |
| `track_id` | string | yes | |
| `visibility` | float64 | yes | GT only. |
| `status` | string | no | `tp`, `fp`, `miss`, `ignored`, `below_threshold` (predictions only). |
| `pair_id` | int64 | yes | Shared by a `tp` prediction and its GT; unique within the file. |
| `iou_bev`, `centre_error_m`, `yaw_error_deg` | float64 | yes | Of the pair; null otherwise. |
| `cx`, `cy`, `cz`, `length`, `width`, `height`, `qw`, `qx`, `qy`, `qz` | float64 | no | The box in the **world** frame. |
| `status_single`, `status_fused`, `other_kind` | string | yes | GT only. |
| `seen_by_other_gt`, `other_agent_tp` | bool | yes | GT only. |
| `status_at_<i>` | string | yes | Predictions only, one column per entry of `config.thresholds` (`i` is its index: `status_at_0`, `status_at_1`, …): the prediction's status in the AP pass at `thresholds[i]` (§Matching step 7, `score_threshold` ignored): `tp`, `fp` or `ignored`. Null on GT rows. These let a reader build the pooled curve from the files without re-matching. |
| `gt_row_at_<i>` | int64 | yes | Predictions only, one column per entry of `config.thresholds`: the `annotations.parquet` row of the ground-truth box the prediction was paired with in the AP pass at `thresholds[i]`, null when it was not a `tp` there. Null on GT rows. A breakdown bins a true positive by this box (`docs/eval-spec.md` A.11). |

The spec columns above `status_at_<i>` come first and are the same for every config; a reader that asks for them alone (the viewer) sees the same table whatever `thresholds` is.

## `metrics.json`

```json
{
  "format": "coperceive-eval",
  "format_version": 1,
  "run_id": "det-v1",
  "scene_id": "Town03-000",
  "created_utc": "2026-10-17T12:00:00Z",
  "coperceive_version": "0.0.0",
  "config": { "criterion": "iou_bev", "thresholds": [0.5, 0.7], "display_threshold": 0.5,
              "class_thresholds": {}, "ignore_gt_visibility_below": null, "max_range_m": null,
              "score_threshold": 0.3 },
  "outputs": [
    {
      "agent_id": "vehicle",
      "source": "single",
      "samples": [ { "time_us": 1118500000, "tp": 40, "fp": 3, "miss": 15, "ignored_gt": 0,
                     "precision": 0.9302325581395349, "recall": 0.7272727272727273 } ],
      "totals": { "tp": 0, "fp": 0, "miss": 0, "ignored_gt": 0, "gt": 0, "predictions": 0,
                  "precision": null, "recall": null },
      "ap": { "0.5": { "car": 0.91, "pedestrian": null, "mean": 0.91 },
              "0.7": { "car": 0.62, "pedestrian": null, "mean": 0.62 } },
      "tp_errors": { "centre_m": { "mean": null, "median": null }, "yaw_deg": { "mean_abs": null },
                     "size_m": { "length": null, "width": null, "height": null }, "iou_bev": { "mean": null } },
      "cooperative": { "recovered": 0, "lost_by_fusion": 0, "only_other_agent": 0, "nobody": 0,
                       "recovery_rate": null }
    }
  ]
}
```

Threshold keys are the shortest `repr` of the float (`"0.5"`, `"2.0"`). Numbers are plain JSON numbers; absent values are `null`, never `NaN`.

`coperceive eval run` and `coperceive model run --evaluate` also write an optional top-level `preset` beside `config`: the same `{"id", "sha256"}` object as in `evaluation.json`, or `null` when no evaluation preset was named. It is never inside `config`, so two scenes with equal configs still pool and a stored config still decides the protocol label. A file without the key (written before v0.2, or by a library call to `evaluate_run` that did not ask for it) records no evaluation preset. `eval report` prints `evaluation preset: <id> (sha256 <hash>)` after the `protocol:` line when every evaluated scene records the same preset, and `evaluation preset: mixed (...)` when they differ.

`eval run` also writes `scene_preparation`, with the digests of [the recorded scene](#the-recorded-scene): `{"scored_on": {"sensors", "labels"}, "boxes_from": {"sensors", "labels"} or null}`. `scored_on` is the scene as it was when it was scored; `boxes_from` is the scene the boxes were computed from, `null` when `boxes.parquet` does not record it. A file written before v0.2 has no such key.

`coperceive eval report <run_id>` prints, for a scenes root, a `protocol:` line (`docs/eval-spec.md` A.12), then a main table with one row per scene and output (`scene`, `agent`, `source`, `gt`, `predictions`, `tp`, `fp`, `miss`, `precision`, `recall`, then per threshold `mAP@<t> (BEV) all` — the pooled mean over every class with ground truth — and `mAP@<t> (BEV) model` — the pooled mean over `run.json` `categories` — then `recovered`, `lost_by_fusion`), one `all` row per output pooling its scenes, and an `all` row over everything; then, after a blank line, a per-class table (`agent`, `source`, `class`, `AP@<t> (BEV)` per threshold) with the pooled AP per class per output and for `all`. The pooled values are §Metrics "Pooled AP". `coperceive eval compare <a> <b>` prints the same tables with `b − a` deltas over the rows both runs share, `n/a` where a row is missing on one side, and a footer `rows: N shared, N only in <a>, N only in <b>`.

## HTTP

All GET, read-only, under the same token and `root_path` rules as the other routes. Paths are confined to the predictions root.

| Path | Body |
| --- | --- |
| `/api/scenes/{scene_id}/predictions` | `{ "runs": [ { "run_id", "run": <run.json>, "evaluated": bool, "config": <config or null>, "preset": <{ "id", "sha256" } or null>, "outputs": [ { "agent_id", "source", "totals", "ap", "cooperative" } ] } ] }` — every run whose `<scene_id>/boxes.parquet` exists; `evaluated` is whether `metrics.json` exists; `preset` is the evaluation preset that `metrics.json` records beside its config, null when it records none or the scene is not evaluated. |
| `/api/scenes/{scene_id}/predictions/{run_id}/frame?time_us=&compare=` | `{ "run_id", "time_us", "display_threshold", "score_threshold", "rows": [ <row> ], "compare": <same object for the other run, or null> }`. A `<row>` is the `matches.parquet` row at that time plus `center: [x, y, z]`, `size_lwh: [l, w, h]`, `pose: {qw..tz}` and `lines: [...]` (the 24-vertex edge list the frame route already uses for boxes). For a scene the run is not evaluated on, `rows` are the run's own boxes with the status `unscored`, null in every column about a comparison, and null thresholds. 404 when the run is missing, or with `compare` when either has no `metrics.json` for the scene. |
| `/api/scenes/{scene_id}/predictions/{run_id}/series?compare=` | `{ "run_id", "outputs": [ { "agent_id", "source", "times_us": [], "tp": [], "fp": [], "miss": [], "precision": [], "recall": [] } ], "compare": <same or null> }`, straight from `metrics.json` `samples`. |
| `/api/scenes/{scene_id}/predictions/{run_id}/box-comparison?compare=` | The box comparison of `run_id` (side `a`) and the required `compare` run (side `b`) on this scene: the document of [box-comparison.schema.json](box-comparison.schema.json), described in [Evaluate](../eval.md#two-runs-on-one-scene-box-by-box). Built from the two runs' stored outcomes; the scene is not opened. 400 for an id that fails the scene-id rule and for two evaluations with different threshold lists or protocols (the body's `detail` is the sentence `eval compare` prints); 404 when a run or its `metrics.json` for the scene is missing. |
| `/api/predictions/{run_id}/failures?group_by=&named_list=&against=&top=&weights=&latency_run=&distance_bins=&visibility_bins=&pose_bins=&timing_bins=` | `{ "failures", "notes", "against_without_agent" }`: `failures` is the document `coperceive eval failures RUN --from-scores --json` prints with the same flags (`named_list` is `--list`, `weights` the JSON text of a `--weights` file), over the scenes of the library; `notes` are the `note:` and `warning:` lines the command prints on standard error; described in [the viewer's Failures section](../viewer.md#failures). Built from the run's stored outcomes and, for the `pose_disagreement` and `timing_gap` causes, each evaluated scene's pose and box tables; point data is never read. 400 for a run id that fails the name rule and for a request the command refuses (the body's `detail` is its message); 404 when the run is missing or has no evaluated scene in the library; 422 for an unknown parameter. |

`POST /api/scenes/{scene_id}/export/bev` and `coperceive export bev` take an optional `run_id` (`--run`) and draw the prediction rows at that sample with the status colours and styles below, on top of the ground-truth boxes.

## Colours and styles

On the data layer, with bloom, like the ground-truth wires. Style is the primary cue; colour is the second; the legend names each status.

| Status | Colour | Line |
| --- | --- | --- |
| `tp` | `#1FA3A3` | solid |
| `fp` | `#E0A431` | dashed, 0.6 m dash, 0.3 m gap |
| `miss` (a GT row) | `#8E6CEF` | dotted, 0.15 m dash, 0.3 m gap, drawn 1.5× thicker |
| `ignored`, `below_threshold` | `#6B6B6B` | solid, thin, 50% opacity |
| `unscored` (compared with nothing: a run that is not evaluated, or a live detector; never in `matches.parquet`) | `#3E8EDE` | dashed, 1.2 m dash, 0.2 m gap |

A matched GT box (`pair_id` set) is drawn at 40% opacity in its usual colour so the `tp` wire reads on top. `#DE3B21` stays the playhead and Play. In compare mode, run B uses the same colours with the dash pattern shifted by half a period and a `B` tag in the inspector.
