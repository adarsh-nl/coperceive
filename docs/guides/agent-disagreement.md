# Agent disagreement

In a cooperative dataset every agent carries its own list of boxes. `coperceive disagreement` compares those lists and reports where they disagree: an object one agent has and another does not, the same object with a different pose, size or class, and label times that do not line up.

It reads prepared scenes only (the tables, never the point data), compares boxes in the scene world frame, and changes nothing. It says nothing about which agent is right.

## Steps

1. Run it on a scene folder, or on a folder of scene folders:

    ```bash
    coperceive disagreement /data/scenes
    ```

    It prints one line per scene and the highest-scoring samples.

2. Write the full report when you want the records:

    ```bash
    coperceive disagreement /data/scenes --json disagreement.json
    ```

    `--json` without a path prints the report instead of the summary. The file follows [`disagreement.schema.json`](../spec/disagreement.schema.json).

3. Change a threshold when the default does not suit your data, for example `--center-m 0.5 --timing-ms 20`. The report states the thresholds it used.

A root that is not a folder, cannot be listed or holds no scene exits 2 with a message. A scene that cannot be read is listed under `unreadable` and the others are still compared. The report names a scene by its folder name. The path of the root is not written, and it is taken out of the error text of an unreadable scene.

## What is compared

An agent takes part when it has at least one box in the scene. Each pair of such agents is compared at every time both of them label. Boxes are placed in the world frame as the evaluator places them: a box stored in the world frame as it is, a box stored in an agent's body frame through that agent's pose at exactly the box's time. Nothing is interpolated.

Two boxes are taken as the same object by one of three rules, and the record says which (`match`). The gate below is `max(2 m, 0.5 × the longer box length)` between the two centres, the gate the evaluator already uses for boxes without a shared id.

| `match` | Rule | How strong |
| --- | --- | --- |
| `shared_track` | The same track id, and the scene lists that id as a shared object (two or more agents use it under one class). No distance condition. | The dataset's own statement. |
| `same_id` | The same track id, which the scene does not list as a shared object because its class differs somewhere in the scene, and the centres are inside the gate. | The weakest match: the scene itself does not treat the id as shared. Outside the gate the two boxes are two objects. |
| `computed` | No common id: left-over boxes inside the gate, closest first. | A position match, not ground truth. |

Two left-over boxes with different track ids are not paired by position when both agents use one of the two ids somewhere in the scene. The dataset then shares ids between these agents and calls the two boxes different objects, so each gives a `presence` record, however close they are. When the agents' ids never coincide, or a box has no id, position decides.

## The four kinds of record

| Kind | When it is written | Unit |
| --- | --- | --- |
| `presence` | A box of agent A has no partner in agent B's list at that time. | one box |
| `geometry` | A pair's centre distance, yaw difference, or length, width or height difference is above its threshold. `exceeded` names which. | metres; degrees in [0, 180] |
| `class` | A pair's classes differ. | two class names |
| `timing` | One agent labels a time the other does not, and the other's nearest label time is further away than the threshold. | milliseconds |

Details that matter when you read the numbers:

- A value **equal** to its threshold is not reported.
- The centre distance is in 3D. The yaw difference is the smaller angle between the two headings: 179° against −179° is 2°. A box turned by half a turn counts as 180°, as in the evaluator.
- Boxes of different times are never compared with each other. If agent B labels 10 ms after agent A, you get a `timing` record of 10 ms (or none, with `--timing-ms 10`), and no geometry for that time.
- The scene format has no row for "this agent labelled nothing at this time". Such a time looks like a missing label time and gives a `timing` record. `agent_b_has_pose` true tells you the agent was recorded at that instant, so its list may simply be empty; these records are counted as `timing_with_pose` and do not add to the score. The other agent's boxes at that time are not compared, so they give no `presence` records.
- When a label time of one agent and a label time of the other are each other's nearest, the two give one `timing` record, at the earlier time. Its `agent_b_has_pose`, and so whether it adds to the score, describes that earlier time only. `samples_offset_with_pose` in the pair summary counts both times.

### What the other agent's list holds

The scene format has no field for whether an agent could have seen an object it does not list, so a `presence` record does not say. It states what agent B's own list holds at B's label time just before and just after (`adjacent_time_us`; null where B has none). This is derived from the other agent's neighbouring label times, and from nothing else: no distance, occlusion or line-of-sight test is made.

| `listed_adjacent` | B's list holds the same track id | Typical reading |
| --- | --- | --- |
| `both` | at the label time before and at the one after | a one-sample gap in B's list |
| `before` | before only | the object leaves B's list |
| `after` | after only | the object enters B's list |
| `neither` | at none of B's neighbouring label times | B does not list the object around this time |
| `unknown` | not looked up | the dataset does not record observers, the box has no track id, or B labels no other time |

At B's first and last label time there is only one neighbour, so the value is `before`, `after` or `neither` there, never `both`. The neighbouring label time can be any distance away; `adjacent_time_us` shows it.

The lookup is made only where each list is known to be that agent's own observations:

| Dataset | Who observed an object | Per-box visibility |
| --- | --- | --- |
| OPV2V | recorded: each list is that agent's own lidar hits | not recorded |
| Griffin | recorded | on 12-field label lines only |
| V2XSet | not recorded: a list is not limited to that agent's own hits | not recorded |
| V2V4Real | not recorded: ids are each file's own | not recorded |
| DAIR-V2X-C | not recorded: one shared list | not recorded |
| Your own data, the demo | not recorded | not recorded |
| Any other adapter (for example V2X-Real) | not recorded; the dataset is reported as `unknown` | not recorded |

