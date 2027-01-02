# Evaluate

`coperceive predictions import` puts a model's boxes next to a directory of schema 1 scenes. `coperceive eval run` matches them to the ground truth of each scene and writes a match table and a metrics file. `coperceive eval report` and `coperceive eval compare` print those files as one Markdown table. The viewer and the bird's-eye figure read the same two files. The contract is [the predictions spec](spec/predictions.md); the decision is [ADR 0010](adr/0010-eval-predictions.md). Nothing is written into a scene directory.

```bash
coperceive predictions import boxes.jsonl --run det-v1 --root /path/scenes --score-note "sigmoid of the class logit"
coperceive eval run det-v1 --root /path/scenes
coperceive eval report det-v1 --root /path/scenes
coperceive eval compare det-v1 det-v2 --root /path/scenes
```

## Format

Predictions are a sidecar root keyed by run and scene:

```text
<predictions root>/
  <run_id>/
    run.json
    <scene_id>/
      boxes.parquet          the model's boxes
      matches.parquet        written by eval run
      metrics.json           written by eval run
```

The predictions root is `<scenes root>/predictions` when that directory holds a child with `run.json`. `--predictions` names another directory, for `predictions import`, `eval`, `export bev` and `serve`. A run id and a scene id follow the scene-id rule: not empty, not `.` or `..`, no slash or backslash, no leading dot. Every path a command opens is resolved and has to stay under the predictions root.

`run.json` says what the run is: `format` (`coperceive-predictions`), `format_version` (`1`), `run_id`, `model`, `created_utc`, `score_note`, `categories`, `sources`, and an optional `notes`. `score_note` is required and says what `score` is, in the same way `clock.scale_note` says what a timestamp is. `categories` lists every class the model can emit, in the ground-truth vocabulary, so a class with ground truth and no prediction still gets an AP of 0. `sources` maps each `source` value to a one-line description; `single` and `fused` are the conventional names. A fused output is not a separate agent. It is `agent_id = vehicle, source = fused`, in that agent's frame.

