# Model comparison: two runs on one scene

Status: all parts are implemented: the comparison document with its route and command-line output, the viewer block on that document with a cache in the route, and the figure of two runs with its crop. Line numbers are those of the base this part was written on; later commits move them.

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
| b5a | The box comparison document: builder, JSON Schema, route, `eval compare --box-comparison`, docs | done |
| b5b | Viewer panel on that document: counts per difference class, a difference filter for the drawn boxes, the range and occlusion tables with `n_objects` and `no objects`, a status legend with line style and a letter beside each colour, and a split view of run A and run B. It joins the document to the frame rows by `(agent_id, source, time_us, row)`, which the rows already carry. The route keeps the last few documents (see the Risks) | done |
| b5c | Two-panel bird's-eye figure (A beside B, same extent, shared legend, run labels) in `plot.py` and the paper export, with the bars per bin for both runs; agent colours from `agent_palette`; with one run the figure stays byte-identical | done |
| b5c2 | A crop for that figure: both panels limited to a radius around the output's agent, in the two commands, the paper export request and the Paper panel, with what is left out counted over each panel | done |

b5b edits the viewer, so it went after the other viewer parts. b5c's panels cannot be shown on OPV2V, V2XSet or V2V4Real scenes, because the paper export refuses to draw them (`coperceive/paper_export.py:47`); their bars can.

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

**The preset check is the one of `eval compare`.** `build_box_comparison` puts the message of `report.preset_warning` into `notes`: the same rule (another id, the same id with another hash, a preset on one side only) and the same `warning:` line `eval compare` prints for the two runs. This part was written with a small function of its own in that place, replaced by the shared helper when the preset work merged first.

**Route.** `GET /api/scenes/{scene_id}/predictions/{run_id}/box-comparison?compare=<run>` returns the document with `run_id` as `a`. The scene id goes through `_scene_dir` and both run ids through the name rule and the confined result directory (`coperceive/evalview.py:180` `_evaluated_dir`) before any file is opened: 400 for a bad id, 404 for a missing run or an unevaluated scene, 400 with the sentence for a refused pair. The response model in `coperceive/app/box_comparison_models.py` puts the body into the OpenAPI document and the generated TypeScript types.

**Command line.** `coperceive eval compare A B --root R --box-comparison SCENE PATH`.

## Part 2: the viewer block

