# Agent contribution

What does each cooperating agent add to the ego's result? Coperceive answers it by leaving one agent out at a time: the same model runs again on the same scenes with that agent removed from its frames, and the two evaluated runs are compared box by box. The ego is never left out.

This is not the same as an agent's [share in the fusion](../spec/feature-capture.md#fusion-weights), which a run with `--capture-features` can save for the viewer: a share describes one step inside the model, not whether the boxes got better.

Two commands do it. Neither runs a model:

- `coperceive eval contribution plan` prints the runs to make, with the exact `model run` commands.
- `coperceive eval contribution report` compares the clean run with those runs and writes a JSON document and a CSV table.

Both read the model's manifest to know which agents the model takes: the installed plugin the clean run names, or the file given with `--manifest PATH`. Its digest must be the one the clean run recorded.

## 1. Make and evaluate the clean run

Run the model without `--perturb` and evaluate it, for example with `coperceive model run <plugin> ... --run-id clean --evaluate`. Leave out `--agents`: the plan assumes the model's own choice of agents.

## 2. Print the plan

```bash
coperceive eval contribution plan clean --root SCENES --predictions PREDICTIONS
```

For each evaluated scene the plan names the ego, which is kept, and the agents that are left out in turn. The ego is the one `model run` keeps for a fault spec, worked out with the clean run's options: the model's own ego when its manifest states an ego rule (the OpenCOOD models use the agent `--option ego_agent` names, else the first vehicle), otherwise the first agent the run includes. A scene whose fused boxes belong to another agent than that ego (the model chose an ego of its own) is not planned, and the plan says so.

Then it prints one `coperceive model run` command per agent id, quoted for a POSIX shell and with every value written as `--flag=value` (so an id or a path that starts with `-` stays a value), with:

- the clean run's plugin, model and options (the options whose value is not the manifest's default), its plugin interpreter if it had one, and `--source` when the clean run's outputs show a source other than the model's first;
- `--run-id=clean-without-<agent>` (an agent id with a character a run id cannot hold becomes `agent-` and 12 hex digits of its SHA-256);
- `--scene-ids=` the scenes in which that agent cooperates (a scene id with a comma cannot be passed, and the plan refuses it);
- `--perturb='{"agents":{"<agent>":{"drop":true}},"format":"coperceive-fault-spec","format_version":2,"seed":0}'`, the fault spec that leaves the agent out (see [Perturbations](../spec/perturbations.md));
- `--evaluate` with the clean run's evaluation preset, or the protocol that gives the clean run's config.

For a model that declares its checkpoint option (every OpenCOOD zoo entry does), the commands pass the checkpoint path the clean run recorded while that path is a file with the recorded MD5. A clean run made with `--slurm` recorded the path of the copy staged into its job's scratch, not the file it was given: the plan then leaves that option out of the commands and prints a note, as it does when the file at the recorded path has changed. Give the checkpoint file with `--checkpoint PATH`; its MD5 must be the one `run.json` records, and the plan refuses another file.

If the clean run was scored with a config file, pass the same file with `--eval-config PATH`: the plan refuses scoring that would differ from the clean run's. The plan also refuses a clean run made with a fault spec, a run without model provenance, a manifest that is not the one the run used, and a scene that has no ego under the model's ego rule (see Limits).

`run.json` does not record `--media-root` and `--raw-root`. For a model that reads camera images or raw files the plan prints a note: add the options the clean run had to every command. An image that cannot be found is left out of the frame, so a run without the clean run's media roots would see other inputs.

The output can be saved as a shell script: every line that is not a command starts with `#`, and the ids in those lines are quoted. Run the printed commands as they are, or add the `--slurm` options of [Run a model](run-a-model.md) to make each one a cluster job. The last line of the plan is the `report` command; it lists the run ids after `--`.

## 3. Compare

```bash
coperceive eval contribution report clean clean-without-car-2 clean-without-rsu-1 \
  --root SCENES --predictions PREDICTIONS --json contribution.json --csv contribution.csv
```

It prints one line per agent, over the ego's result: frames with the agent left out, kept, moved, lost and gained boxes, the measure, and the mean AP with the agent, without it and the difference, per threshold. `--json` without a path prints the document instead. `--moved-m M` sets the distance above which a paired box counts as moved (default 0.5 m).

