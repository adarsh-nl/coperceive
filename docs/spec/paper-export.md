# Paper export

`coperceive export paper` writes one zip for Overleaf. It works on a single scored run (`metrics.json` and, for the precision-recall figure, `matches.parquet`). Richer inputs are optional. A missing file is a sentence in `notes.txt` and in the matching `.tex` file.

## Zip

| Path | Contents |
| --- | --- |
| `manifest.json` | `coperceive-paper-export` version 1. `run_ids`, `repro_card_ids`, `inputs`, `notes`, `files`. |
| `tables/metrics.tex` | booktabs table. siunitx `S` columns. The caption names the protocol, then the evaluation preset when the scenes record one ([Evaluation preset in captions](#evaluation-preset-in-captions)). |
| `tables/comparison.tex`, `tables/breakdowns.tex` | Breakdown tables when a comparison file is present. Each caption names the protocol, then the evaluation preset of the compared runs when `compare.json` records `run_presets`. |
| `tables/failures.tex` | Worst frames when a failure file is present. |
| `figures/pr.pdf`, `figures/pr.svg` | Precision-recall curves. |
| `figures/breakdown.pdf`, `figures/breakdown.svg` | Grouped bars for the first breakdown. |
| `figures/degradation.pdf`, `figures/degradation.svg` | Degradation lines. |
| `qualitative/` | Bird's-eye and camera PNG and PDF for allowed frames. |
| `qualitative/<scene>_<time>_comparison.png`, `.pdf` | Run A beside run B, with `--against` only ([Two runs side by side](#two-runs-side-by-side)). |
| `figures/comparison_<scene>.pdf`, `.svg` | AP of both runs per distance and occlusion bin, with `--against` only. |

Numbers use a fixed number of decimal places. Bold marks the best value in a column of the metric table, and the best run in each breakdown row. The palette is Wong, Nature Methods 8, 441 (2011).

## Evaluation preset in captions

A result scored with `coperceive eval run --preset` records the evaluation preset beside its config ([Evaluate, Evaluation presets](../eval.md#evaluation-presets)). The captions say which one the numbers of a table were scored under, after the protocol:

- Every scene of the metrics table, or every run of a breakdown table, records the same preset: `evaluation preset: <id>`.
- They record different presets, or only some record one: `mixed presets: <id>, <id>, none`. `none` stands for results without a preset, and an id that appears under two hashes is followed by the start of each hash.
- None records a preset: the caption is the one it was before presets existed.

The breakdown tables read the runs' presets from `run_presets` in `compare.json`, which `coperceive eval compare --json` writes when at least one run records a preset.

## Optional inputs

Discovered next to the run when `--run` and `--predictions` are set, or passed explicitly. An explicit file with the wrong `format` stops the export. A discovered file with the wrong format is ignored.

| File | Format | Producer |
| --- | --- | --- |
| `compare.json` | `coperceive-compare` version 1 | `coperceive eval compare --json PATH` |
| `failures.json` | `coperceive-failures` version 1 or 2 (the table uses `frames`, which both have) | `coperceive eval failures --json PATH` |
| `degradation.json` | `coperceive-degradation` version 1 | No command writes it. Pass a file of the form below with `--degradation`. |
| `repro-card.json` or `repro-cards/*.json` | `coperceive-repro-card`, id `card-` plus 12 hex digits | `coperceive repro export --out PATH` |
| `bookmarks.json` | `{ "frames": [ { "scene_id", "time_us", "agent_id", "sensor_id" } ] }` | Bookmark list, when that feature is present |

These commands write to the path you name. The export finds a file by itself when it lies in the run's folder, `PREDICTIONS/RUN_ID/`, under the name in the table.

`coperceive-degradation` is:

```json
{
  "format": "coperceive-degradation",
  "format_version": 1,
  "x_label": "Latency (frames)",
  "y_label": "AP",
  "series": [
    {"name": "model", "points": [{"level": 0, "value": 0.7}, {"level": 2, "value": 0.4}]}
  ]
}
```

A flat series is also accepted: objects with `name` or `label`, `level`, and `value`.

## Qualitative frames

The dataset id is read from the scene manifest (`dataset` string or `dataset.id`). When that key is absent, a clock note that says fixture or synthetic is a fixture. The map name is not a dataset id.

The allow list defaults to `fixture` and `synthetic`. `griffin` and `carla` are drawn only when `--allow-dataset` names them (or the paper dialog's Allow Griffin / Allow CARLA boxes). `opv2v`, `v2xset`, and `v2v4real` are never drawn, including when someone asks for them. The licence decision for the other datasets is still open, so they stay off unless a person opts in for that export.

Frames are the matplotlib bird's-eye and camera overlay, the same figures as `export bev` and `export overlay`, in the light theme, with the existing legend. They take the settings of the other paper figures: a white page, fonts embedded in the PDF as TrueType, and a fixed date in the PDF, so two exports of the same frame are the same bytes. They are written into the zip at export time and are not stored in the repository.

`--colour-by type|agent` (also `--color-by`; the Paper panel's **Colour agents by**) chooses how the frames colour agents. `type`, the command-line default, gives every agent the colour of its type, and the frames are then drawn exactly as before the option existed. `agent` gives each agent the colour it has in the viewer, a legend that names the agents, and in the bird's-eye frame a thin dark edge on agent-coloured lines, filled boxes and lidar points so the light palette colours stay visible on the light theme; the Paper panel shows the choice when Qualitative frames is ticked and starts on Agent. Nothing else in the zip depends on it. The details are under "Agent colours in the figures" on [the viewer page](../viewer.md).

## Two runs side by side

```bash
coperceive export paper --out paper.zip --predictions PREDICTIONS --scenes SCENES \
  --run model-a --against model-b --qualitative \
  --frames '[{"scene_id": "SCENE_ID", "time_us": TIME_US}]'
```

`--against` names a second run. For each frame the zip also holds the two bird's-eye panels of [Two runs side by side](../viewer.md#two-runs-side-by-side) (run A is `--run`, run B is `--against`), and for each scene of those frames the bars of both runs per distance and occlusion bin. They are separate files, so a paper can place them apart. `--agent` and `--source` choose the output they show, and `--radius-m` limits the panels to that many metres around the output's agent.

- The option needs `--run`, `--predictions`, `--qualitative` and at least one frame (`--frames` or bookmarks). It says which one is missing.
- Two runs that cannot be compared stop the export with the sentence of `coperceive eval compare`, and no zip is written: a zip without the figure would look complete.
- The panels show a frame, so they follow the allow list above: they are never drawn for `opv2v`, `v2xset` and `v2v4real`. The bars hold scores only, like the tables, and are written for every dataset.
- The two-run files are added to the zip; every table and figure of run A is the same with and without them. In `manifest.json`, `run_ids` lists both runs and `inputs` has `box_comparison`. `notes` also holds the lines of the box comparison: a run that stopped early, another config or evaluation preset. Read the bars with them.
- The bars use no colour: run A is filled and run B hatched.

In the app, the Paper panel's **Run A beside run B** box does the same for the frame shown. It appears with **Qualitative frames** and needs a run under **Run** and one under **Compare** in the Predictions block; the output is the one shown there. **Radius around the agent (m)** is `--radius-m`; left empty, the panels show every box the evaluations judged, as the command does. `POST /api/scenes/{id}/export/paper` takes `against`, `agent_id`, `source` and `radius_m`.
