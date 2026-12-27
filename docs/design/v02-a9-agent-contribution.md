# v0.2 A9: agent contribution analysis

Design note for item A9 of v0.2: drop one agent at a time from a run, and show what changes box by box, the metrics with and without that agent, and a measure of what the agent adds to the ego's result. This note covers the analysis and the table export (part a9a) and says what the viewer part (a9b) reads. The user page is [Agent contribution](../guides/agent-contribution.md).

## 1. What exists

- `coperceive eval compare` sets two to four evaluated runs side by side; `eval failures --against` lists frames where one run is worse than another. Neither knows which agent made the difference.
- The cooperative columns of the match table (`recovered`, `lost_by_fusion`) compare an agent's `single` and `fused` outputs of one run. They say what fusion did, not what one cooperating agent did.
- `model run --agents a,b` sends only the listed agents. When this was designed the list was not recorded in `run.json` and not compared by the cache; both have changed since ([the fix](v02-fix-agents-cache.md)). One list must fit every scene of the run, and leaving out the first vehicle changes the default ego.
- Fault spec version 2 (ADR 0026) names agents, is recorded with the run (`run.json` `provenance.perturbation`, `perturbation.json`, `perturbed/<scene>/frames.json` with the ego per scene) and is part of the cache key. Its `agent_dropout` is a probability over all non-ego agents. Its `sensor_dropout` of 1 on every sensor of an agent leaves the agent's data out but still sends its pose, and needs that agent's sensor ids, which differ between scenes.
- The connected-union ground truth of a fused output is built from the scene (agents in range of the ego, their annotations), not from what a run sent. The run with and the run without an agent are therefore scored against the same boxes.

## 2. The contribution run set

A **contribution run set** is:

1. a **clean run**: made by `coperceive model run` without a fault spec, and evaluated;
2. per agent id `k`, at most one **leave-one-out run**: the same plugin, plugin version, manifest, model, checkpoint (same digest) and options (without the model's declared checkpoint option when both runs recorded the digest: `model run --slurm` gives a run the copy staged into its job's scratch and records that path), a fault spec that does nothing but drop `k`, exactly the scenes of the clean run in which the plan leaves `k` out (section 5), and the same evaluation config and preset.

`coperceive eval contribution plan` prints the leave-one-out runs of a clean run; `coperceive eval contribution report` compares them. Neither runs a model. Both read the model's manifest (the installed plugin, or `--manifest`), whose digest must be the one the clean run recorded, to know the agent types the model takes.

## 3. Dropping one agent, deterministically and on record

Decision: one new per-agent field of fault spec version 2, `"drop": true`. The agent is then absent from every frame the spec is applied to (section 5): no pose and no sensor data, the same outcome as when agent dropout removes it. It stands alone in its block.

- Not `--agents`: one list must fit every scene, and leaving out the first vehicle changes the default ego. (At the time it was also unrecorded, so two runs that differed only by it could not be told apart; the list is recorded now, and the plan and the report refuse runs made with it.)
- Not `sensor_dropout` of 1 on every sensor: the pose is still sent, so a model that reads the poses of agents without data would still see the agent; and the spec would need each scene's sensor ids.
- The field is recorded everywhere the spec is (run.json, perturbation.json, frames.json, the cache key, the job script's `--perturb` text). A spec without `drop` has the same object, text and hash as before; version 1 is unchanged. Version 2 has not been released, so the key is added within version 2. A reader that predates it refuses the spec with "unknown fault 'drop'".
- `drop` is decided after the shared random draws of the version 1 steps, so it never shifts another agent's draws.
- The spec is the same for every scene (it names an agent id, not a sensor), so one run per agent id covers every scene in which that id is a cooperating agent.

## 4. The ego never moves

- The planner picks each scene's ego with the one rule `model run` uses for a fault spec (`coperceive.models.faults.fault_ego`), called with the clean run's recorded options: the model's own ego rule when its manifest states one (`inputs.ego`: the agent an option names, else the first agent of a type; the OpenCOOD models use `--option ego_agent`, else the first vehicle), otherwise the first agent the run includes (the model's agent types), in scene order. So on a scene that lists a roadside unit first, an OpenCOOD model's planned ego is the first vehicle, and the roadside unit is left out in turn like any other cooperating agent.
- When that rule finds no ego in a scene (no agent of the named type, or an option that names an agent the scene does not have), the plan is refused with the rule's own message, as `model run` would refuse the faulted runs.
- A scene in which the clean run has `fused` boxes, but none of that ego's, is not planned: the model chose an ego of its own there (a model whose manifest states no ego rule), and leaving an agent out would compare another agent's result. The plan says so per scene.
- The spec never names the ego; `model run` refuses a block that does.
- `report` works the plan out again from the clean run and the manifest, and refuses a run whose recorded ego (`frames.json`) is not the planned one.

