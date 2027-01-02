# Evaluate predictions

Put a model's boxes beside schema 1 scenes, match them to the ground truth, and read the table. The screenshot is the evaluation page with synthetic fixtures.

## Steps

1. Import boxes. `coperceive predictions import` writes `run.json` and one `boxes.parquet` per scene. `--score-note` is required:

    ```bash
    coperceive predictions import boxes.jsonl --run det-v1 --root /data/demo/scenes \
      --score-note "sigmoid of the class logit"
    ```

    For a scene the model found nothing in, import the empty file with `--scene <scene id>` and name the source as the run does, for example `--source-note single="own sensors"`. Each import writes `run.json` again, so repeat the run's `--model`, `--score-note` and every `--source-note`, and give all its classes with `--categories`; otherwise the scenes you imported before no longer fit it. When the scene has one agent, its missed objects then count in the score. With more agents nothing says whose boxes are missing; the command tells you so ([which outputs are recorded](../spec/predictions.md#import)).

2. Match and report:

    ```bash
    coperceive eval run det-v1 --root /data/demo/scenes
    coperceive eval report det-v1 --root /data/demo/scenes
    ```

    A scene without a box counts as missed objects when the run records whose boxes it lacks, as `coperceive model run` does. An error `the run does not record whose output this scene lacks` comes from a run made by an earlier version or another tool: run the model on that scene again with `--force`. If that gives the same error, the model's ego rule names no agent of the scene; leave the scene out by naming the others with `--scenes`, and say so beside the score. The scene gets no new result. If it was scored before, `eval report` still shows the earlier one, with a note.

    An error `the boxes belong to another preparation of this scene` means that the scene was prepared again with other sensor data, poses, calibration or manifest entries after the model ran: run the model on it again with `--force`, or score against the scenes the run used.

3. Compare two to four run ids with `coperceive eval compare`. The help text says two runs keep the b − a table.

## Score a model run in one step

`coperceive model run` writes `run.json` and `boxes.parquet`; on its own it does not score. Add `--evaluate` and it scores the run as step 2's `eval run` would, on the same scenes and predictions, under the run's protocol:

```bash
coperceive model run <plugin> --scenes /path/to/scenes --out /path/to/predictions \
  --run-id my-run --protocol default --evaluate
coperceive eval report my-run --root /path/to/scenes --predictions /path/to/predictions
```

