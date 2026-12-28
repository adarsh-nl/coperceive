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

## Capsules

`--capsules` (the Paper panel's **Reproducibility capsules**) ties each result to the [capsule](repro-card.md) of the run it comes from. It is off by default, and without it no byte of the zip changes. With it:

| Path | What changes |
| --- | --- |
| `capsules/` | One file per run that a table marks: the run's capsule, byte for byte. |
| `tables/metrics.tex` | A last column **Capsule** with the capsule's id (`card-` and 12 hex digits) in each row, and a legend under the table. |
| `tables/comparison.tex`, `tables/breakdowns.tex` | A last row **Capsule** with the id under each run's column, and a legend under each table. Run ids in the headers are escaped for LaTeX. |
| `manifest.json` | A key `capsules`. The ids join `repro_card_ids`. |
| `README.txt`, `notes.txt` | What the folder is; one sentence for each run without a mark, and for each mark beside numbers that were not compared. |

**Where a capsule is read.** `capsule.json` in the run's folder, or for the run of an opened bundle the bundle's `repro/card.json`: the file the viewer's [Capsule fold](../viewer.md#capsule) shows, under the same check. Nothing is searched for elsewhere and no capsule is made. A version 1 repro card at that place is packed too, and the legend says it is one: it is the only document a run that `coperceive model run` did not make can have.

**File names.** `capsules/run-<run id>.json` for a run id of at most 80 lower-case letters, digits, `.`, `_` and `-`. Any other run id gives `capsules/id-<first 12 digits of the run id's sha256>-<its plain characters>.json`, so that two runs never share a file, also on a system that ignores letter case.

**Links.** `--capsule-base-url URL` is the address where you will publish the zip's contents. Each id then links to `URL/capsules/<file>` with `\href`, and the `.tex` file says in a comment at its top that it needs `hyperref`. Without an address the ids are plain text and no package is added. The legend is there in both cases, because a printed page has no links: it gives each id's run, its file in the zip and the file's SHA-256. The address must be a whole `http` or `https` address, without an account, a password, an access token, a `?` or a `#`, and with every other special character percent-encoded. It is written into the `.tex` files and the manifest and nowhere else; nothing is contacted, so check the links after you publish the folder.

**Before you publish.** The files are complete capsules. They hold no path of a home folder and no account or host name, but they do name the job's settings (partition, GPU request, node features, modules, job number) and every scene. Read them before you publish the folder.

**For a reader of the paper.** Follow the link, or take the file that the legend names from the published folder. Its SHA-256 (for example `sha256sum FILE`) must be the one in the legend. `coperceive repro check FILE` then checks the document. A capsule holds no data and no weights: to run its job again, a reader needs their own copies ([Running a capsule's job again](repro-card.md#running-a-capsules-job-again)).

**Does the capsule belong to the numbers?** A capsule is linked only when nothing it records contradicts the table:

- its run id, always (the viewer's check);
- the hash of the evaluation config and the evaluation preset, against every `metrics.json` of the table;
- the scores: a capsule's pooled scores are built again from the run folder and compared as `coperceive repro check --predictions --run-id` does, and the precision, recall and AP that the table prints for each scene must be what that scene's counts and match file give; a version 1 card's scores are compared scene by scene;
- for the breakdown tables also what `compare.json` states: the protocol, the thresholds, the run's evaluation preset (a comparison without `run_presets` was made from scores without one), and for each output the true positives, misses and false positives counted from its `objects`. They must be the capsule's counts. When the comparison covers fewer objects, because it was made over some of the scenes, they must not be higher.

A capsule that contradicts the table is left out, without a mark or a link, and named with the reason. The export is still written. A capsule without scores, and the capsule of an opened bundle (which holds only part of the run's match files, so only the counts are compared), is linked with a sentence that says which numbers were not compared.

**What stays open.** The AP of a bin (distance, occlusion, class or agent count) is in no capsule. The manifest and the notes say so for every breakdown table with a mark. A comparison made from scores with the same counts but another ranking of the same boxes is not detected, so run `coperceive eval compare --json` again after you score a run again.

**In the manifest.** `format_version` stays 1: the key is only added, and only when asked for.

```json
"capsules": {
  "base_url": null,
  "linked": [
    {"run_id": "det-v1", "tables": ["tables/metrics.tex", "tables/comparison.tex"],
     "file": "capsules/run-det-v1.json", "card_id": "card-0123456789ab", "schema_version": 2,
     "sha256": "...", "size_bytes": 5120,
     "compared": {"tables/metrics.tex": ["run_id", "evaluation", "scores"],
                  "tables/comparison.tex": ["run_id", "protocol", "counts"]},
     "not_compared": {"tables/comparison.tex": "the AP of a bin is in no capsule, ..."}}
  ],
  "not_linked": [
    {"run_id": "det-v2", "tables": ["tables/comparison.tex", "tables/breakdowns.tex"],
     "state": "missing", "reason": "the run folder has no capsule.json",
     "command": "coperceive repro export det-v2 --capsule --root SCENES ..."}
  ]
}
```

`compared` says for each table what was held against it: `run_id`; `evaluation`, the config's hash and the preset; `scores`, the scores of the metrics table; `protocol`, a comparison's protocol, thresholds and preset; `counts`, a comparison's true positives, misses and false positives. `not_compared` gives, for each table with numbers that were not compared, the reason. `state` is `missing`, `refused` (the file fails its check) or `differs` (it is the capsule of other numbers). `command` writes the missing file. A run can be in both lists, with different `tables`. The command prints the same sentences, and the export route returns the object as `capsules`.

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
- `--radius-m` changes the two-run panels only: the bars, the tables and the [capsules](#capsules) are the same with and without it.
- `--capsules` can be used in the same export and marks the tables only. The two-run figures carry no mark, and run B's [capsule](#capsules) is in the zip only when a table shows run B.

In the app, the Paper panel's **Run A beside run B** box does the same for the frame shown. It appears with **Qualitative frames** and needs a run under **Run** and one under **Compare** in the Predictions block; the output is the one shown there. **Radius around the agent (m)** is `--radius-m`; left empty, the panels show every box the evaluations judged, as the command does. `POST /api/scenes/{id}/export/paper` takes `against`, `agent_id`, `source` and `radius_m`.
