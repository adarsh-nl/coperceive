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
| `compare.json` | `coperceive-compare` version 1 | `coperceive eval compare --json` (draft, not on this branch) |
| `failures.json` | `coperceive-failures` version 1 or 2 (the table uses `frames`, which both have) | `coperceive eval failures --json` (draft, not on this branch) |
| `degradation.json` | `coperceive-degradation` version 1 | Not written yet. A robustness sweep can drop this file. |
| `repro-card.json` or `repro-cards/*.json` | `coperceive-repro-card`, id `card-` plus 12 hex digits | `coperceive repro export` (draft, not on this branch) |
| `bookmarks.json` | `{ "frames": [ { "scene_id", "time_us", "agent_id", "sensor_id" } ] }` | Bookmark list, when that feature is present |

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

Frames are the matplotlib bird's-eye and camera overlay, the same figures as `export bev` and `export overlay`, in the light theme, with the existing legend. They are written into the zip at export time and are not stored in the repository.

`--colour-by type|agent` (also `--color-by`; the Paper panel's **Colour agents by**) chooses how the frames colour agents. `type`, the command-line default, gives every agent the colour of its type, and the frames are then drawn exactly as before the option existed. `agent` gives each agent the colour it has in the viewer, a legend that names the agents, and in the bird's-eye frame a thin dark edge on agent-coloured lines, filled boxes and lidar points so the light palette colours stay visible on the light theme; the Paper panel shows the choice when Qualitative frames is ticked and starts on Agent. Nothing else in the zip depends on it. The details are under "Agent colours in the figures" on [the viewer page](../viewer.md).