- `--eval-config PATH` passes an evaluation config (as `eval run --config`). Its `protocol` must agree with `--protocol`; a disagreement or a config that does not load is an error before the model runs.
- `--eval-preset ID` scores under a built-in [evaluation preset](#evaluation-presets) (as `eval run --preset`). It needs `--evaluate`. An unknown id, or a `--protocol` or `--eval-config` that says something else than the preset locks, is an error before the model runs; the message names both values and says which flag to drop.
- With `--slurm`, scoring is a step of the same job, after the run has been copied home, on the scenes the job staged; `metrics.json` comes home with the predictions.
- The run directory gains `evaluation.json`: that scoring ran, the protocol, and the SHA-256 of the config it used ([Predictions, `evaluation.json`](../spec/predictions.md#evaluationjson)). `eval run` writes the same file. If you score the run again and that fails, the earlier results stay and the reason is in `evaluation.failed.json`.
- Exit codes: the model's own (`0`, `1`, `3`, `4`) always wins; `5` means the run completed and scoring failed ([model-plugin spec §Exit codes](../spec/model-plugin.md#exit-codes)). A partial run is still scored on its finished scenes, but a run that was asked to stop (Ctrl-C, a cancel, a job at its time limit) is not: run the same command again to finish and score it.

**In the desktop app:** New evaluation's **Score the run after it finishes** (on by default for a built-in model) adds the same scoring step to the app's job, under the AP protocol chosen above. The step runs after the model and before the job exits, on the run's own scenes and output directory (the app's run is written in place, so nothing is copied home). The job watch then reads the run's `evaluation.json`:

- **Scored.** It shows the AP protocol and the number of scenes scored.
- **Model finished, scoring failed.** The job exited 5. The panel shows the record's error, or, when the run left no `run.json`, the stderr tail.
- **Not scored: the model did not finish.** The job was a model failure or a timeout, and it keeps the existing failure panel.

The app does not show AP numbers yet: per-scene AP is in each scene's `metrics.json`, and the run's pooled AP is what `eval report` prints.

## AP protocol

The same predictions score differently under different AP protocols, so the protocol is chosen **per run and recorded with it**. There are two:

- **Default**: OpenCOOD-style: per-frame ranking, ground truth from every connected agent within 70 m.
- **Legacy (v0.1.1)**: for numbers comparable to v0.1.1 (pooled ranking, each output against its own agent's ground truth).

On the command line, `coperceive eval run <run> --root <scenes> --protocol legacy` (or `protocol: legacy` in the eval YAML) selects one. In the app, **New evaluation → AP protocol** records the choice in the run plan and passes it to `model run`; the run then records it in `run.json` provenance, and a later `eval run` without `--protocol` or a config protocol uses it. An explicit `--protocol` or a config file's `protocol` key wins over the recorded value.

`eval report` prints the protocol above its table. `eval compare` refuses runs evaluated under different protocols: AP under another protocol is another quantity. The app's viewer shows the same protocol line and offers only runs with the same protocol in its Compare menu.

## Evaluation presets

An evaluation preset is a named, locked set of evaluation rules. Use one when a number has to be comparable with someone else's, or with a documented table:

```bash
coperceive eval presets list
coperceive eval presets show opencood-style-v1
coperceive eval run det-v1 --root /data/demo/scenes --preset coperceive-default-v1
```

- `list` prints the built-in evaluation presets. `show` prints one: every value with its source, the dataset, split, classes and noise setting it assumes, and where it deviates from the protocol it approximates.
- The result records the preset's id and hash beside its config, in `evaluation.json` and in each scene's `metrics.json`, and `eval report` prints them under the protocol line.
- `eval run` compares what the preset assumes with what `run.json` records and prints one line per assumption: `matches`, `contradicts`, or `not reported` when the run records nothing to compare with (today only the classes and the noise setting can be compared). A contradiction is a `warning:` and the run is still scored; add `--strict-requirements` to stop before scoring instead. `coperceive-default-v1` assumes nothing, so it suits any run; `opencood-style-v1` assumes a test split, the class `vehicle` and no noise, so name it only for a run that meets them.
- `eval compare` prints a `warning:` when two runs were scored under different evaluation presets, or only one of them under a preset, and says to score both under one. Runs under different protocols or threshold lists are still refused.
- It also prints a `warning:` when a scene was [prepared again](../eval.md#comparing-runs-of-a-scene-that-was-prepared-again) between the two runs, and names the scenes.
- `--preset` together with a `--config` or `--protocol` that says something else is an error. The message names both values and says which flag to drop. A config file counts as a whole: a key it does not state takes its default, so a file that repeats only some of a preset's values is refused when the defaults of the others differ from the preset.
- For rules of your own, keep using `--config`. The result then records no evaluation preset.

These are not the dataset download presets of `coperceive download` and `coperceive dataset`. More in [Evaluate, Evaluation presets](../eval.md#evaluation-presets).

## Find where a run fails

After `eval run`, three commands answer "which frames, and where":

```bash
# The worst frames, and every miss and false positive of the run counted per cause
coperceive eval failures det-v1 --root /data/demo/scenes --group-by distance,class,agents
# The 20 worst frames for one bucket
coperceive eval failures det-v1 --root /data/demo/scenes --group-by class \
  --list bucket:class=pedestrian --top 20
# The frames where det-v2 is worse than det-v1
coperceive eval failures det-v2 --root /data/demo/scenes --against det-v1
```

- The buckets of a cause add up to the run's misses and false positives. A cause is a label for where failures were counted, not a claim about why the model failed.
- `occlusion` is `unknown` on a dataset that records no visibility. `pose_disagreement` and `timing_gap` are measured on the scene's own poses and labels; they read the scene tables, never the points.
- `--list fusion-worse` lists the frames where the fused output did worse than the same agent alone, compared on that agent's own boxes.
- "Did adding an agent make it worse?" needs two runs, one with the agent and one without. Pass the run without it to `--against`.
- `--json PATH` writes the document; put it in the run folder as `failures.json` and the paper export and a bundle's `worst:N` use its ranking.

Definitions, units and bin edges: [Evaluate, "Failure groups and lists"](../eval.md#failure-groups-and-lists).

The demo's own run id is `demo` after `coperceive demo create`. That run is labelled as a simulated detector in the generator, not as a trained model.

## Export the tables for a paper

`coperceive export paper` writes one zip of LaTeX tables and figures for a scored run; the viewer's Export dialog has the same export under **Paper**. To let a reader go from a number to the run behind it, add the runs' capsules, here for `my-run` of [Score a model run in one step](#score-a-model-run-in-one-step):

```bash
# Write the run's capsule into its folder, then export
coperceive repro export my-run --capsule --allow-no-job-spec --root /path/to/scenes \
  --predictions /path/to/predictions --out /path/to/predictions/my-run/capsule.json
coperceive export paper --run my-run --predictions /path/to/predictions \
  --capsules --capsule-base-url https://example.org/my-paper --out paper.zip
```

- `--allow-no-job-spec` is for a run made without `--slurm`, as `my-run` was: its capsule describes the run and holds no job. Leave it out for a run planned with `--slurm` or submitted by the desktop app, unless the app said that it wrote no job spec.
- Imported predictions, such as `det-v1`, cannot have a capsule. Leave out `--capsule` and `--allow-no-job-spec`: the command then writes the run's version 1 repro card to the same file, and the export packs it and labels it as one.
- Each row of the metrics table, and each run's column of a comparison, then shows its capsule's id. The legend under the table names the file in the zip and its SHA-256.
- With an address the ids are links to `<address>/capsules/<file>`. Load `hyperref` in the paper and publish the zip's `capsules` folder at that address. A capsule names your job's settings, such as the partition, so read it first. Leave the address out for plain ids.
- A run without a capsule gets no mark, and the command says which command writes one. After you score a run again its old capsule no longer matches, and neither does an old `compare.json` that counts other results: the export leaves the capsule out of that table and says so.

What is compared, and the files: [Paper export, "Capsules"](../spec/paper-export.md#capsules).

## More detail

- [Evaluate](../eval.md)
- [Predictions](../spec/predictions.md)
- [Evaluation decision](../adr/0010-eval-predictions.md)
