# Model comparison: two runs on one scene

Status: part 1 (the comparison document, its route and its command-line output) is implemented with this note. Parts 2 and 3 are planned here and not built. Line numbers are those of the base this part was written on; later commits move them.

The item: two runs on the same frame, side by side or overlaid, with every box marked true positive, false positive or false negative per run; accuracy split by range and occlusion; export as a paper figure that reuses the paper export and the export colours by agent.

## What exists

| What | Where |
|---|---|
| A second run drawn over the first at one sample: the frame route returns both runs' match rows, each with its stored status | `coperceive/evalview.py:108` `frame_rows`; `coperceive/app/server.py:678` |
| Run B in the same status styles with the dash pattern shifted, and a B legend | `web/src/viewer/predictionLayer.ts:157`; `web/src/viewer/Viewer.tsx:3964` |
| Only runs scored under the same protocol are offered as run B, with a sentence about the others | `web/src/viewer/predictions.tsx:122` |
| Figures of run A and run B side by side in the side panel; the status of a clicked ground-truth box in each run | `web/src/viewer/SidePanel.tsx:49`, `:260`; `web/src/viewer/predictionTypes.ts:490` `gtEvalDetail` |
| Per-object outcome records with distance, visibility and agent count; `outcomes.json` beside `metrics.json` | `coperceive/evaluation/outcomes.py:147` `OutcomeRecord`, `:415` `write_scene_outcomes` |
| AP per distance, occlusion, agent-count, class and scene bin for 2 to 4 runs, and a per-object table, in `compare.json` | `coperceive/evaluation/breakdown.py:61` `build_compare`, `:445` `_objects` |
| The rules for setting two runs side by side: refuse different threshold lists and different protocols, print a `note:` for any other config difference | `coperceive/evaluation/commands.py:498`, `:506`, `:516`; `coperceive/evaluation/report.py:389` `config_note` |
| Breakdown tables and grouped bars from a `compare.json`, and a bird's-eye figure with one run's boxes, in the paper export | `coperceive/paper_export.py:389` `comparison_tex`, `:936`, `:1141` `_draw_frame` |
| One palette for agents in the viewer and in figures | `coperceive/agent_palette.py:132` `agent_colors` |

So "every box marked per run" is already true box by box, by line style and on click. What is missing is anything that sets the two runs against each other.

## What the item still needs

1. **A difference per box.** Nothing says which ground-truth boxes run A found and run B missed. The viewer joins the two runs' rows on a key built from the agent, the track id or else the rounded centre (`web/src/viewer/predictionTypes.ts:476`), which can merge two boxes without a track id. The evaluator's own key, `gt:<scene>:<agent>:<time_us>:<annotation row>` (`coperceive/evaluation/outcomes.py:139`), is exact.
2. **The split by range and occlusion in the app.** No route returns a comparison; the split exists only on the command line.
3. **A way to see the differences**: a filter, a legend that does not rely on colour, and the two runs side by side. The decision record for predictions left a split viewport for later (`docs/adr/0010-eval-predictions.md:206`).
4. **A paper figure of two runs.** The bird's-eye figure takes one list of prediction boxes without a run tag (`coperceive/plot.py:124`, `:222`), and the export request and inputs carry one run (`coperceive/app/server.py:399`, `:437`; `coperceive/paper_export.py:113`).

## Parts

| Part | Content | State |
|---|---|---|
| b5a | The box comparison document: builder, JSON Schema, route, `eval compare --box-comparison`, docs | this part |
| b5b | Viewer panel on that document: counts per difference class, a difference filter for the drawn boxes, the range and occlusion tables with `n_objects` and `no objects`, a status legend with line style and a letter beside each colour, and a split view of run A and run B. It joins the document to the frame rows by `(agent_id, source, time_us, row)`, which the rows already carry | planned |
| b5c | Two-panel bird's-eye figure (A beside B, same extent, shared legend, run labels) in `plot.py` and the paper export, with the bars per bin for both runs; agent colours from `agent_palette`; with one run the figure stays byte-identical | planned |