So on V2XSet, V2V4Real, DAIR-V2X-C and your own data every `presence` record is `unknown`. On OPV2V an agent's own vehicle is in the other agents' lists and never in its own (see the [OpenCOOD dataset page](../datasets/opencood.md)), so expect a `presence` record for it at each time both agents label and the other agent lists it, with `neither` (or `unknown` in a scene with a single label time). On two real Griffin scenes, where the observer is recorded, all four known kinds occurred and `neither` was by far the most frequent.

On V2V4Real the track id is each file's own key. Equal keys in the two vehicles' files are paired as `shared_track` with no distance condition, as everywhere else in Coperceive. A run on one real V2V4Real scene showed that equal keys there do name different objects: every equal-key pair was further apart than the centre threshold. So on V2V4Real read a `geometry` record whose `match` is `shared_track` as two objects that share a key, not as one object labelled twice, and use the `computed` records, which are paired by position. Runs on real Griffin and V2XSet scenes, whose ids are scene-wide, gave no such pairs.

In the viewer, such a pair is flagged: when the two boxes of a `shared_track` record are further apart than the pairing gate, the record's row says that they may be two objects, and the legend counts these records in the scene, one per pair and sample (see below). The records themselves stay as the command reports them.

## In the viewer

The viewer's **Agent disagreement** block (left panel, off until you turn on **Show disagreement**) runs the same analysis on the open scene with the default thresholds and shows the records of the sample on screen:

1. Open a scene and turn on **Show disagreement**.
2. Read the list: one row per record of this sample. The boxes in the 3D view are marked by kind, each kind with its own line style: a solid outline and a joining line for a pose or size difference, long dashes for a class difference, a dotted outline and a dotted ring where the other agent has no box. Label-time records are listed only.
3. Use **Next scored sample** and **Previous scored sample**, or the notches on the timeline, to find the samples whose score is above 0. A row's **Go to** button opens the other agent's neighbouring label time.

[The viewer page](../viewer.md#agent-disagreement) describes every mark and rule. The server route behind it, `GET /api/scenes/{scene_id}/disagreement?time_us=`, takes the six thresholds below as query parameters with the same names (`center_m`, `yaw_deg`, `size_m`, `timing_ms`, `match_center_m`, `match_size_fraction`) and defaults, refuses the same values with the same message (as a 400), refuses a parameter it does not know (as a 422), and lists at most 1000 records of one sample, scored ones first.

## Thresholds

| Option | Default | Meaning |
| --- | --- | --- |
| `--center-m` | 1 | centre distance, metres |
| `--yaw-deg` | 15 | yaw difference, degrees (0 to 180) |
| `--size-m` | 0.5 | length, width or height difference, metres |
| `--timing-ms` | 0 | gap to the other agent's nearest label time, milliseconds |
| `--match-center-m` | 2 | lower bound of the pairing gate, metres |
| `--match-size-fraction` | 0.5 | the gate is at least this fraction of the longer box |

The centre and yaw defaults are the limits `coperceive eval failures` uses for a localisation error; there a value equal to the limit counts, here it does not. The timing default is the cross-agent tolerance of `coperceive validate`. The pairing gate is the evaluator's. The size default is our own choice; no published value stands behind it.

## Score

The score counts records. A sample's score is the number of its `geometry` and `class` records, plus its `timing` records where the other agent has no pose at that time (`agent_b_has_pose` false), plus its `presence` records with `listed_adjacent` `both`. A scene's score is the sum over its samples.

Every other record adds nothing, because a correct dataset produces it too: an object entering or leaving a list, an object only one agent lists, a list that may be empty, and everything `unknown`. These are counted beside the score (`presence_before`, `presence_after`, `presence_neither`, `presence_unknown`, `timing_with_pose`). The report states the formula and the weights it used.

## A worked example

Two vehicles, `a` and `b`, label at 0, 100 and 200 ms in an OPV2V-style scene.

- Both list car `9` at all three times, in the same place: no record.
- Both list car `7` at 0 and 200 ms; at 100 ms only `a` does. That is one `presence` record at 100 ms with `listed_adjacent` `both`: `b` has the car in its own list 100 ms before and after.
- Only `a` lists car `8`, at all three times: three `presence` records with `listed_adjacent` `neither`.
- At 200 ms `a` places car `7` 1.4 m from where `b` places it, heading 3° apart, same size: one `geometry` record with `exceeded` `["center"]`.

Sample scores are 0, 1 and 1, and the scene's score is 2. The summary line reads (the columns are separated by tabs):

```text
scene    score  geometry  class  timing  timing with pose  presence both/before/after/neither/unknown  pairs  samples  observer
example  2      1         0      0       0                 1/0/0/3/0                                   1      3        recorded
```

## More detail

- The report lists at most 1000 records per scene, scored ones first; `--max-records 0` lists all. Counts and scores always cover every record.
- [Cross-agent boxes in the scene format](../spec/format.md#cross-agent-boxes)
- [Validate](../validate.md) reports the distributions of the same differences per scene.
- [JSON schemas](../reference/schemas.md)