## 5. Agents that are absent

An agent is **left out** of a frame when its run recorded it there as not present (`frames.json`): the agent had a pose at exactly that time (the frame rule of `model run`) and the run applied its spec. `model run` applies a spec only at the pose times of the run's ego and sends any other frame unchanged (existing behaviour), so a frame where the ego has no pose, like one where the agent has none, is a frame **without** the agent left out: the two runs got the same input there.

- Metrics are the evaluation's, over every frame of each scene: they are the numbers in each run's `metrics.json`.
- The measure counts only frames where the agent was left out.
- A listed box change (section 6) in any other frame is counted as `changed_without_agent`: it comes from inference that does not repeat, or from a model that carries state between frames (it saw the agent's absence in earlier frames). `report` prints a note when the count is not zero.
- The agent's own outputs are not compared: it can still have boxes in frames that were sent unchanged.
- The plan leaves `k` out in every scene where `k` is an included agent and not the ego, unless the scene is not planned (section 4). A scene of the clean run that has `k` but is not one of these is listed in `scenes_not_run` with the reason (`ego`, `agent type`, `model ego`). A leave-one-out run that lacks a planned scene, or has another one, is refused.

## 6. Box-by-box change

For each scene, scored output, frame time and class, the counted predictions (status `tp` or `fp` at the evaluation's display threshold, from `matches.parquet`, world frame) of the clean run are paired with those of the run without `k`: every pair whose world centres are at most `max(2 m, 0.5 × the longer box length)` apart (the gate of a computed pair in the evaluator's cooperative views) is a candidate; candidates are taken greedily by distance, then clean-run row order, then the other run's row order.

| Change | Definition |
| --- | --- |
| kept | paired, centres at most `moved_m` apart |
| moved | paired, centres more than `moved_m` apart |
| lost | a box of the clean run with no partner: found with `k`, not without |
| gained | a box of the run without `k` with no partner: found only without `k` |

`moved_m` is 0.5 m by default (`--moved-m`). A 4 m × 2 m box shifted 0.5 m keeps a bird's-eye IoU with itself of 7/9 ≈ 0.78 along its length and 0.6 sideways, so a kept box can still change status at an IoU threshold above 0.6, or when the matching changes. The document lists every moved, lost and gained box and every kept box whose status changed, with both runs' row, score and status, and counts all of them.

## 7. Metrics per agent

Per scene and scored output: true positives, false positives and misses at the display threshold, precision, recall, and the mean AP per threshold, each as **all** (clean run), **without** (`k`'s run) and **difference = all − without**: a positive AP difference means the result is better with `k`. They are copied from the two runs' `metrics.json`, never recomputed. A scored output is every output of the clean run in that scene except `k`'s own. The evaluation scores every output of a run in each scene that has its agent, also one without any box there; such an output is compared only when both runs have it.

The **ego's result** in a scene is the ego's `fused` output, or every output of the ego when it has no `fused` one. The agent's totals (counts, metrics pooled as the `all` row of `eval report` pools, and the measure) cover the ego's result only; the other outputs stay in the document with `ego_result` false. Another agent's single-agent output reads only that agent's data, so leaving `k` out changes it only through a model that carries state between frames, and with late fusion its effect on another agent's fused output is not the value over the ego.

## 8. The measure: net detections added

For agent `k`, let `F` be the frames (scene, output of the ego's result, frame time) at which `k`'s run left `k` out (section 5), and count over `F` the predictions with status `tp` and `fp` at the display threshold in the clean run (`TP_all`, `FP_all`) and in the run without `k` (`TP_without`, `FP_without`).

`N_k = (TP_all − TP_without) − (FP_all − FP_without)`, and **`V_k = N_k / |F|`**.

- Unit: detections per frame. A detection is one predicted box the evaluation counts at the display threshold; a frame is one sample time of one output of the ego's result.
- Range: any real number, with `|V_k|` at most the number of counted boxes of both runs in `F` divided by `|F|`. Positive: with `k` the ego's result has more true positives net of false positives; zero: no net change; negative: `k` makes it worse. Null when `|F| = 0`.
- Since every true positive is paired with one ground-truth box, `TP_all − TP_without` is also the number of ground-truth boxes found with `k` minus without it.
- It is **new**: no source in this repository defines it. It is the "information measure" item A9 asks for, in the sense of a measure of what an agent adds; it is not Shannon information and has no unit of bits.
- It is not the AP difference (reported separately), not a Shapley value or any average over orders of adding agents (only one order: every other agent present), not the value over the ego alone when a scene has two or more other agents (they stay in both runs), and not a causal claim beyond these runs, this checkpoint and these scenes. A true positive and a false positive weigh the same, and it is not divided by the number of objects.

## 9. Output

- `--json PATH`: format `coperceive-contribution` version 1, schema `docs/spec/contribution.schema.json`, checked by a hand-written checker before it is written (no new dependency). Run, scene and agent ids only, no paths, no time stamps: the same inputs give the same bytes.
- `--csv PATH`: one row per agent, scene and scored output, then one `all` row per agent (its totals); columns in the user page.

## 10. Refusals

The plan refuses: a clean run with a fault spec or not made by `model run`; a manifest whose digest is not the run's; scoring that no preset, protocol or `--eval-config` makes equal to the clean run's; a scene id with a comma; a clean run with no agent to leave out; a scene that has no ego under the model's ego rule (with that rule's own message, section 4; the report refuses it too); a `--checkpoint` file whose MD5 is not the recorded one, or one for a model that declares no checkpoint option. The report also refuses: a run that is not evaluated; a run whose spec does more than drop one agent; two runs that drop the same agent; a different plugin, plugin version, manifest, model, checkpoint digest, options or plugin interpreter; another config or preset; a run that did not complete, or a completed scene of it that is not evaluated; a scene that is not an evaluated scene of the clean run; a planned scene the run lacks, or a scene the plan does not give its agent; a recorded ego that is not the planned one; different scored outputs. Each message says what to do.

## 11. Parts

| Part | Content |
| --- | --- |
| a9a (this part) | `drop` in fault spec version 2; `eval contribution plan` and `report`; the JSON document, its schema and checker; the CSV export; the user page. |
| a9b | The viewer (section 13): read routes for the contribution document beside the clean run, a contribution panel (per-agent table with the measure's name, unit and formula as written here), an overlay of moved, lost and gained boxes (not by colour alone) that jumps to the box, and the table export from the app. Read-only: it builds no command, so there is no app/CLI parity case. |

## 12. Risks and verification

1. **Ego rule.** The plan and the report use the ego rule of `model run` for a fault spec, read with the clean run's recorded options (section 4), so the planned ego is the model's own wherever its manifest states a rule. A model without a stated rule that picks another ego than the first agent the run includes is detected from its fused boxes, and that scene is not planned.
2. **A checkpoint staged by `--slurm`.** The clean run of a model that declares its checkpoint option records, when it was a Slurm job, the copy in that job's scratch. The plan copies the recorded path only while it is a file with the recorded MD5 (it hashes the file only when its size or time differs from the recorded ones), so it never copies such a scratch path: it prints a note, and `plan --checkpoint PATH` gives the file, whose MD5 must be the recorded one. This does not depend on whether the run recorded a Slurm job id, which a local run inside an allocation records too.
3. **Inputs `run.json` does not record.** `--source`, `--media-root` and `--raw-root` of the clean run are not recorded. The plan adds `--source` when the clean run's outputs show a source other than the default, and prints a note for camera and raw inputs; a run with other inputs than the clean run is not detected.
4. **Cost.** One model run per agent id; a run reads only the scenes of that agent.
5. **Repeatability.** GPU inference that is not repeatable shows up as `changed_without_agent`.
6. **Verification.** Unit level: specs drop exactly one agent and never the ego; a hand-built case whose numbers are computed by hand; the totals cover the ego's result only; every refusal; the cache key; equal bytes twice; schema and checker; CSV equal to JSON. Real: one registered intermediate-fusion checkpoint on one prepared scene with three or more agents including a roadside unit, clean and one run per other agent, on one GPU; checks: each per-output metric equals that run's `metrics.json`, and the measure recomputed by hand from the table. Ran on 2026-12-24 on one V2XSet test scene with four agents (77 frames) and the registered `cobevt-lidar-v2xset`: the clean run and one run per other agent, each on one GPU, then the report and both checks, which held (no mismatch); run again at the PR head, the report was byte-identical. The PR's Real verification and Measured sections give the jobs and the numbers.

## 13. The viewer (part a9b)

**Where the document lives.** One place: `<predictions root>/<clean run>/contribution.json`, beside the clean run's `run.json`, written by `report --json` with that path. Options were a folder per document (a folder in a run directory looks like a scene to the readers that list a run's scenes), a document id in the request (a path a request names is a path to confine and an id to invent), or a fixed name per clean run. The fixed name was chosen: one document per clean run, found from the run the Predictions block already shows, and no new CLI option (the report's `--json` takes the path). A second report of the same clean run with other runs replaces it, which is what the user asked for by writing it there.

**Routes** (`coperceive/contributionview.py`, read-only, no web framework; `coperceive/app/server.py` maps its errors to statuses):

| Route | Body |
| --- | --- |
| `GET /api/scenes/{scene}/contribution?run_id=` | The document's evaluation, `moved_m`, `difference` and `measure`; per agent its totals, the open scene's part (`scene`: the planned ego and every scored output without its change list, or null), `not_run` (the reason the document gives for this scene, or null) and `change_times_us` (sample times of this scene with a listed change of the ego's result). |
| `GET /api/scenes/{scene}/contribution/frame?run_id=&agent_id=&time_us=` | The listed changes of the ego's result at that time, each with `box_all` and `box_without`: the box of that row in that run's frame rows (centre, size, pose, the 24-vertex wire), null on the side without a box. |
| `GET /api/runs/{run}/contribution.csv` | `csv_text` of the document as `text/csv`: the columns and values `--csv` writes, with LF line ends. Byte-identical with the CLI's file on macOS and Linux; on Windows the CLI's file has CRLF line ends, because it is written in text mode. |

- **Checked before it is served.** Every read runs `check_document` (the checker `report` runs before it writes) and refuses a document whose `clean_run` is not the run asked for: 409, with what is wrong and the command that writes it again. No document: 404 with that command. The parsed document is kept per run while the file's time and size stay the same (at most four runs), so playback does not parse it at every sample.
- **A listed box must still be its run's box.** The frame route takes each box from the run's match table by its row and refuses (409) when the score or the status there is not the one the document lists: the run was evaluated or written again after the document.
- **Only the ego's result is drawn.** The measure covers it; another output changes only through a model that carries state, and drawing two outputs' boxes at one place would mix them. Their numbers stay in the per-scene list and the CSV.
- **Not by colour alone.** The block's marks share the 3D view with the prediction and ground-truth wires and, when **Show disagreement** is on too, with the disagreement marks, so they must differ from those by shape as well as from each other. Every change is a double outline: the box wire grown about its centre twice, by its scale and by its scale plus 0.14; every other mark of the view is a single outline. Within that: moved has solid outlines on both boxes and a solid arrow from the centre with every agent to the centre without (the disagreement's pose-or-size link is a bare line); lost has long dashes (0.9 m, 0.3 m gap) on the clean run's box; gained has dots (0.08 m, 0.24 m) on the other run's box; kept with another status has even dashes (0.3 m) on both. No dash of a change is a dash of a disagreement mark or a prediction wire. The colours are a third cue, each with a contrast of at least 3 to the 3D view's ground in every viewer style. Making the two blocks exclusive was the other option; it was not taken because comparing where agents disagree with what an agent adds is a reason to have both on.
- **Jump to the box.** A row's **Go to box** marks the box with the selection outline and, in Orbit, moves the orbit centre to it, keeping the camera's offset. Selecting another box ends the mark; so does a time change.
- **Table export.** The app saves the CSV route's bytes, so its columns and values are the CLI's by construction (line ends as in the table above).

Risks: a document written for runs that were evaluated again is refused per sample (the frame route), not up front, because the scene route reads no match table. The CLI is unchanged, so `--json` with another path leaves the viewer without the document; the guide and the 404 message give the path.