b5b edits the viewer, so it goes after the other open viewer parts. b5c cannot be shown on OPV2V, V2XSet or V2V4Real scenes, because the paper export refuses to draw them (`coperceive/paper_export.py:47`).

## This part: the box comparison document

**Module.** `coperceive/evaluation/box_comparison.py`: `build_box_comparison(predictions_root, scene_id, run_a, run_b, *, distance_edges, visibility_edges)` returns the document; `render_box_comparison` and `write_box_comparison` give its text; `difference(status_a, status_b)` is the class of one box; `scene_records` reads one scene's stored records.

**Format.** `coperceive-box-comparison`, `format_version` 1, schema `docs/spec/box-comparison.schema.json`, closed at every level, every key always present. Run `a` is the first run named, run `b` the second.

| Key | Content |
|---|---|
| `scene_id`, `runs.a`, `runs.b` | Each run: `run_id`, the evaluation `preset` its `metrics.json` records or null, its `display_threshold` and `score_threshold`, and `records` (`outcomes` or `matches`: where its statuses were read) |
| `thresholds`, `protocol` | The shared threshold list and the `protocol` object of `compare.json` |
| `notes` | In this order: the `<run>: partial: N of M scenes` line of `eval compare` for a run that stopped early; its `note:` line when the configs differ; a `warning:` line when the recorded presets differ; a `note:` line when only one run has `outcomes.json` |
| `distance_source`, `distance_edges_m`, `visibility_edges` | As in `compare.json`; `distance_source` is `outcomes` or `unavailable` |
| `outputs[]` | One entry per `(agent_id, source)` both runs have: `frames`, `totals`, `breakdowns` |
| `outputs[].frames[]` | `time_us`; `ground_truth[]` (`key`, `row`, `track_id`, `category`, `distance_m`, `distance_bin`, `visibility`, `occlusion`, status `a`, status `b`, `difference`); `predictions.a[]` and `.b[]` (`row`, `category`, `score`, `status`, `gt_row`); `counts` |
| `counts`, `totals` | `differences` (boxes per class) and per run `tp`, `fp`, `miss`, `ignored_gt`, `ignored_predictions`, `below_threshold` |
| `outputs[].breakdowns.distance[]`, `.occlusion[]` | Per bin: `runs.a` and `runs.b` (`n_objects`, AP per threshold), `delta_b_minus_a`, and `differences` in that bin |
| `outputs_only_in.a`, `.b` | Outputs one run has and the other lacks: named, not compared |

**Statuses.** A ground-truth box is `tp`, `miss` or `ignored` in each run, as `matches.parquet` stores it at that run's operating point, or `absent` when that run's evaluation holds no such row. A listed prediction is `tp` or `fp`; ignored predictions and those under the score threshold are counted and not listed (the frame route has them). The difference class: `both` (tp, tp), `only_a` (tp, miss), `only_b` (miss, tp), `neither` (miss, miss), `excluded` (ignored or absent on either side).

**No second matcher.** Statuses come from each run's stored records through `read_outcome_records`, or `match_rows` and `records_from_rows` when a scene has no `outcomes.json`: the rule `eval compare --from-scores` and `eval failures --from-scores` follow, including that distance is then unknown. The per-bin AP is `build_compare` on the same records: a bin's AP is computed as `eval compare --from-scores --by distance,occlusion` computes it (same code, same edges), over this scene's records only. `eval compare` pools every evaluated scene of a run, so the two are equal when the runs cover only this scene. The scene is never opened, so no point data is read.

**Refusals and notes.** The two refusals carry the sentences of `eval compare`; a test holds the three surfaces to the same text. They are applied to the two evaluations of the scene: `eval compare` checks whole runs first, and the route has only the scene. A run whose scenes were scored under different configs is refused whole by `eval compare` and can still be compared scene by scene through the route, which is what the viewer's run menu already does. A scene scored before per-bin pairs existed is refused with the existing "run `coperceive eval run` again" sentence of `build_compare`.