The report refuses runs that do not belong together, and says which value differs and what to do: a run that does more than drop one agent, two runs that drop the same agent, another plugin, plugin version, manifest, model, checkpoint (by digest), options or interpreter (the checkpoint option itself is not compared when both runs recorded the checkpoint's digest: a Slurm job records the path of its own scratch copy), another evaluation config or preset, a run that did not complete or has a scene that is not evaluated, a scene the clean run did not evaluate, a run that lacks a scene the plan gives its agent or has one the plan does not, and a run that kept another ego than the plan.

## 4. In the viewer

The viewer reads the document from one place: `contribution.json` in the clean run's folder under the predictions root, beside its `run.json`. Write it there with `--json`:

```bash
coperceive eval contribution report clean clean-without-car-2 clean-without-rsu-1 \
  --root SCENES --predictions PREDICTIONS --json PREDICTIONS/clean/contribution.json
```

Open a scene of the run, choose the clean run as **Run** in the Predictions block, and turn on **Show agent contribution** in the **Agent contribution** block of the left panel. The block asks the server for nothing while it is off. Before anything is shown, the server checks the file with the same checker the report runs before it writes, and it refuses a file that is not a contribution document or that is the document of another clean run; the block then says what is wrong and how to write the file again.

- **The table** gives, per left-out agent and over the ego's result in every scene of the run: the frames it was left out, `N_k` (net detections), `V_k` (the measure, in detections per frame, with its formula above the table), the kept, moved, lost and gained boxes, and the mean AP difference (with every agent minus without) per threshold. These are the numbers of the document, not computed again.
- **This scene.** Choose an agent under **Boxes that change without**. The block lists that agent's numbers for each scored output of the open scene, or says why the agent is not compared in it (it is the ego there, the model does not take its type, or the clean run's fused output there is not the planned ego's, so the scene was not compared).
- **The boxes.** At the sample on screen the block lists the box changes of the ego's result without that agent, and the 3D view marks them. Every change is a double outline (two outlines around the box, one a little larger than the other), which no other mark of the 3D view has: the prediction wires, the ground-truth wires and the agent disagreement marks are single outlines, so a change reads apart from them even when **Show disagreement** is on too. The line pattern then tells the four changes apart, so the colour is only a third cue:

| Change | Mark in the 3D view |
| --- | --- |
| Moved | A solid double outline on both boxes (with every agent, and without the agent), and an arrow from the centre of the box with every agent to the centre of the box without it. |
| Lost | A double outline in long dashes on the box found with every agent. |
| Gained | A double dotted outline on the box found only without the agent. |
| Kept, other status | A double outline in even dashes on both boxes: the same box with another status (`tp` or `fp`). |

- **Go to box** on a row marks that box (the box found without the agent, for a gained box) and, in the Orbit view, centres the view on it at the same distance and angle. **Previous change** and **Next change** go to the nearest sample before or after with a listed change, like a link to a place.
- A change at a sample where the agent was not left out (`changed_without_agent`) is listed and marked too, and its row says that both runs got the same input there.
- **Export CSV** saves the table export of the document: the same columns and values as `--csv`, with the columns below. On macOS and Linux it is byte-identical with the file `--csv` writes; on Windows that file has CRLF line ends, and the app's export has LF.

The marks are drawn from each run's evaluated match table at that sample. If a run was evaluated or written again after the document, so that a listed box is not the box its run now holds, the block refuses the sample and asks for the report to be written again.

### A run on a cluster

**Open predictions** in the desktop app copies `contribution.json` from the clean run's folder on the cluster, with the run's other files. The app puts a run into `<results folder>/runs/<plan>/<plan>`, so `<results folder>/runs/<plan>` is its predictions root (`OUTPUT` below) and `<plan>` its run id (`PLAN`).

1. On the cluster, make and evaluate the leave-one-out runs under the same predictions root, and write the report beside the clean run:

    ```bash
    coperceive eval contribution report PLAN PLAN-without-car-2 PLAN-without-rsu-1 \
      --root SCENES --predictions OUTPUT --json OUTPUT/PLAN/contribution.json
    ```

2. In the app, choose **Open predictions** for the clean run, also when it is open already, and turn on **Show agent contribution** (it is off each time the viewer's page loads). The table, this scene's numbers and **Export CSV** need nothing else.
3. The list of changes and the marks also need the boxes of the runs without an agent. **Open predictions** opens only runs that the app planned and the cells of its sweeps, not a run such as `PLAN-without-car-2`. Until that run is on this computer, a sample with a listed change says that there is no such run under the predictions root. Copy its whole folder from the cluster into the folder that holds the clean run's copy: under the app's [viewing cache](../datasets/cluster-datasets.md#open-predictions-job-watch-run-history) (on macOS `~/Library/Caches/nl.adarsh.coperceive/remote-view/`), the `mirror/<name>/predictions` folder that has a folder `PLAN`. The `<name>` is 16 letters and digits, one per dataset.

Every **Open predictions** replaces the clean run's report on this computer with the cluster's, or removes it when the cluster has none. A report that you wrote only on this computer is then lost: write it on the cluster, or keep it in another folder. The folders of other runs stay. The report counts towards the 512 MiB that one copy may hold; if the app refuses the run as too large only since you wrote the report, move the report out of the run's folder on the cluster and open the run again.

## What the numbers mean

**Left out.** A run leaves the agent out of a frame when the agent has a pose at exactly that time and the run's ego has one too; `model run` applies a fault spec only at the ego's pose times and sends other frames unchanged. The run records these frames in `perturbed/<scene>/frames.json`. In every other frame the two runs got the same input.

**The ego's result.** In each scene: the ego's fused output, or every output of the ego when it has no fused one. The agent's totals and the measure cover the ego's result only. The other scored outputs (every output of the clean run except the left-out agent's own) are in the document and the table too, with `ego_result` false.

**Box by box.** In each scene, scored output, frame and class, the boxes the evaluation counts (true and false positives at its display threshold) are paired between the two runs: nearest world centres first, at most `max(2 m, half the longer box length)` apart.

| Change | Meaning |
| --- | --- |
| kept | paired, centres at most `--moved-m` apart; listed when its status changed |
| moved | paired, centres further apart |
| lost | in the run with every agent, without a partner: found only with the agent |
| gained | in the run without the agent, without a partner: found only without it |

**Metrics.** For each scene and scored output, and for the agent over the ego's result (pooled as the `all` row of `eval report` pools): true positives, false positives and misses at the display threshold, precision, recall and the mean AP per threshold, with every agent (`all`), without the agent (`without`), and `difference = all − without`. The per-output values are those of each run's `metrics.json`.

**The measure: net detections added.** For agent `k`, over the frames `F` (scene, output of the ego's result, frame time) at which its run left `k` out:

`V_k = ((TP_all − TP_without) − (FP_all − FP_without)) / |F|`

where `TP` and `FP` count the predictions with status `tp` and `fp` at the display threshold, in the run with every agent (`all`) and in the run without `k` (`without`). The unit is detections per frame. A positive value means that with `k` the ego's result has more true positives net of false positives; zero means no net change; a negative value means `k` makes it worse. It is null when `k` is never left out.

It is a new measure, defined by Coperceive. It is not Shannon information, not the AP difference, not a Shapley value, and not the value over the ego alone when a scene has two or more other agents (the others stay in both runs). A true positive and a false positive weigh the same. It describes these runs, this checkpoint and these scenes.

**Changes where the agent was not left out.** `changed_without_agent` counts listed changes in frames where the agent was not left out, where both runs got the same input. They come from inference that does not repeat, or from a model that carries state between frames; the report prints a note then.

## The table export

`--csv PATH` writes one row per agent, scene and scored output, then one row per agent with `scene_id` `all` (the agent's totals over the ego's result). Columns, in order:

| Column | Meaning |
| --- | --- |
| `agent_id`, `run` | the left-out agent and the run without it |
| `scene_id`, `output_agent_id`, `source` | the scene and the scored output (`all`, empty, empty on the agent's row) |
| `ego_result` | `true` when the output is part of the ego's result (empty on the agent's row) |
| `frames` | sample times of the output (on the `all` row, summed over the ego's result) |
| `frames_with_agent` | of those, the ones at which the run left the agent out |
| `net_detections`, `measure` | `N_k` and `V_k` of the formula above |
| `kept`, `moved`, `lost`, `gained`, `changed_without_agent` | box counts |
| `tp_all`, `tp_without`, `tp_difference`, then the same for `fp`, `miss`, `precision`, `recall` | metrics |
| `ap_<t>_all`, `ap_<t>_without`, `ap_<t>_difference` | mean AP at each threshold `t` of the evaluation, in order |

An empty cell is a value that is not defined, such as AP without ground truth. Numbers are written in full precision.

## The JSON document

Format `coperceive-contribution`, version 1; schema [contribution.schema.json](../spec/contribution.schema.json). It holds the evaluation (protocol, preset, thresholds), `moved_m`, the measure's name, unit and formula, and per agent: its run, totals, pooled metrics, `scenes_not_run` (scenes of the clean run that have the agent but that its run does not run, each with the reason: `ego`, `agent type` when the model does not take the agent's type, or `model ego` for a scene that is not planned), and per scene the planned ego and per scored output `ego_result`, the metrics, counts and every listed box change with both runs' `boxes.parquet` row, score and status. It holds ids only, no paths and no time stamps of its own (the frame times `time_us` of the listed box changes are scene data), so the same runs always give the same bytes.

## Limits

- The ego the plan keeps is the run's ego for a fault spec: the model's own ego where its manifest states an ego rule, otherwise the first agent the run includes. On a scene whose first agent is a roadside unit an OpenCOOD model's ego is the first vehicle, and the roadside unit is left out in turn. When a scene has no ego under the model's rule (no vehicle, or an `ego_agent` option that names an agent the scene does not have), the plan stops with the same message `model run` gives. A model whose manifest states no ego rule but that picks another ego can still disagree; the plan then leaves that scene out.
- One model run per agent id. Each reads only the scenes of that agent.
- A clean run made with `--agents` is not supported, because the plan would leave out agents the clean run never had. The plan and the report refuse it, and the report refuses a leave-one-out run made with `--agents`. A run whose `run.json` has no `provenance.agents` was made by an earlier version, or holds scenes made with different `--agents` (`--force` on some scenes only, or a forced scene that failed). It is taken as made without the option, and the plan (for the clean run) and the report (for every run) print one note that names it: [check it](../models.md#runs-made-before-the-agents-were-recorded) if its run id was ever used with `--agents`.
- A leave-one-out run made with other `--media-root` or `--raw-root` options than the clean run is not detected either (they are not recorded).
- When a scene was prepared again between the clean run and a leave-one-out run, the report prints a `warning:` line on standard error that names the scenes ([details](../eval.md#comparing-runs-of-a-scene-that-was-prepared-again)). The document itself does not say so.
- The viewer marks the changes of the ego's result only; the changes of the other scored outputs are in the document and the CSV.