`boxes.parquet` has one row per box: `agent_id`, `source`, `time_us`, `category`, `score`, `track_id` (nullable), `cx`, `cy`, `cz`, `length`, `width`, `height`, `qw`, `qx`, `qy`, `qz`, `frame`. `time_us` has to be a pose time of that agent; `frame` is `body` or `world`; the quaternion is a unit quaternion within 1e-6; every number is finite. Extra columns are ignored. The full table with Arrow types is in [the spec](spec/predictions.md#boxesparquet).

## Import

`coperceive predictions import <file> --run <run_id> --root <scenes> --score-note TEXT` reads a JSON lines file (one object per box with the column names above) or a Parquet file with those columns. A `scene_id` column names the scene per row. Without it, `--scene` names the one scene for every row. `--model` is free text. `--categories a,b` replaces the default, which is the set of categories seen. `--source-note NAME=TEXT` gives a source its description; a source without one gets `imported`. `--predictions` writes under another root. `--force` overwrites a scene that already has `boxes.parquet`. With `--scene` and a file without a row, the scene gets an empty `boxes.parquet`, the result of a model that found nothing; whose output that is gets recorded when the scene has one agent and `--source-note` names the source ([the rule](spec/predictions.md#import)). Every import writes `run.json` again from its own flags, so an import for one more scene of a run repeats `--model`, `--score-note`, `--categories` and every `--source-note`.

`--scene` and every `scene_id` value pass the scene-id rule before anything under the scenes root is opened. Then every row is checked against its scene: the agent exists, `time_us` is a pose time of that agent, `source` is a known source, the numbers are finite, the quaternion is a unit quaternion, `frame` is `body` or `world`. The first failing row is reported with its file row number, in one line on stderr, exit 1, and nothing is written. After the checks the command writes `run.json` and one `boxes.parquet` per scene and prints `wrote <path>` and `scenes N rows M`.

A training script can skip the file: `coperceive.evaluation.predictions.write_run(root, run_id, meta, rows)` takes a `RunMeta` and an iterable of `PredictionBox` (each with a `scene_id`), groups them by scene and writes the same layout. The same validation runs.

## Config

`eval run --config eval.yaml` reads a YAML file. Without one these defaults apply, and the config in use is copied into `metrics.json` under `config`, with every key present, so a number is never read without the rules that produced it.

```yaml
criterion: iou_bev                   # iou_bev | centre
thresholds: [0.5, 0.7]               # IoU for iou_bev, metres for centre
display_threshold: 0.5               # one of thresholds; the one statuses are stored at
class_thresholds: {}                 # class -> list of the same length, e.g. {pedestrian: [0.25, 0.5]}
ignore_gt_visibility_below: null     # a number drops ground truth below it; null visibility is kept
max_range_m: null                    # a number drops ground truth and predictions farther from the agent body origin
score_threshold: 0.3                 # the operating point for statuses and per-sample counts
ranking_scope: per_frame             # per_frame | pooled: the order of the AP walk
gt_scope: connected_union            # connected_union | ego_only: the ground truth of a fused output
comm_range_m: 70.0                   # metres, horizontal: the range of connected_union
protocol: default                    # default | legacy: see "Reproduce v0.1.1 numbers"
```

`thresholds` are strictly increasing for `iou_bev` and strictly decreasing for `centre`. With `criterion: centre` the `thresholds` key is required: the default list is IoU values. An unknown key, a `display_threshold` that is not one of `thresholds`, or a class list of the wrong length is an error that names the key.

### Reproduce v0.1.1 numbers

v0.1.2 scores the same predictions under another protocol than v0.1.1, so its AP differs (see the changelog). One switch brings back the old rules, in the config or on the command line:

```yaml
protocol: legacy                     # ranking_scope: pooled, gt_scope: ego_only
```

```bash
coperceive eval run <run_id> --root <scenes> --protocol legacy
```

`eval report` then heads the tables with `protocol: legacy (pooled, ego-only)`, the label a run evaluated by v0.1.1 has, and `eval compare` sets the two side by side. On the demo run (`coperceive demo create`), every count, precision, recall and AP of `metrics.json` and of `eval report` equals v0.1.1's as v0.1.1 computes it on Python 3.12 or later. A mean of APs is now summed with `math.fsum`, so it is the same on every Python version; v0.1.1 summed with the built-in `sum`, which Python 3.12 changed, so v0.1.1 on Python 3.11 can print a mean that differs in the last bit. `tests/test_eval_legacy_protocol.py` checks this against values written by the v0.1.1 code. It checks the same for the cooperative test scene, which has a `fused` output.

The switch restores the protocol, not the defects v0.1.2 fixed. These still differ from v0.1.1 under `protocol: legacy`:

- the BEV IoU of a pair, in the last bits (`tp_errors.iou_bev`; at most 6e-16 on both test runs);
- the bottom `all` row of `eval report` and `eval compare`, which counts `recovered` and `lost_by_fusion` once per agent and merges the outputs in a fixed order. On the cooperative test scene its mAP is 0.343 where v0.1.1 printed 0.310, and `recovered` is 1 where it printed 2;
- every AP of `eval compare --by`, now the AP of the bin;
- the ground truth of scenes and agents with no prediction, which now counts.

## Evaluation presets

An evaluation preset is a named, locked rule set. It fixes every key of the config above, so two people who name the same preset score under the same rules, and the result says which one it was. (The word "preset" on its own means a dataset download preset, as in `coperceive download griffin --preset dev`; this page always says "evaluation preset".)

```bash
coperceive eval presets list
coperceive eval presets show griffin-25m-acceptance-iou-v1
coperceive eval run <run_id> --root <scenes> --preset griffin-25m-acceptance-iou-v1
```

| Evaluation preset | What it is |
| --- | --- |
| `coperceive-default-v1` | The defaults above. |
| `coperceive-legacy-v1` | The defaults under `protocol: legacy`: pooled ranking, each output against its own agent's ground truth. |
| `griffin-25m-acceptance-iou-v1`, `-iou-mapped-v1`, `-centre-v1`, `-centre-mapped-v1` | The four rule sets of the Griffin acceptance table in [Run a model](models.md#expected-map-per-evaluation-config): within 50 m, operating point 0.4, pooled ranking, own-agent ground truth; BEV IoU or centre distance, ground-truth classes as labelled or mapped. The table's page does not state the ranking and ground-truth scopes. They were inferred from the date in the name of the folder that holds the documented runs, then checked on 2026-12-21 by scoring those runs' stored boxes again under the four presets, which reproduced the table. That check is recorded in the pull request that added the presets, not in a repository file, and `eval presets show` says so for each value. |
| `opencood-style-v1` | The defaults with OpenCOOD's three IoU thresholds, 0.3, 0.5 and 0.7. A declared approximation of OpenCOOD's evaluation, not that evaluation. |

`eval presets show <id>` prints every locked value with its source, or with `unverified` and what would settle it. It also prints two things a config file cannot hold:

- **Requirements**: the dataset, split, classes, noise setting and lowest prediction score the rule set assumes. The evaluator cannot enforce them, so `eval run --preset` compares each declared one with what `run.json` records and reports the result ([Requirements against the run](#requirements-against-the-run)).
- **Deviations**: where a preset differs from the protocol it approximates. `opencood-style-v1` applies no rectangular range, for example, because the config has a radius only. The list holds the differences this repository documents and ends by saying what it does not cover; it is not a full comparison with the other code.

`--json` on `list` and `show` prints the same as JSON. `show --json` prints one object:

| Key | Value |
| --- | --- |
| `id`, `title`, `summary` | Text. |
| `sha256` | The preset hash: 64 hex digits. |
| `approximates` | The outside protocol the preset stands in for, or `null` for Coperceive's own rules. |
| `config` | The locked config, every key, as `metrics.json` stores it. |
| `config_sha256` | The hash of `config` alone, equal to `config_sha256` in `evaluation.json`. |
| `requirements` | `dataset`, `split`, `noise` (text or `null`), `classes` (list of text or `null`), `min_prediction_score` (number or `null`). `null` is "not declared". |
| `sources` | `config` and `requirements`: per key, `{"source": text or null, "unverified": text or null}`, at least one of them text. `config` has every config key, `requirements` the declared ones. |
| `deviations` | List of text; empty for Coperceive's own rules. |

`list --json` prints `{"format": "coperceive-eval-preset-list", "format_version": 1, "presets": [...]}`, with one such object per preset, in the order of `list`.

**What is recorded.** `eval run` writes `"preset": {"id": ..., "sha256": ...}` beside `config` in `evaluation.json` and in every `metrics.json`, never inside `config`. Without `--preset` the value is `null`, also when your own config happens to equal a preset's: nothing is guessed. A result written before v0.2 has no `preset` key and reads the same way. `config` and `config_sha256` are exactly what the equivalent `--config` run writes. `eval run --preset` prints `evaluation preset: <id> (sha256 <hash>)` after its `evaluated N skipped M errors E` line and any error and warning lines, and `eval report` prints the same line under the protocol line when the run records one.

**With other flags.** `--preset` takes the preset's config as it is. It wins over the protocol a model run recorded in `run.json`, as `--protocol` does. `--protocol` and `--config` may repeat what the preset locks. If one says something else, `eval run` stops before scoring, names both values, and says which flag to drop. A config file is compared as resolved, on every key: a key the file does not state takes its default. A partial file therefore agrees with a preset only where the defaults agree too. A file with only `max_range_m: 50` and `score_threshold: 0.4`, such as `docs/release/griffin-eval.yaml`, is refused beside a Griffin preset, because its `ranking_scope` and `gt_scope` resolve to the defaults and the preset locks `pooled` and `ego_only`.

**Locked.** The hash is the SHA-256 of the preset's id, config and requirements as JSON with sorted keys and no spaces. A shipped preset never changes under its id: a test pins every hash, and a different rule set gets a new id such as `-v2`. Presets are built in; for rules of your own, write a config file. The decision is [ADR 0025](adr/0025-evaluation-presets.md).

### Requirements against the run

A recorded preset says which rules were asked for. Whether the run is the kind of run those rules assume is a separate question, and `eval run --preset` answers it as far as `run.json` allows. For each requirement the preset declares it prints one line with one of three results:

```text
evaluation preset: griffin-25m-acceptance-iou-v1 (sha256 <hash>)
requirement dataset griffin-25m: not reported (run.json has no field that names the dataset)
requirement split val: not reported (run.json has no field that names the split)
requirement classes car/bicycle/pedestrian: matches (run.json categories: car, bicycle, pedestrian)
requirement noise none: not reported (run.json records no provenance.eval_noise and no perturbation that turns anything on)
requirement min prediction score 0.05: not reported (run.json has no field for the lowest prediction score the run kept)
```

- `matches`: `run.json` records the value the preset declares.
- `contradicts`: `run.json` records another value. The run is still scored, and a line starting `warning:` names the requirements and says what to do: score a run that meets them, or name another evaluation preset. The line ends with the command that makes a contradiction an error, `coperceive eval run --preset <id> --strict-requirements`.
- `not reported`: `run.json` records nothing to compare with. Nothing is guessed, so this is neither a pass nor a failure.

What can be compared today:

| Requirement | Compared with | Result |
| --- | --- | --- |
| `classes` | `run.json` `categories`, as a set (the order does not matter) | `matches` or `contradicts`. An empty list, as an import of a file without rows writes, names no class and is `not reported`. |
| `noise` | `run.json` `provenance.perturbation` and `provenance.eval_noise` | The label `none` is contradicted by a recorded perturbation that turns anything on (a field that is not null, zero or empty; `seed` and the spec's own `format` and `format_version` do not count, and a nested block, such as the faults per agent under `agents`, counts only when a value inside it is on). Otherwise `eval_noise`, the text a plugin reports about its own inputs, is compared with the label. A run with neither, such as an imported run, is `not reported`. |
| `dataset` | nothing | Always `not reported`: no run and no scene records a dataset name. |
| `split` | nothing | Always `not reported`: no run and no scene records a split. The scenes that were scored are listed in `evaluation.json` as `evaluated`. |
| `min_prediction_score` | nothing | Always `not reported`: `run.json` has no common field for the lowest score a run kept. A plugin's own option, such as a minimum score, is not read as one. |

The labels are the preset's own words (`griffin-25m`, `val`, `none`) and are never renamed.

`--strict-requirements` turns `contradicts` into an error: `eval run` stops before scoring, exits 1, and says which requirement the run contradicts and what `run.json` records. The preset line and every requirement line are still printed first, so the report is the same with and without the flag; only the scoring is missing. `not reported` is never an error. The flag needs `--preset`, and only `eval run` has it: `model run --evaluate --eval-preset` and `robustness sweep --preset` always score, with the warning.

The results are also written to `evaluation.json` as `preset_requirements`, beside `preset`: one object per declared requirement with `requirement`, `declared`, `result`, `recorded` (what `run.json` holds, or `null`) and `detail` ([Predictions, `evaluation.json`](spec/predictions.md#evaluationjson)). A run scored without a preset has no such key. A run that `--strict-requirements` refused keeps the results in its record (`evaluation.json`, or `evaluation.failed.json` when an earlier scoring is kept): `status` is `failed`, `error` holds the message, `preset` is `null` because nothing was scored under it, and `preset_requirements` lists what the refusal rests on. `coperceive model run --evaluate --eval-preset <id>` prints and records the same as `eval run --preset`; `coperceive robustness sweep --preset <id>` records them in each cell's `evaluation.json` ([Robustness sweeps](robustness.md#evaluation-preset)).

### Comparing runs scored under different presets

`eval compare` warns when two runs differ in evaluation preset: another id, the same id with another hash, a preset on one run only, or a run whose scenes do not all record the same one. The line starts with `warning:`, names both runs with their preset ids and the start of each hash, and says what to do: run `coperceive eval run --preset <id>` again on both runs with one evaluation preset.

```text
warning: runs 'det-v1' and 'det-v2' were scored under different evaluation presets (det-v1: griffin-25m-acceptance-iou-v1 sha256 <12 hex digits>; det-v2: griffin-25m-acceptance-iou-mapped-v1 sha256 <12 hex digits>); the differences below include the effect of that. To compare like with like, run `coperceive eval run --preset <id>` again on both runs with one evaluation preset
```

The warning comes beside the existing checks and replaces none of them. Runs with different threshold lists or protocols are still refused, so only presets that share both can reach the warning, for example `griffin-25m-acceptance-iou-v1` beside `griffin-25m-acceptance-iou-mapped-v1`. The `note:` that names every config key that differs is still printed, before the warning. With three or four runs, each later run is set against the first, as for the note. The viewer's Compare menu shows a warning in the same words for the two runs on the scene it shows, from that scene's presets alone (so it misses a `mixed` run whose other scenes differ), and also for a pair this command refuses, since the menu checks only the protocol label; the app's New evaluation offers the cluster's presets for the job's scoring step ([Viewer](viewer.md), [Evaluate a model on the HPC from the app](guides/evaluate-on-hpc.md)).

`compare.json` gains two optional keys. `run_presets` lists, per run, the presets its scored scenes record (`{"run": "det-v1", "presets": [{"id": ..., "sha256": ...}]}`; `null` stands for scenes scored without one) and is written when at least one run records a preset, also when all of them record the same one: the paper export reads the preset for its breakdown captions from this key alone. `warnings` holds one object per warning: here `kind` (`evaluation_preset_differs`), `runs`, `difference` (`id`, `sha256`, `missing` or `mixed`) and `message`, the printed line. Two runs scored under the same preset get no warning, and their two-run table is the text it would be without presets. A comparison of runs scored without any preset writes neither key: its `compare.json` and its Markdown are what they were before presets existed.

### Comparing runs of a scene that was prepared again

Two runs of a scene can be compared only while it is the same scene. `eval run` records in every `metrics.json` the scene it scored on and the scene the boxes were computed from ([the recorded scene](spec/predictions.md#the-recorded-scene)). `eval compare` prints a `warning:` line for two runs that differ there on a scene both have, and names the scenes:

- **Scored on different preparations** (`scored_on`): the scene, or only its labels, changed between the two scorings. When only the labels changed, or the boxes record no scene, run `coperceive eval run` again on both runs, as the line then says. Otherwise see the next point: `eval run` refuses boxes of the earlier scene.
- **Boxes computed from different preparations** (`boxes_from`): the models did not see the same sensor data, poses, calibration or manifest. Run the model of the older run again with `--force`, and score it again.
- **Not recorded for both** (`unrecorded`): one of the runs was imported, or an earlier version made or scored it, so it is not known.

When neither run records it, nothing is printed. In `compare.json` these are entries of `warnings` with the `kind` `scene_preparation_differs`; each is printed beside the preset warning above and refuses nothing. `eval contribution report` and `eval failures --against` print the same lines on standard error, `eval budget` holds them in its `warnings`, and the box comparison of two runs holds them in `notes`, which the viewer's model comparison shows.

## Matching rules

Matching is done per scene, per output (an `(agent_id, source)` pair that the scene's rows or its record of the outputs the model was asked for name; without a record, also the run's other outputs whose agent is in the scene: [What the evaluator computes](eval-spec.md), A.0), per pose time, per category. The ground truth is that agent's own annotations at that time, except for a `fused` output under the default `gt_scope: connected_union`, which is scored against the union of the connected agents' observed boxes ([What the evaluator computes](eval-spec.md), A.4). Everything is placed in the world frame first: a `body` box with the agent pose at `time_us`, with no interpolation. The footprint of a box is its rectangle in the world XY plane, rotated by the yaw of its world rotation; roll and pitch are ignored. BEV IoU is the area of the intersection of two footprints over the area of their union. Centre distance is the horizontal distance between the two centres.

In words:

1. A ground-truth box is ignored when `ignore_gt_visibility_below` is set and its visibility is a number below it, or when `max_range_m` is set and its centre is farther than that from the agent body origin at that time, measured horizontally (z does not count; a box exactly at the limit is kept). A prediction farther than `max_range_m` is ignored before anything else, including the score check.
2. Predictions are taken by score, highest first. Equal scores keep file order, so the same input gives the same result every time.
3. Each prediction looks at the ground-truth boxes of its own category that nobody has taken yet, ignored ones included, and picks the best one: the largest BEV IoU or the smallest centre distance. The threshold is the class's entry in `class_thresholds`, or else the global one, at the index of `display_threshold`. If the best box passes the threshold and is not ignored, the pair is a `tp` and the box is taken. If it passes and the box is ignored, the prediction is `ignored` and the box stays free. Otherwise the prediction is an `fp`.
4. A ground-truth box that is not ignored and was not taken is a `miss`.
5. Categories never cross. A pedestrian predicted as a cyclist is one `fp` and one `miss`.
6. Statuses and per-sample counts use predictions with `score >= score_threshold`. A prediction below it is written with status `below_threshold` and takes no box.
7. AP is computed at every entry of `thresholds`, over every prediction regardless of `score_threshold`, by running steps 2 to 4 again at that threshold.

The normative cases, with the numbers a test has to reproduce, are in [the spec](spec/predictions.md#matching) and [its geometry section](spec/predictions.md#geometry).

## What `eval run` writes

`matches.parquet` has one row per prediction and one per ground-truth box of every output: `kind` (`gt` or `prediction`), the output and time, `status`, `score`, `pair_id` shared by a `tp` and its ground truth, `iou_bev`, `centre_error_m` and `yaw_error_deg` of the pair, the box in the world frame, on ground-truth rows the cooperative columns `status_single`, `status_fused`, `seen_by_other_gt`, `other_kind`, `other_agent_tp`, and on prediction rows one `status_at_<i>` per entry of `thresholds`: the status of the AP pass at that threshold (`tp`, `fp` or `ignored`), which is what the pooled AP of `eval report` is built from.

`metrics.json` has the config and, per output: `samples` (one row per pose time with `tp`, `fp`, `miss`, `ignored_gt`, `precision`, `recall`), `totals` (the sums plus `gt` and `predictions`), `ap` per threshold per category with a `mean` over the categories that have one, `tp_errors` (centre, yaw, size and IoU over the true positives at the operating point), and `cooperative` counts. The categories in `ap` are the union of the run's `categories`, the categories in the agent's ground truth and the categories the output predicted. A category with no ground truth in the scene, whether listed or only predicted, has AP `null` and does not enter the mean; a category with ground truth and no prediction has `0.0`. Absent values are `null`, never `NaN`.

The cooperative counts are computed per box of the ground-truth set of agent X's `fused` output: X's own boxes and, under the default `connected_union`, the boxes connected agents added, which have no `single` status. For each box they use its status under X's `single` and `fused` outputs and whether another agent annotates the same object at that time (a shared track id, or else a computed pair whose 3D centre distance is within 2 m, or within half the longer box length when that is more). "Not found alone" means `miss` under `single`, or no `single` status because another agent added the box. The counts: `recovered` (not found alone, `tp` fused), `lost_by_fusion` (`tp` alone, `miss` fused), `only_other_agent` (not found alone, and the other agent's `single` output has a `tp` on it), `nobody` (not found alone, `miss` fused, and no other agent has it), and `recovery_rate = recovered / (recovered + not found alone and miss fused)`. A box ignored under either output counts in none of them ([What the evaluator computes](eval-spec.md), A.9). The four counts are the same numbers on the `single` and the `fused` output of one agent.

## CLI

`coperceive eval run <run_id> --root <scenes> [--predictions DIR] [--config FILE] [--preset ID] [--strict-requirements] [--scenes a,b]` evaluates every scene of the run that has `boxes.parquet`, or the listed ones, and prints `evaluated N skipped M errors E`. A scene that fails prints one `error\t<scene>: <reason>` line after that and the command exits 1 once every scene has been tried. Scoring a run again never costs the results it has: when the command fails, when a scene fails that did not before, or when none of the selected scenes has boxes, every file of the earlier scoring stays as it was, a line on stderr says so, and the reason is in `evaluation.failed.json` ([Predictions](spec/predictions.md#evaluationfailedjson)). `eval report` and `eval compare` then print a note and the earlier numbers. One such reason is `the run does not record whose output this scene lacks`: the scene has no box, and neither its file nor the run's other scenes say whose ground truth was missed. The message says what to do. Another is `the boxes belong to another preparation of this scene`: its sensor data, poses, calibration or manifest entries changed after the model ran, so run the model again with `--force`, or give `--root` the scenes the run used. When only the labels changed, the scene is scored on the labels it has now, with a `warning` line. Nothing is written for a scene that fails, so files of an earlier scoring of it stay; `eval report` and `eval compare` then print a `note:` line that names the scene. A class that appears in a scene's ground truth or predictions but not in `run.json` `categories` is evaluated anyway and prints one `warning\t<scene>: category '<name>' is not in run.json categories` line; warnings do not change the exit code. A missing predictions root, an unknown run or a missing config file is one line on stderr and exit 1.

`coperceive eval report <run_id> --root <scenes>` first prints the protocol the run was scored under (`protocol: ranking per_frame, ground truth connected_union (70 m)`, or `protocol: legacy (pooled, ego-only)` for a run evaluated before 2026-11-16), then one Markdown row per scene and output: `scene`, `agent`, `source`, `gt`, `predictions`, `tp`, `fp`, `miss`, `precision`, `recall`, per threshold `mAP@<t> (BEV) all` and `mAP@<t> (BEV) model` (every AP is a bird's-eye-view AP; under `criterion: centre` the label is `m (centre)`) (on a scene row, that scene's mean over the classes with ground truth and over the `run.json` classes), `recovered`, `lost_by_fusion`. Then come the headline rows, labelled `all`: one per output and a last one over every output. They sum the counts, recompute precision and recall from the sums, and take `mAP@<t>` from the **pooled** curve: every prediction of every scene of the output in one precision/recall walk per class, with the ground-truth count summed over scenes, then the mean over the classes that have ground truth. The order of that walk is the `ranking_scope` of the eval config. The default, `per_frame`, takes each scene's predictions frame by frame, by score within a frame, with no sort over the whole list: OpenCOOD, whose evaluation produced the published OPV2V numbers, sorts detections only within each frame by default, joins the frames without a sort and builds one curve over the test set, and its README says the OPV2V paper did not perform the global sort ([OpenCOOD README](https://github.com/DerrickXuNu/OpenCOOD), "Test the model"; the per-frame sort is the behaviour of OpenCOOD at commit `31ba160` as read by a separate session, [What the evaluator computes](eval-spec.md) A.5). **With `per_frame` the AP depends on the order of the frames**, as in OpenCOOD: the same detections visited in another frame order can give another AP. The order here is fixed and does not depend on file order: scenes by `scene_id` (plain string order), then sample time, earliest first; within one time, by score, then `agent_id`, `source` and row order. Whether this is the order in which OpenCOOD's test loader visits a dataset's frames is unverified, so a number can differ from OpenCOOD's on the same detections for that reason alone. `pooled` does not depend on frame order, except through equal scores. `pooled` sorts every prediction once, as KITTI does over its split ([Simonelli et al. 2019](https://arxiv.org/abs/1905.12365), Sec. 1). A `fused` output is scored against the boxes of every agent within `comm_range_m` (70 m) that a connected agent's LiDAR hits, following OPV2V and V2X-ViT, with the choices their papers leave open listed in [What the evaluator computes](eval-spec.md), A.4 (`gt_scope: connected_union`); `gt_scope: ego_only` scores it against its own agent's boxes. `eval compare` refuses two runs scored under different protocols. See [What the evaluator computes](eval-spec.md), A.2, A.4 and A.5. The pooled value is not the mean of the per-scene values (two scenes with APs 1.0 and 0.5 can pool to 0.833, see [the spec](spec/predictions.md#pooled-ap)). A second table lists the pooled AP per class and output, `n/a` for a class without ground truth. `recovered` and `lost_by_fusion` belong to an agent, not to an output, so the last `all` row counts them once per scene and agent. A run that has not been evaluated exits 1 with a line that says to run `eval run`, and so does a run whose scenes were evaluated with different configs: one headline needs one rule set. What every number means, and how it compares with the benchmarks' own definitions, is in [What the evaluator computes](eval-spec.md).

`coperceive eval compare <run_a> <run_b> [run_c] [run_d] --root <scenes>` compares two, three or four runs. With exactly two runs and no `--by`, the Markdown is the `b − a` table above: every row of either run is listed, a scene one run has not evaluated shows `n/a` across, as does a value that is `null` on either side, the `all` rows and the per-class table compare the shared rows only, and a footer counts the rows (`rows: 3 shared, 1 only in det-v1, 0 only in det-v2`). Three or four runs print one summary of each run's pooled totals and then each run's report.

`--by distance,occlusion,agents,class,scene` adds a breakdown section. `--json path` writes `compare.json` (schema [compare.schema.json](spec/compare.schema.json), format `coperceive-compare` version 1) and does not change the two-run Markdown on stdout. `--from-scores` reads `outcomes.json` written by `eval run`, or the match table alone when that file is absent, and does not reopen the scene. `--distance-bins 0,30,50` and `--visibility-bins 0.2,0.6` are the defaults.

Distance is the horizontal distance from the reference agent — the first agent in the scene, the same agent `CooperativeDataset` uses when no agent list is passed — to the box centre at that time. The default bins are `0-30m`, `30-50m` and `50m+`. Occlusion is the ground-truth `visibility` fraction: below 0.2 is `heavy`, below 0.6 is `partial`, and the rest of `[0, 1]` is `clear`. A null visibility is `unknown` and is never given a name. A number outside `[0, 1]` keeps the label `visibility:<value>`. The agent count is how many agents annotate the object at that time, including the annotating agent. The pairing is the cooperative gate (a shared track, or a computed pair within 2 m). When only the match table is available, a box another agent sees is `2+` rather than an exact count.

Nothing is matched again inside a bin: the AP pass is filtered ([What the evaluator computes](eval-spec.md), A.11). A true positive counts in the bin of the ground-truth box it was paired with in that pass, and is ignored in every other bin, neither a true nor a false positive there. A false positive counts in its own distance, class and scene bin, and in every occlusion and agent-count bin, since an unmatched box has no visibility or agent count of its own. Average precision is then the walk of `eval report` on what is left, in the order of the run's `ranking_scope`, so a bin's AP lies in `[0, 1]`. A bin with no ground truth says `no objects` and its AP is null. It is not 0. Every AP is shown with `n_objects`, the number of non-ignored ground-truth boxes in the bin.

The per-object table in `compare.json` uses a ground-truth key `gt:<scene>:<agent>:<time_us>:<annotation row>` that does not include the run, and a false-positive key `fp:<run>:<scene>:<agent>:<source>:<time_us>:<prediction row>`. Each ground-truth object carries `tp`, `fn` or `ignored` per run and output, with the pair's IoU and centre error. `eval run` writes `outcomes.json` beside `metrics.json` so the desktop can take the fast path.

`coperceive eval budget <run> <run> ... --root <scenes> --out <folder>` sets the accuracy of two or more evaluated runs beside the measured bytes per frame their agents sent: a table, a document and a plot. It refuses runs whose numbers cannot be compared, as `eval compare` does, and runs that were not scored on the same frames. The guide is [Communication budget](guides/communication-budget.md).

### Two runs on one scene, box by box

`coperceive eval compare <run_a> <run_b> --root <scenes> --box-comparison <scene_id> <path>` also writes the box comparison of that one scene: format `coperceive-box-comparison` version 1, schema [box-comparison.schema.json](spec/box-comparison.schema.json). It takes exactly two runs that have both evaluated the scene. The first run is `a` and the second is `b`. `<path>` and the `--json` path must be two different files; the command refuses one path for both. The Markdown on stdout and `compare.json` are the same bytes with and without the flag, and the file is the same bytes every time: sorted keys, no date, no path.

For every output both runs have, and every sample with a box, the file lists:

- each ground-truth box, under the key `gt:<scene>:<agent>:<time_us>:<annotation row>`, with its distance and occlusion bin, its status in `a` and in `b`, and a difference class;
- each run's true and false positives, with their `boxes.parquet` row and score, and for a true positive the ground-truth row it was paired with;
- counts for the sample: boxes per difference class and, per run, `tp`, `fp`, `miss`, `ignored_gt`, `ignored_predictions` and `below_threshold`.

Each output also has `totals`, the sums over its samples, and `breakdowns`: per distance bin and per occlusion bin, each run's AP with `n_objects`, `b − a`, and the boxes per difference class in the bin. Outputs only one run has are named under `outputs_only_in` and not compared. There is no total over outputs, because one object would count under `single` and again under `fused`.

| Difference class | Status in `a` | Status in `b` |
| --- | --- | --- |
| `both` | `tp` | `tp` |
| `only_a` | `tp` | `miss` |
| `only_b` | `miss` | `tp` |
| `neither` | `miss` | `miss` |
| `excluded` | `ignored` or `absent` on either side | |

The statuses are the stored ones of `matches.parquet`, at each run's own display and score thresholds. `absent` means that run's evaluation of the scene holds no such ground-truth row. That has two causes. The first is point data: a `fused` output is scored against the boxes of the ego and of its connected agents, a connected agent's box is added only when a LiDAR return lies inside it, and where the scene holds no sweep of those agents at that time every one of their boxes is added. A run evaluated on the scene with its point data and a run evaluated on a copy without it therefore hold different rows. The second is a scene that was prepared again between the two evaluations. In both cases, evaluate both runs on the same copy of the scene. Predictions that were ignored or are under the score threshold are counted and not listed.

Nothing is matched again and the scene is not opened, so no point data is read. Statuses come from `outcomes.json`, or from the match table alone when a scene was evaluated before that file existed, as with `--from-scores`: distance is then `unknown`, and `distance_source` says `unavailable`. When only one of the two runs has `outcomes.json`, a box takes its distance from that run, so the difference classes are counted in that run's bins while the other run's objects and AP all fall in the `unknown` distance bin. The distance split is then not a comparison: `notes` holds a line that names the run to evaluate again. A bin's AP is computed as `eval compare --from-scores --by distance,occlusion` computes it (same code, and the same edges, those of `--distance-bins` and `--visibility-bins`), over this scene's records only. `eval compare` pools every evaluated scene of a run, so the two are equal when the runs cover only this scene. Occlusion needs a `visibility` value on the ground truth; where a dataset records none, every box is in `unknown`.

The rules for setting two runs side by side are those of `eval compare`. Different threshold lists and different protocols are refused with the same sentences. A scene one of the runs has not evaluated is refused with the `eval run` command to use. Each of these stops the command before the table is printed and before any file is written. Any other config difference is written into `notes` as the `note:` line `eval compare` prints. When the two evaluations do not record the same evaluation preset, `notes` also holds the `warning:` line `eval compare` prints for them, which names both. So it does when the scene was [prepared again](#comparing-runs-of-a-scene-that-was-prepared-again) between the two runs. A run that stopped early has the `<run>: partial: N of M scenes` line of `eval compare` there too, first. Read the numbers with those lines.

The local server returns the same document from `GET /api/scenes/{scene_id}/predictions/{run_id}/box-comparison?compare=<run>`, with `run_id` as `a`. There the two rules are applied to the two evaluations of the scene. The server keeps the last few documents it built and serves one again while every file it was built from is unchanged (each run's `run.json`, the scene's `metrics.json`, `outcomes.json` and `matches.parquet`, and which of the run's scenes are evaluated); evaluating a run again builds it anew. The viewer shows it in its [model comparison](viewer.md#model-comparison) block: the class counts, a filter that draws one class of boxes, the range and occlusion tables and the two runs side by side. `coperceive export bev --run A --against B` draws it as a [figure of two runs](viewer.md#two-runs-side-by-side).

`coperceive eval failures <run_id> --root <scenes> [--top N] [--json [PATH]] [--weights FILE] [--latency-run RUN] [--from-scores] [--group-by CAUSES] [--list NAME] [--against RUN] [--distance-bins EDGES] [--visibility-bins EDGES] [--pose-bins EDGES] [--timing-bins EDGES]` ranks frames; the flags from `--group-by` on are described under [Failure groups and lists](#failure-groups-and-lists). A frame is one output at one scene time. Its badness is the sum, over operating-point false negatives and false positives, of `class_weight(category) * distance_weight(distance_m)`. Vulnerable classes (pedestrian, cyclist, bicycle, motorcycle, rider) weigh 2 by default and every other class weighs 1. Distance weighs 2 under 20 m, 1 from 20 m up to 50 m, 0.5 at 50 m and beyond, and 1 when the distance is unknown. Ignored boxes and predictions under the score threshold add nothing. The worst frame is rank 1. Equal badness is broken by scene, time, agent and source, so the order does not move between runs.

Tags are rules. `missed_vru` is a vulnerable false negative within 20 m. `ghost_box` is a false positive more than 2 m from every ground-truth centre. `duplicate_boxes` is a false positive with bird's-eye IoU at least 0.5 against a true positive of the same class. `localisation_error` is a true positive whose centre error is at least 1 m or whose yaw error is at least 15°. `far_range_miss` is a false negative at 50 m or beyond. `occluded_miss` is a false negative whose visibility is a number below 0.6; a null visibility is not occluded. `fusion_disagreement` is a box the single output matched and the fused output missed, and it is attached to the fused frame only when both statuses exist. `latency_sensitive` is a true positive here that the named `--latency-run` missed, and that run must record `latency_frames` or `latency_ms`, or a `time_offset_ms` above 0 for a named agent (a version 2 fault spec). Without the flag the tag is absent. `--weights` replaces any of these numbers. The file is `failures.json`, schema [failures.schema.json](spec/failures.schema.json).

On the synthetic breakdown scene, run `det-a` misses a pedestrian at 40 m with visibility 0.1 and a car at 60 m, and adds a false positive at 80 m. That one frame has badness 3: the pedestrian contributes 2 (class 2, distance 1), and the far miss and the ghost each contribute 0.5. Its tags are `ghost_box`, `far_range_miss` and `occluded_miss`. The pedestrian is outside 20 m, so it is not `missed_vru`.

### Failure groups and lists

`coperceive eval failures <run_id> --root <scenes> --group-by distance,occlusion,agents,class,pose_disagreement,timing_gap` also counts where the run's failures are. A failure is one operating-point miss or one false positive, one term of the badness sum. Every failure of the whole run is counted, before the cut to `--top`, so a frame outside the top list still counts. Each cause puts a failure in exactly one bucket: for every cause the buckets add up to the run's misses, false positives and badness, and the misses and false positives are the `miss` and `fp` totals of the run's `metrics.json` files. **A cause is a rule label, not a causal claim.** "Most misses are in `50m+`" says where they were counted, not that distance made the model miss.

| Cause | Bucket | Unit and default edges | Read from |
| --- | --- | --- | --- |
| `distance` | The bins of `eval compare`: `0-30m`, `30-50m`, `50m+`. A lower edge belongs to its bin (30 m is `30-50m`). `unknown` without a distance. | metres from the scene's reference agent; 0, 30, 50 | stored scores |
| `occlusion` | Of a miss: `heavy` below 0.2, `partial` below 0.6, `clear` up to 1. `unknown` when the dataset records no visibility; it is never guessed. `visibility:<value>` for a number outside 0 to 1. Of a false positive: `no_object`. | visibility fraction; 0.2, 0.6 | stored scores |
| `agents` | Of a miss: how many agents annotate the object at that time, including the annotating agent (`1`, `2`, and so on). When only the match table was available (`--from-scores` without `outcomes.json`): `1`, `2+` for a box another agent also sees, or `unknown`. Of a false positive: `no_object`. | agents | stored scores |
| `class` | The category of the missed box or of the false positive. | none | stored scores |
| `pose_disagreement` | Per frame, shared by its failures: over every object the frame's agent and another agent both annotate at exactly that time under a shared track id, the distance between the two box centres in the world frame, each placed with its own agent's pose; the median of those distances. `0-0.1m`, `0.1-1m`, `1m+`; `unknown` without such a pair. | metres; 0, 0.1, 1 | scene tables |
| `timing_gap` | Per frame, shared by its failures: for every other agent, the gap from the frame time to that agent's nearest pose time; the largest of them. `0-1ms`, `1-50ms`, `50ms+`; `unknown` in a scene with one agent. | milliseconds; 0, 1, 50 | scene tables |

The edges are per request: `--distance-bins`, `--visibility-bins`, `--pose-bins` and `--timing-bins` take comma-separated, strictly increasing edges for the cause they name, which must be in `--group-by`. Distance, pose and timing edges start at 0, so every measured value has a bucket and `unknown` keeps meaning "no value"; visibility edges lie inside 0 to 1, as for `eval compare`. With the defaults `0,0.1,1`, `--pose-bins 0,0.5` gives the buckets `0-0.5m` and `0.5m+`. The document echoes the edges of every grouped cause (`groups.causes.<cause>.edges`) and the weights (`weights`), so a file says how it was made.

Only Griffin's 12-field labels record a visibility, so on every other shipped dataset the occlusion buckets are `unknown` and `no_object`. Pose disagreement needs agents that label one object under one id: OPV2V, V2XSet and Griffin scenes have that; DAIR-V2X-C keeps one cooperative list on the vehicle, so its bucket is `unknown`; on V2V4Real the ids are per-file keys ([V4R-10](geometry/conventions.md#v4r-10)), so a large value may be two different objects. The timing gap is 0 on datasets whose adapter derives one clock from the frame index (OPV2V, V2XSet, V2V4Real, Griffin) and separates frames only where agents carry their own timestamps or an agent has no pose near the frame. The V2X-Real adapter maps each file's object key to the track id and takes one clock from the frame index, as the OPV2V adapter does, but it has not been checked against an extracted V2X-Real release: both causes are unverified for V2X-Real. Both are measured on the dataset, not on what the model was fed: a run made with a pose-noise or latency perturbation has the same values as a clean run, and the document shows the run's recorded perturbation beside them (`groups.run_perturbation`). To see what an injected fault did, compare two runs with `--against`.

The four stored-score causes read `outcomes.json` and, with `--from-scores`, open no scene. The two scene-table causes read each evaluated scene's pose and annotation tables, never its points, also with `--from-scores`. Without `--from-scores` the records are built from those tables first, so the two causes read them once more, and `--against` reads them again for the other run. If a scene of the run has no `outcomes.json`, `--from-scores` falls back to the match table, which has no distances: the command prints a note, those failures are in the distance bucket `unknown`, and their badness uses the unknown-distance weight. The document says where distances came from in `distance_source` (`scene`, `outcomes` or `unavailable`). Buckets are printed worst first, one `group` line each, after a `totals` line.

`--list` and `--against` give named lists. Every list is ordered by its `value`, largest first, then scene, time, agent and source, and cut to `--top`; a `rows` line says how many of the total are shown:

- `--list tag:<tag>`: the frames of the whole run that carry a tag, by frame badness.
- `--list bucket:<cause>=<bucket>` (with that cause in `--group-by`): the frames with a failure in the bucket, by the badness inside the bucket. `--list bucket:class=pedestrian --top 20` is the 20 worst frames for pedestrians.
- `--list fusion-worse`: the frames where the fused output is worse than the same agent's single output. It compares the agent's own ground-truth boxes that both outputs scored, plus each output's false positives. Boxes only other agents annotate are left out, because under the default `gt_scope: connected_union` only the fused output is scored against them and a plain difference would make fusion look worse. False positives are counted as each output was scored: under `connected_union` a single-output detection of an object only other agents annotate counts against the single output, so a frame can be missing from this list; under `ego_only` both outputs are judged alike. The run must store both sources.
- `--against <run>`: the frames where this run is worse than `<run>`: this run's badness minus the other's for the same scene, time, agent and source, over the outputs both runs have. Each row lists the ground-truth boxes missed here and not there. The text output adds a `summary` line (frames compared, worse, better, unchanged, and outputs only one run has). It refuses runs with different thresholds or evaluated under different protocols, like `eval compare`. Runs it does compare get a `note:` on standard error for any other config difference and the same `warning:` as `eval compare` when they differ in [evaluation preset](#comparing-runs-scored-under-different-presets) (another id, the same id with another hash, a preset on one run only, or a run whose scenes do not all record the same one). With `--from-scores` it also refuses a run that lacks `outcomes.json` for a scene: without stored distances a box both runs miss would weigh differently on the two sides.

"The 20 worst frames where adding agent k made it worse" needs two runs, one with agent k and one without: `coperceive eval failures with-k --root <scenes> --against without-k --top 20`. One run does not record which agent contributed what. [`coperceive eval contribution plan`](guides/agent-contribution.md) prints the commands that make such runs, one per agent (`<run>-without-<agent>`); in the viewer, choose that run under **Worse than another run**.

Without these flags `failures.json` is version 1, unchanged. With any of them it is version 2: the same keys and the same `frames`, plus `distance_source`, `totals`, `groups` (per cause its buckets with counts, badness and the ids of their frames, and `failing_frames`, every frame of the run that has a failure) and `list`. A frame id is `frame:<scene_id>:<agent_id>:<source>:<time_us>` and does not include the run. Both versions are described by [failures.schema.json](spec/failures.schema.json); the paper export and the bundle's `worst:N` read both. The viewer's [Failures section](viewer.md#failures) shows the same documents for the run on screen and saves its list and its groups as CSV.

## Viewer

```bash
coperceive serve --root /path/scenes --predictions /path/predictions
```

`--predictions` is optional when the runs are under `<root>/predictions`. The page's Predictions block lists the runs that have the scene, draws the match rows of the chosen run at the current sample in the status colours, filters them by source, status, cooperative view and score, puts precision, recall and the FP count of the chosen output on the timeline, and can overlay a second run. The block is described in [the viewer page](viewer.md); the three routes behind it are in that page's HTTP table. The right panel's **Failures** section shows the chosen run's [failure groups and lists](#failure-groups-and-lists) over every scene the run evaluated, and a row opens its frame ([Failures](viewer.md#failures)).

## Figures

```bash
coperceive export bev /path/scenes/Town03-000 --out /path/bev.svg --time-us 1118500000 --run det-v1
```

`--run` draws the match rows of that evaluated run at the sample on top of the ground-truth boxes. `--predictions` names the root when it is not `<scene>/../predictions`. The styles are the ones in [the spec](spec/predictions.md#colours-and-styles): `tp` solid teal `#1FA3A3`, `fp` dashed amber `#E0A431`, `miss` dotted violet `#8E6CEF` and thicker, `ignored` and `below_threshold` thin grey `#6B6B6B` at half opacity. The legend names each status in words, and a ground-truth box that was matched is dimmed to 40 % so the `tp` wire reads on top. The command prints the counts it drew, ending in `predictions N`. The same figure is the bird's-eye export button on the page.

## Repro card

`coperceive repro export` writes one JSON file that describes a run: the dataset and split, the pipeline and its arguments, the checkpoint by hash and file name, the code commit, the environment, the scheduler request, and the scores `coperceive eval run` wrote. A pipeline's own metrics file is attached only as a non-authoritative report. The contract is [the repro card spec](spec/repro-card.md) and [its schema](spec/repro-card.schema.json).

```bash
coperceive repro export det-v1 --root /path/scenes --out card.json
coperceive repro check card.json --run-dir /path/scenes/predictions/det-v1
```

Run history has the same export. Fields that were not recorded are `null` and named in `unknown`; the card does not guess them.

### Capsule of a cluster run

A capsule is a repro card that also holds what is needed to make the same job again: the experiment (dataset, scenes, model, checkpoint, evaluation config, fault spec), what the run did, the job spec, fingerprints of its files, and the pooled scores. It holds no data, no weights, no path, no host name and no account name. The format is [version 2 of the repro card](spec/repro-card.md#version-2-the-capsule).

It is made from a finished `coperceive model run --slurm` job: planning writes the job spec beside the job script, the job writes the run folder. Copy the run folder and the predictions root's `.slurm` folder together, then:

```bash
coperceive repro export det-v1 --capsule --root /path/scenes --out capsule.json \
    --checkpoint /path/weights/model.pth
coperceive repro check capsule.json --predictions /path/scenes/predictions --run-id det-v1
```

- `--checkpoint` names a copy of the checkpoint the run loaded. A cluster job loads a copy in its scratch folder, which is gone afterwards; the command says which md5 the file must have, and refuses a file with another one. Leave it out when the run loaded the file from a path that still holds it.
- The command fingerprints each scene's `boxes.parquet`, the listing of the files the job staged, and the checkpoint, reading each in small chunks. It never opens a scene file.
- It checks the finished capsule (the schema, a scan for paths, host and account names, and the rules the schema cannot state) before it writes anything. A refusal names the field and says what to change.
- It says which coperceive code made the run: the commit, and whether that code had changes that are not in it, when the run recorded them. A run made with an installed release has the version only. The commit is also missing when git is not installed on the machine that runs the job, when it does not answer within 2 seconds, or when it refuses the checkout because another account owns it: to have it recorded, run from a checkout your own account owns, on a machine that has git. `coperceive repro rerun` prints a note when the coperceive it is given is at another commit.
- Exporting the same run twice with the same coperceive gives the same file, byte for byte: the capsule's time is the newest time the run records, not the time of the export. Another coperceive version or commit gives another file, because the capsule records the exporter's version and commit.
- `repro check` with `--predictions` builds the pooled scores again from the run folder and compares every count exactly and every precision, recall and AP value within 1e-9 (see [the spec](spec/repro-card.md#commands) for why).

`coperceive bundle export ... --capsule` puts the same capsule, byte for byte, into a result bundle instead of the version 1 card (see [Result bundles](guides/bundles.md)).

A run without a job spec (a run on this machine, a run an earlier version of the desktop app submitted, one planned before job specs existed, or a task of a job array whose files [cannot be shown to be the ones that ran](spec/repro-card.md)) is refused, with what to do. Add `--allow-no-job-spec` to export its capsule anyway: `job` is then `null`, so the capsule describes the run (scores, fingerprints, commits) but cannot make its job again, and `--time-limit`, `--gpus` and `--memory` record what the job asked the scheduler for. A job spec that is there is still used, and its values win. A run made with `--repair` is refused with this option too, because only the job block names the repair. Or export a version 1 card without `--capsule`.

```bash
coperceive repro export plan-1790000000-aabbccddeeff --capsule --allow-no-job-spec \
    --root /path/scenes --predictions /path/results/runs/plan-1790000000-aabbccddeeff \
    --time-limit 01:00:00 --out capsule.json
```

### Capsule in the desktop app

In Run history, and in Job watch once a job has finished, **Show capsule** shows the run's capsule in plain language: what ran, on what data, which code, the fingerprints, the scores, whether it can run again, and every field it does not record. **Save capsule** writes the exporter's text unchanged, so the file is the one the command writes and its ids still match.

The app does not build the capsule itself. For a built-in model run it runs the cluster's own `coperceive repro export --capsule ... --stdout` over SSH (with `--allow-no-job-spec` when the run has no job spec; a run with a repair and no job spec gets no capsule, and the app says so instead), with the profile's coperceive command, on the run's own folder, scenes and checkpoint. The exact command is shown first in a confirmation dialog, with the focus on Cancel, and nothing runs until you choose **Build capsule**. The command reads the run's files, hashes the checkpoint, prints the capsule and writes nothing on the server. It may take up to two minutes; for a very large checkpoint, run the same command in a short batch job with `--out` instead. The cluster's coperceive must be 0.2.0 or later. A custom pipeline's run writes no `run.json`, so it gets its version 1 card, built on your computer as before (no command runs on the cluster), and **Save repro card**.

To run a capsule's job again from the app, use **Run again from a capsule…** in Run history: it checks the file with the app's own coperceive, shows each name of the job with where its path comes from (the server profile, or a path on the cluster you type; nothing is guessed), plans the same job under a new plan id and shows the exact job script in the confirmation dialog before anything is submitted. The script is the one `coperceive repro rerun` writes for the same paths, apart from the lines that always differ between the app's job and the command line's. The app writes a job spec for the runs it submits, so their capsules can be run again the same way. A capsule that records no job, as for a run an earlier version of the app submitted, cannot be run again from the file; for such a run that stopped part-way, **Re-run with same plan** submits its saved plan again, into the same run folder, to run the missing scenes. Both are described in [Run a job again](guides/evaluate-on-hpc.md#run-a-job-again).

### Capsule in the viewer

The viewer's Predictions block has a **Capsule** fold that shows the capsule of the run on screen, in the same words as **Show capsule**. It reads `capsule.json` in the run's folder, so write the capsule there:

```bash
coperceive repro export det-v1 --capsule --root /path/scenes \
    --predictions /path/scenes/predictions --out /path/scenes/predictions/det-v1/capsule.json
```

The command depends on the run, as the exporter's rules do, and the fold shows the one that works for the run on screen, with its run id:

- **A model run with its job spec** (`coperceive model run --slurm`, or the desktop app when it submitted the run, wrote it under the predictions root's `.slurm` folder; for a cell of a sweep or a grid submitted as a job array, the array's own file there holds it): the command above.
- **A model run without a job spec** (it ran on this computer, an earlier version of the desktop app submitted it, it was a task of a job array that kept no job specs, was planned again since, or has no job number in its record, or it is a copy that **Open predictions** made, which leaves the job spec out): add `--allow-no-job-spec`. Where the run was made and its job spec is there, that spec is used all the same. Without one, the capsule describes the run but holds no job; a run made with `--repair` is refused. If the job spec lies elsewhere, pass `--job-spec FILE` instead.
- **A run not made by `coperceive model run`** (its `run.json` has no provenance, for example imported predictions): it cannot have a capsule, and `--capsule` is refused. Leave `--capsule` out to write its version 1 repro card to the same file; the fold shows that card.

For the run of an opened [result bundle](guides/bundles.md) it reads the bundle's `repro/card.json`. The file is checked as `repro check FILE` checks it, without `--predictions`: a link, a file over 4 MiB, a repro card of a version other than 1 and 2, a file that fails the check, and the capsule or version 1 card of another run are refused with the reason. The scores shown are the file's own; the viewer does not compare them with the run's current scores, so after you score a run again, run `coperceive repro check FILE --predictions PREDICTIONS --run-id RUN` to compare them, or export the capsule again. See [Capsule](viewer.md#capsule) in the viewer's page.

For a run on a cluster that you open with **Open predictions**, write the file on the cluster, into the run's folder there, and choose **Open predictions** again: the app copies it with the run. Each copy replaces the capsule on this computer, or removes it when the cluster has none, so one written only on this computer is lost.

### Run a capsule's job again

`coperceive repro rerun` writes the job script of a capsule's run again, on your cluster, and submits it only when you add `--submit`. (`coperceive export rerun` is unrelated: it writes a recording for the Rerun viewer.) The capsule names its paths but never stores them, so you say where each one is with `--bind NAME=PATH`:

```bash
coperceive repro rerun capsule.json \
    --bind manifest=/path/plugin/model.yaml --bind scenes=/path/scenes \
    --bind out=/path/predictions --bind python=/path/venv/bin/python \
    --bind logs=/path/logs --bind results=/path/results \
    --bind coperceive=/path/coperceive --bind option-checkpoint=/path/weights/model.pth
```

- Leave a name out and the command lists every name it still needs, with what kind of path each is. It never guesses one.
- Before it writes anything, it checks the bound files against the capsule: the plugin manifest, the checkpoint (sha256, md5 and size), the listing of the scene files the job stages, the dataset file beside the scenes, the number of samples, and the commit of the coperceive tree. When the job scores the run, it also checks that this coperceive knows the evaluation preset and scores with the preset and config the capsule's scores were made with. A difference stops it and names the field. To run with the changed file anyway, add `--accept-changed NAME` (`--accept-changed evaluation` for the scoring step); the change is printed and written into the new run's rerun record, `<out>/.slurm/<run_id>.rerun.json`. A capsule exported later from the new run does not carry that record, so keep the two together.
- The time limit and the comment that explains it come from the capsule, not from a new estimate, so earlier runs under `out` do not change the script. `--force` is written only when the original job had it.
- By default the new run gets the capsule's run id with `-rerun-1` (or the next free number) added, and only the tokens that hold the run id differ from the original job. With `--run-id` set to the capsule's own run id and the same paths, the script is the original one byte for byte, and the command says so.
- It writes next to the job script what `model run --slurm` writes, including the new run's job spec, so the rerun can be exported as a capsule in turn. It never overwrites a file that holds another plan, and with `--submit` it refuses when a folder of that run id already exists under `out`. It cannot see a job that is still waiting in the queue, so do not submit again under the run id of such a job.

The fields and the rules are in [the spec](spec/repro-card.md#running-a-capsules-job-again).

## What was checked

Everything on this page has run on synthetic fixtures only. There is no real model output in the repository yet, and no number from a real detector has been through `eval run`.

- `tests/test_eval_geometry.py` pins the normative IoU, centre distance and yaw error values of the spec.
- `tests/test_eval_config.py` pins the defaults and the config errors.
- `tests/test_eval_presets.py` pins the hash of every evaluation preset, checks that each states every config key with a source, and that a malformed presets file is refused; the `--preset` cases of `tests/test_eval_cli.py` cover the commands and what is recorded.
- `tests/test_eval_requirements.py` covers the three results of a requirement (a matching run, a contradicting run, a run that records nothing) and strict mode; `tests/test_eval_compare.py` covers the preset warning of `eval compare`, in the Markdown and in `compare.json`, and that runs without presets compare as before.
- `tests/test_eval_matching.py` and `tests/test_eval_metrics.py` pin the normative matching and AP cases, equal-score ordering, the ignored and below-threshold statuses, and a `metrics.json` with no `NaN` and an AP of 0 for a listed class without predictions.
- `tests/test_eval_predictions.py` covers the format, validation (including a time that is a pose of a different agent), `write_run` and the scene-id rule.
- `tests/test_eval_run.py`, `tests/test_eval_cli.py`, `tests/test_evalview.py` and the prediction tests in `tests/test_app.py` cover `eval run|report|compare`, `predictions import`, the three routes, path traversal and the case of a run that was imported but not evaluated.
- `tests/test_eval_box_comparison.py` builds the box comparison of two runs on a hand-built scene where every status and difference class was counted by hand, and checks the refusals, the file against its schema, and the route.
- `tests/test_eval_end_to_end.py` runs the whole chain on the cooperative fixture: scene, JSON lines, `predictions import`, `eval run`, the three routes, the bird's-eye export with a run, `eval compare`, and checks that the frame rows at 100000 µs count the same `tp`, `fp` and `miss` as the `metrics.json` sample row.
- `tests/test_model_end_to_end.py` runs the model plugin chain (`coperceive model list|inspect|check|run`, cache hit, `eval run|report|compare`, `model cache prune`, and `model run --slurm`) on the cooperative fixture.

Real detector runs on the ten Griffin-25m validation scenes (`vehicle-side`, `drone-side`, `instance-fusion`, and `early-fusion`) are produced through `coperceive model run griffin` and evaluated under BEV IoU and centre-distance configs; see [Run a model](models.md) and [ADR 0011](adr/0011-live-model-plugin.md).

## Class vocabulary

A model usually emits fewer classes than a dataset labels. `eval run` reports two means per threshold: `mAP@<t> all` over every class with ground truth, and `mAP@<t> model` over the classes listed in `run.json`. When the dataset's own toolkit maps classes before training, do the same with `gt_class_map` in the eval config so the two sides agree; for Griffin, the Griffin toolkit does this in code: `tools/griffin_data_converter/trans_kitti2nuscenes.py`, `obj_type_mapping` (`"truck": "car"`, `"bus": "car"`, `"motorcycle": "bicycle"`), and `projects/mmdet3d_plugin/datasets/griffin_dataset.py`, `class_names_nuscenes_mappings` (`'Truck': 'car'`, `'Bus': 'car'`), commit `9c02ba4a`. Predictions are never renamed. A class the ground truth has and `run.json` lacks is printed as a `warning` line by `eval run`.
