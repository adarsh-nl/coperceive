# Submit to the leaderboard

The leaderboard is one static page of the project site (`leaderboard/` beside the landing page). It is built from capsules that people submit by pull request. It has no server, no accounts and no tracking, and the page loads nothing when you open it.

Each table holds the results of one dataset, on one set of scenes, scored under one [evaluation preset](../eval.md#evaluation-presets). Results scored under different presets are never ranked together. A table is ranked by the pooled mean AP over all classes at the preset's display threshold, highest first; equal values share a rank.

Every value on the page is **measured**: it is the score the result's capsule records. No value comes from a paper.

## What you need

- A finished cluster run of `coperceive model run --slurm`, run over every scene of the split you report, with no `--perturb` and no noise added by the plugin.
- The run scored under a built-in preset: `coperceive eval run --preset ID`, or `--eval-preset ID` on the model run. `coperceive eval presets list` names the presets.
- A `dataset.json` beside the scenes that names the dataset, such as `{"id": "my-dataset", "version": "1"}`. The capsule reads the dataset's name from it; without it the result cannot be put in a table.
- Its capsule, from [Capsule of a cluster run](../eval.md#capsule-of-a-cluster-run): `coperceive repro export RUN --capsule --root SCENES --out capsule.json`.
- The right to publish the result. The check does not read a dataset's licence or terms: submit only scores that the terms of the dataset you used let you publish. The maintainers review every pull request.

## Steps

1. Write the leaderboard form of the capsule into your clone of the repository:

    ```bash
    coperceive repro leaderboard prepare capsule.json --out site/leaderboard/capsules
    ```

    It writes `site/leaderboard/capsules/<id>.json`, and makes the folder if it is missing. A `--out` whose name ends in `.json` is the file itself. Keep your own `capsule.json`: it is the one that can run the job again.

2. Write the board and check everything:

    ```bash
    coperceive repro leaderboard build site/leaderboard
    coperceive repro leaderboard check site/leaderboard
    ```

3. Open a pull request with the new capsule file and `site/leaderboard/board.json`. CI runs the same check. Do not edit a capsule by hand: its ids are hashes of its content, and the check refuses a changed file.

## What the leaderboard form leaves out

A capsule names your site: the job script's settings (partition, GPU request, node features, modules, the scratch folder), the scheduler request, the paths it read and the job number (for a run from a job array also the number of its task). It also names every scene. Two more fields are free-form and can name either: the arguments the pipeline was given (their values hold the paths it read) and the plugin's own report (its metrics file, copied whole). The leaderboard form sets each of these to `null` or an empty list and lists it under `unknown`. The table's scores come from the capsule's pooled results, which the form keeps. It keeps what was run: the dataset, the number of scenes and the sha256 of their sorted names, the model, the checkpoint's hashes, the evaluation config and preset, the code commits the run reported and the environment. The environment is the one coperceive ran in on the cluster: the versions of its own Python and packages, not of the Python environment a plugin runs its model in.

The sha256 of the scene names is taken over the sorted names, one per line, each followed by a line feed. Two results on the same scenes have the same hash, so they share a table; anyone with the dataset can compute it to see which scenes a table covers.

Because the job is left out, the leaderboard form describes the run but cannot render its job script again; your own capsule can.

## What the check refuses

Each refusal names the field, says what is wrong and what to run. A capsule is refused when:

- it is not a capsule (repro card version 2), fails its own card check (schema, a path, host or account name in it, ids that are not its content's), or is larger than 1 MiB. For a path, host or account name, remove it from the run's files or settings, export the capsule again and prepare it;
- it still names your site or a scene: write it with `prepare`;
- its evaluation preset is missing, not a built-in preset, has another hash than the built-in one, or the scenes were scored with another config than the preset fixes;
- the run did not finish, or not every scene of its split was run and scored;
- the dataset's name or the checkpoint's hash is unknown;
- the run had faults injected, or the plugin added noise while it evaluated;
- it has no pooled mean AP at the preset's display threshold;
- the file is not named `<id>.json`, or the same experiment is already on the board.

The `capsules` folder holds `README.md` and capsules only. Hidden entries (a name that starts with `.`) are skipped; any other entry is read as a capsule and refused unless it is one. A folder or a link there is refused.

## Which of the project's own runs are listed

A row marked **Maintainers' run** is one of the project's own runs. The mark comes from `site/leaderboard/maintainers.json`, a list of capsule ids that only the maintainers change:

```json
{"maintainers_runs": ["card-0123456789ab"]}
```

The mark changes no rank. Leave the file alone when you submit a result; a pull request that marks a submitted result as the maintainers' is not accepted. `check` and `build` refuse a file of another shape, an id listed twice, and an id whose capsule is not in the `capsules` folder. A folder without the file marks nothing.

The runs the project lists are of the released checkpoints of the [Griffin plugin](../models.md#griffin-plugin-pluginsgriffin) for the vehicle: `vehicle-side`, `early-fusion` and `instance-fusion`, each over the ten validation scenes. A run is added only when it gives the same number of boxes in every scene as an earlier verified run and the same score to within 0.0005, and only when the terms on the dataset's page, read for that pull request, do not forbid it. Until a run meets all of this, it is not on the board. Griffin's authors ask to be cited: see [Citation](../datasets/griffin.md#citation). The `drone-side` model is not ranked: its boxes come from the drone's cameras, so they do not belong beside the vehicle's results.

The project's own runs on V2XSet are not listed, because the project's dataset catalog records the licence of that dataset's data as unknown. A run without a capsule is not listed either. The page says the same, with and without results.

## Commands

| Command | What it does |
|---|---|
| `coperceive repro leaderboard prepare CAPSULE --out FOLDER` | Writes the leaderboard form of a capsule as `FOLDER/<id>.json`, making the folder when it is missing; a `--out` whose name ends in `.json` is the file itself. Writes nothing when the capsule breaks a rule the form cannot fix. |
| `coperceive repro leaderboard check PATH` | Checks one leaderboard capsule, or a leaderboard folder: every file in its `capsules` folder, the ids in its `maintainers.json`, and that its `board.json` is the one `build` writes. Prints every problem and exits with 1. |
| `coperceive repro leaderboard build FOLDER` | Checks every capsule of the folder and writes `FOLDER/board.json`. Writes nothing when a capsule is refused. |

The site build reads `board.json`, refuses to build when an entry of `capsules` (other than `README.md` and hidden ones) is not on the board with the sha256 of its bytes or a listed file is missing, and writes the page with a copy of each capsule beside it, linked from its row. The refusal comes first, before anything is bundled and before `dist/` is touched: `npm run build` exits with 1 and prints each problem, for example `site/leaderboard/capsules/<file> is not on the board as it is.` followed by the command that writes the board again.