**The preset check is one small function**, `preset_note(a_id, a_rows, b_id, b_rows)`, with the arguments of `config_note`. The caller uses only the line it returns. The warning that `eval compare` prints for different presets is being added by another part of the preset work; when both are in, its helper takes this function's place and the wording becomes one. If that helper returns more than a line (a kind and a message, say), the caller in `build_box_comparison` takes its message: one changed line there.

**Route.** `GET /api/scenes/{scene_id}/predictions/{run_id}/box-comparison?compare=<run>` returns the document with `run_id` as `a`. The scene id goes through `_scene_dir` and both run ids through the name rule and the confined result directory (`coperceive/evalview.py:180` `_evaluated_dir`) before any file is opened: 400 for a bad id, 404 for a missing run or an unevaluated scene, 400 with the sentence for a refused pair. The response model in `coperceive/app/box_comparison_models.py` puts the body into the OpenAPI document and the generated TypeScript types.

**Command line.** `coperceive eval compare A B --root R --box-comparison SCENE PATH`.

## Decisions

- **A flag on `eval compare`, not a new sub-command.** The flag inherits the run-level refusals, the `note:` line and the bin flags of the command it sits on, and adds one option to the reference instead of a command that would repeat six of its options. The document is built before the table is printed and written last, so stdout and `compare.json` are the same bytes with and without it.
- **A new document, not new keys in `compare.json`.** That format is closed, holds 2 to 4 runs keyed by run id and has no frames. Keys `a` and `b` keep the schema closed and let a run be compared with itself.
- **Notes travel in the document.** A caller of the route cannot read stdout, so the lines `eval compare` prints beside its numbers (a run that stopped early, a config difference) are in `notes`, with the preset warning and the note about distances only one run has. For the partial line, N is the number of the run's scene folders that hold a `metrics.json`.
- **Per-output totals only.** A sum over outputs would count one object under `single` and again under `fused`.
- **Row order and sorted keys.** Frames by time, boxes by annotation row, predictions by `boxes.parquet` row, outputs by agent then source; the writer sorts keys. No clock, host name or path is in the document.

## Risks

- **Size.** One entry per ground-truth box and per true or false positive of the scene: larger than a frame body, fetched once per scene and run pair. b5b measures it on a real scene before deciding whether the route needs a per-frame form.
- **Build cost.** Every request reads both runs' `outcomes.json` again and calls `build_compare`, which also builds the per-object table of `compare.json` that this document does not use. Nothing is cached, unlike the frame rows. b5b measures the build time on a real scene and decides between a cache keyed by the modification times of the two runs' files and a per-frame form.
- **Occlusion is real only where boxes carry visibility.** Elsewhere every box is in `unknown`, and the document says so by bin name.
- **Scores are rounded to six decimals in `outcomes.json`**, so a bin's AP can differ from `eval compare` without `--from-scores` (an open point listed in `docs/eval-spec.md`, C.3). The document compares like with like: both runs from stored records.
- **One run with `outcomes.json` and one without.** A box then takes its distance from the run that has one, and the other run's objects and AP fall in the `unknown` distance bin, as in `eval compare --from-scores`. A bin's difference classes and that run's `n_objects` then describe different boxes. `distance_source` says `unavailable` and `notes` names the run to evaluate again, which is the remedy.
- **Rows only one evaluation holds (`absent`)** have two causes. Under the connected union, another agent's box is added to a `fused` output only when a LiDAR return lies inside it, and every such box is added where the scene holds no sweep at that time (`coperceive/evaluation/evaluate.py:341` `_union_gt`). A run evaluated on the scene with its point data and a run evaluated on a copy without it therefore hold different rows for a `fused` output. And a scene prepared again between the two evaluations can shift annotation rows: rows only one run holds show as `absent`, but rows that moved cannot be detected from the stored records. Both runs should be evaluated on the same copy of the scene.