**Where.** `web/src/viewer/ComparisonPanel.tsx` (the block, below Predictions), `boxComparison.ts` (the guard, the join, the tables and the split view's geometry, plain functions), `useBoxComparison.ts` (the request) and a few lines in `Viewer.tsx`. Off until **Show model comparison** is on, as the disagreement and contribution blocks are. Run A is the Predictions block's run, run B its Compare choice, and the output is the one its Output menu follows, so the block adds no run or output menu of its own.

**One request per scene and pair.** The document covers every sample, so the block reads it once and scrubbing asks for nothing; an answer for another scene or pair is dropped.

**The join.** A frame row and a document entry are the same box when output (`agent_id`, `source`), `time_us` and `row` agree: the annotation row for ground truth, the `boxes.parquet` row of the same run for a prediction. A true positive takes the class of the ground-truth box it was paired with (`gt_row`). False positives, ignored predictions and rows of an output only one run has have no class. The track id or rounded-centre key the viewer uses elsewhere (`predictionTypes.ts` `gtKey`) is not used: it can merge two boxes without a track id.

**The filter** removes rows before the prediction layer is built (both runs), and before the split view's rows are chosen. With no class chosen nothing is removed. A false positive has no class, so it is hidden while a class is chosen; the block says so.

**The tables** are the document's numbers: classes at the sample and in the scene, each run's totals, and the distance and occlusion bins at one AP threshold (run A's display threshold first). A run with no ground truth in a bin reads **no objects**.

**The split view** is two bird's-eye SVG panes inside the block, not a split of the 3D viewport. The 3D view renders through two bloom composers into one canvas (`bloom.ts`); splitting it would touch the render loop, the picking and every overlay, and its cost is out of proportion to this part. The panes draw the output at the sample in the prediction layer's rules (`splitRows`, held equal to the layer's counts by a unit test), on one square extent, in pane units with the same dash patterns as the legend's line samples, and with each box's status letter beside it.

**Colour is never the only signal**: each status has a line style (the prediction layer's), a letter (T, F, M, I) and a word in the legend, run B's dashes are shifted by half a step and the panes carry the letters. The classes are words in the table.

## Part 3: the figure of two runs

**Where.** `coperceive/comparison_figure.py` reads the document into plain values and draws one chart of bars; `render_bev_pair` in `coperceive/plot.py` draws the panels; `write_comparison_bars` in `coperceive/paper_plots.py` writes the bars alone. `coperceive/pair_layout.py` says where the panels, letters and names go, in plain numbers. The drawing steps both bird's-eye figures share (lidar, trails, status outlines, markers) were moved out of `render_bev` unchanged and in the same order, so the figure of one run keeps its bytes; the frozen copy in `tests/plot_reference_base.py` checks it.

**Surfaces.** `coperceive export bev --run A --against B` writes one figure with panels and bars. `coperceive export paper --against B`, and the Paper panel's **Run A beside run B**, add the panels per frame and the bars per scene as separate files.

**From the document to a box.** The document has no geometry. The outline is that of the match row with the same output, time, kind and row number, and its stored status must be the document's; otherwise the figure is refused with the run to evaluate again.

**Decisions.**

- **One output per figure**, as in the viewer's split view: the bins exist per output, and the boxes of several outputs over each other hide the difference between the runs. The default is the output the viewer opens on.
- **Only the output's boxes**, each once with its status letter. The figure of one run also draws every annotation in its agent's colour; at half the size, beside a second run, that hides the statuses. Agent colours stay on trails and markers, and each marker carries the legend's name for its colour, so it can be read without the colour. A trail cannot: names along it would cover the boxes.
- **`--against`**, the name `eval failures` uses for a second run. `--compare` already names a file on `export paper`.
- **Filled and hatched bars without a colour.** Every colour of the figure already means an agent or a status, and the two read in greyscale.
- **Bars for every dataset, panels for allowed ones.** The licence rule covers frames. The bars hold scores alone, as the breakdown tables do.
- **A refused pair stops the paper export** instead of leaving a note, because the figure was asked for by name.

**Making the boxes readable.** The first version of the panels drew everything the figure of one run draws, in two squares. Every automatic check passed, and on real scenes the boxes were a few pixels long, under the points. The rules since then:

- **The lidar is background, in one neutral tone.** It is the pale grey of the grid lines, opaque and the same for every agent, so a thousand points on top of each other are no darker than one. The other option was a light tint of each agent's colour. Yellow has no visible tint on a near-white ground, tints of several agents mix where sweeps overlap, and the question of this figure is which run found a box, not whose point it was; the figure of one run still answers that. The map and the trails are drawn at 40 and 50 % opacity.
- **The boxes are on top.** Under each outline lies a wider solid line in the panel's colour, which keeps points away from it and the gaps of a dashed line empty. The outlines are at least 1.5 pt wide. On the light theme those of judged boxes have a dark edge, because the status colours, amber most of all, are weak on a light ground. An ignored box stays thin and grey. Letters and names have a rim in the panel's colour. `tests/test_pair_legibility.py` measures the result on the pixels of a dense synthetic sweep: a contrast of at least 3 for the outlines and 4.5 for the letters, in luminance, which is what a greyscale print keeps.
- **The panels take the shape of the boxes.** Side by side or A above B, whichever draws the boxes larger; side by side is kept unless stacking gains a quarter, since two panels in a row compare more easily. The page is 10 in wide and at most 13 in high, which is 9.1 in at a text width of 7 in and fits a paper page with a caption. The margin around the boxes is a length on paper, not a share of the scene.
- **The default extent is every judged box and the agents.** Options: every box, the evaluation's own range, or every box that counts. An evaluation without a `max_range_m` has no range, and with one the boxes beyond it are ignored, so they are exactly what widens the view without entering any number. The third option gives the evaluation's range where there is one, never hides a true positive, a false positive or a miss, and needs no setting. One judged box very far away still widens the view and shrinks the others; `--radius-m` is meant for that.
- **Nothing is left out in silence.** The title over each panel counts the ignored boxes that lie outside the view. The legend lists ignored boxes only when one is drawn. With a radius the line over a panel counts all that is farther away, per status, and is there even when it says that no box is farther; the page title names the agent in the middle, by the name at its marker and its id, the agents beyond the radius, and the agents without a position at the sample of which nothing is drawn.
- **`--radius-m` is the crop**, named like the other options that take metres (`--moved-m`, `--center-m`). A box is in when its centre is within the radius of the output's agent, the limit included, which is the measure of `max_range_m`. A rectangle was the other option; the counts would then depend on the layout. The app's Paper panel has the same field with the same default.
- **The legend of a crop is made from what is inside it**, agents and statuses alike, by the rule for ignored boxes. An agent without a position at the sample is kept while its trail reaches into the circle. Otherwise the title has it under `no position`, not under `farther away`, because its distance is not known. The counts over a panel are therefore in words: a letter for a status that is not drawn would have no explanation.
- **The title of a crop has one line for the agents that are not in it.** It names as many as fit at its full size and counts the rest (`and 12 more`), or only gives their number when not even one fits; a name of more than 60 characters is cut there and ends in dots. Shrinking the title until every name fits, as is done for a run's name, would make it unreadable for a scene with many agents.
- **The paper figures' settings end with the figure.** `paper_style` in `coperceive/plot_style.py` sets them for one drawing and puts the old ones back. The fixed date inside the PDF and SVG files, which matplotlib reads from the environment variable `SOURCE_DATE_EPOCH`, is one of them. They used to stay for the rest of the process, so a dark bird's-eye figure drawn after a paper export got a white page, and its SVG or PDF the date 1970. The frames in the paper zip had received them the same way, from the precision-recall figure drawn before them, and now ask for them: a zip that has such a figure keeps its bytes, and one without gets the same look.
- **Letters keep off each other.** Each tries the middle of its box, then eight places around it at three distances, and takes the one that covers least: another text weighs most, then a box, then the distance. A letter that had to go farther gets a thin line to its box. In a very dense group the least covered place can still touch something; a letter is never dropped.

## Decisions

- **A flag on `eval compare`, not a new sub-command.** The flag inherits the run-level refusals, the `note:` line and the bin flags of the command it sits on, and adds one option to the reference instead of a command that would repeat six of its options. The document is built before the table is printed and written last, so stdout and `compare.json` are the same bytes with and without it.
- **A new document, not new keys in `compare.json`.** That format is closed, holds 2 to 4 runs keyed by run id and has no frames. Keys `a` and `b` keep the schema closed and let a run be compared with itself.
- **Notes travel in the document.** A caller of the route cannot read stdout, so the lines `eval compare` prints beside its numbers (a run that stopped early, a config difference) are in `notes`, with the preset warning and the note about distances only one run has. For the partial line, N is the number of the run's scene folders that hold a `metrics.json`.
- **Per-output totals only.** A sum over outputs would count one object under `single` and again under `fused`.
- **Row order and sorted keys.** Frames by time, boxes by annotation row, predictions by `boxes.parquet` row, outputs by agent then source; the writer sorts keys. No clock, host name or path is in the document.

## Risks

- **Size.** One entry per ground-truth box and per true or false positive of the scene: larger than a frame body, fetched once per scene and run pair. Part 2 set the line for a per-frame form at a body above 10 MB for one scene. Part 1's verification on one real scene of the aerial-ground dataset gave a body well below it, and part 2's verification measures a scene of a second dataset (the numbers are in the pull requests, not here). So the block reads the whole document once per pair, and scrubbing costs nothing. If a measured body goes above the line, the per-frame form is taken up again as a part of its own.
- **Build cost.** Every build reads both runs' `outcomes.json` and calls `build_compare`, which also builds the per-object table of `compare.json` that this document does not use. Part 2 set the line for a cache at a build above 0.5 s; part 1's measured request on that real scene took longer, so the route now keeps the last four documents (`coperceive/evalview.py` `box_comparison`), keyed by the predictions root, the scene and both run ids, and serves one again while the modification time and size of every file its build reads are unchanged: each run's `run.json`, the scene's `metrics.json`, `outcomes.json` and `matches.parquet`, and the names of the run's scene folders that hold a `metrics.json` (the count in the line of a run that stopped early). Ids and file links are checked on every request before the cache is looked at. A per-frame form would not have helped: the scene totals and bins need every record of the scene, so each per-frame request would build the whole document again.
- **Occlusion is real only where boxes carry visibility.** Elsewhere every box is in `unknown`, and the document says so by bin name.
- **Scores are rounded to six decimals in `outcomes.json`**, so a bin's AP can differ from `eval compare` without `--from-scores` (an open point listed in `docs/eval-spec.md`, C.3). The document compares like with like: both runs from stored records.
- **One run with `outcomes.json` and one without.** A box then takes its distance from the run that has one, and the other run's objects and AP fall in the `unknown` distance bin, as in `eval compare --from-scores`. A bin's difference classes and that run's `n_objects` then describe different boxes. `distance_source` says `unavailable` and `notes` names the run to evaluate again, which is the remedy.
- **Rows only one evaluation holds (`absent`)** have two causes. Under the connected union, another agent's box is added to a `fused` output only when a LiDAR return lies inside it, and every such box is added where the scene holds no sweep at that time (`coperceive/evaluation/evaluate.py:341` `_union_gt`). A run evaluated on the scene with its point data and a run evaluated on a copy without it therefore hold different rows for a `fused` output. And a scene prepared again between the two evaluations can shift annotation rows: rows only one run holds show as `absent`, but rows that moved cannot be detected from the stored records. Both runs should be evaluated on the same copy of the scene.
