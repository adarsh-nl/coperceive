# Dataset statistics

`coperceive dataset stats` writes the statistics of a folder of prepared scenes as one JSON document: how many scenes, samples, agents and boxes, which classes, how big the boxes are, how far away the objects are, how regular the timing is and how well the agents agree.

The document describes **the scenes it was given**. If you prepared 2 scenes of a dataset that has 50, it describes those 2 scenes. It says so in its `note`, and `scenes` lists every scene that was read.

## Steps

1. Write the statistics of a folder of scenes. The folder is the one you open in the viewer: it holds one folder per scene.

    ```bash
    coperceive dataset stats /data/demo/scenes --label demo
    ```

    The command writes `.coperceive-index/dataset-stats.json` inside the folder you named, and prints where it wrote, the totals and how long it took. The scene lists of the app and of `coperceive validate` skip a folder whose name starts with a dot. `--out FILE` writes somewhere else. You need it when the folder is read-only, or when you pass one scene folder: nothing is written inside a scene folder. `--label` is the name of these scenes in the document. Without it the label is the adapter name the scenes record.

2. Open the file in any JSON viewer, or read it from a script. The sections below say what each part holds.

A scene folder that cannot be read does not stop the run. The command names it, says what to do, and leaves it out of every number; the document lists it under `unreadable`.

Cost: `dataset stats` reads each scene's tables and never the point data. Its time has three parts:

- one pass over the poses and boxes of each scene;
- for the cross-agent time difference, in each scene, the square of the poses per agent times the square of the number of agents. This is the part that grows fastest on long scenes with many agents;
- for the agreement on shared tracks, only the boxes whose track id two agents share: at each time and for each pair of agents, the number of such boxes of one agent times the number of the other. Boxes without a shared track id are never paired.

Memory grows with the number of boxes and poses, because every measured value is kept until the end.

The document holds no path, user name or host name. It does hold scene ids, class names and the folder names of scenes that could not be read. Check the dataset's licence before you publish a document made from it.

## What is counted

A **sample** is one distinct pose time of a scene. **Agents** are counted once per scene. **Boxes** are counted per agent, so an object that two agents have a box for counts twice. The document says this itself, under `definitions`, so a person you send it to does not need this page.

- `totals`: scenes, samples, agents and boxes. They are what `scenes` (one row per scene) adds up to.
- `adapters`: scenes per adapter name, or `unknown` when a scene folder does not record one.
- `agent_types`: agents per type.
- `classes`: boxes per class. The built-in OPV2V, V2XSet and V2V4Real adapters write one class, `vehicle`, so for those datasets this table has a single row and each box size a single entry.
- `unreadable`: scene folders that could not be read, by folder name and kind of error. No number includes them.
- `coverage`: the share of boxes that have a visibility value, and the share that have a track id.
- `timing`: gaps and missing frames, summed over agents, and how often another agent has no pose at the reference agent's time. The rule for a gap is the one `coperceive validate` uses. The block also holds the three limits the numbers were computed with: `gap_factor` (1.5), `sync_tolerance_us` (0: the other agent must have a pose at exactly that time) and `nearest_tolerance_us` (1,000,000: a nearest pose more than 1 s away does not count).

## Distributions and their bins

Every distribution has a summary (count, minimum, 5 %, median, 95 %, maximum) and a histogram. The bin edges are fixed for this version of the format, so two documents always have the same bins. A bin holds `edge <= value < next edge`, so a value on an edge is in the bin that starts there. `below` counts the values under the first edge and `above` the values at or over the last edge.

| Name | Unit | Bin edges |
| --- | --- | --- |
| `agents_per_scene` | agents | 1, 2, 3, 4, 5, 6, 7, 8 |
| `agents_per_sample` | agents | 1, 2, 3, 4, 5, 6, 7, 8 |
| `boxes_per_agent_sample` | boxes | 0, 1, 2, 5, 10, 20, 50, 100, 200 |
| `object_range_m` | m | 0, 10, 20, 30, 40, 50, 60, 70, 80, 100, 120, 150, 200 |
| `box_length_m` | m | 0, 0.5, 1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20 |
| `box_width_m` | m | 0, 0.25, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 4 |
| `box_height_m` | m | 0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 5 |
| `pose_interval_ms` | ms | 0, 20, 40, 60, 80, 100, 120, 150, 200, 300, 500, 1000 |
| `nominal_rate_hz` | Hz | 0, 1, 2, 5, 8, 12, 16, 25, 35, 50, 100 |
| `cross_agent_time_difference_ms` | ms | 0, 1, 5, 10, 20, 50, 100, 200, 500, 1000 |
| `pose_step_speed_m_s` | m/s | 0, 0.5, 1, 2, 5, 10, 15, 20, 30, 40, 60 |
| `shared_track_centre_error_m` | m | 0, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5 |
| `shared_track_yaw_error_deg` | deg | 0, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 45, 90, 180 |
| `shared_track_size_error_m` | m | 0, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5 |

Each entry in the document carries its own definition. The ones that need care:

- `object_range_m` is the distance in the world x-y plane from the agent that has the box to the box centre. A box whose agent has no pose at exactly the time of the box is left out and counted in `left_out`.
- `boxes_per_agent_sample` has one value per agent and time, including 0 for a pose time without boxes. Two agents that both have a box for the same object count it once each.
- The three box sizes are per class: one entry for each class in the scenes.
- `nominal_rate_hz`, `pose_interval_ms`, `cross_agent_time_difference_ms` and `pose_step_speed_m_s` come from the same code as [`coperceive validate`](../validate.md). The reference agent of a scene is its first vehicle with poses, or else its first agent with poses.
- The three `shared_track_` entries say how well two agents agree on the same object: a track id that at least two agents use with one class. **This is not pose noise or sensor noise.** The scenes do not record either. A dataset simulated with perfect poses shows errors near zero here; a real one shows what its labels and poses add up to. If the agents of a dataset number their tracks independently, one id can name different objects for two agents; the errors are then large and describe that, not a disagreement about one object.

## When there is nothing to measure

An entry without values has no histogram and no zeros. Its `status` says why:

- `not_recorded`: the scenes do not hold it. A dataset without visibility values has `coverage.visibility.status` `not_recorded` and `share` `null`.
- `not_applicable`: these scenes cannot have it. One-agent scenes have no cross-agent time difference.

`reason` is one sentence chosen from what was counted. For the object range it tells "These scenes have no boxes." apart from "No box has a pose of its agent at exactly its time." (then `left_out` is the number of boxes). For the shared tracks it tells "No scene has two agents." apart from "No track id is shared by two agents in these scenes." and from shared ids whose boxes never fall at one time.

## A worked example

Take one scene with two agents. A car has poses at 0 s, 0.1 s and 0.2 s. A roadside unit stands still and has poses at 0 s and 0.1 s. The car has three boxes whose centres are 5 m, 10 m and 25 m away from it. The roadside unit has one box 250 m away, and one more at 0.3 s, when it has no pose. `dataset stats` writes this for the object range:

```json
{
  "name": "object_range_m",
  "class": null,
  "unit": "m",
  "whole": false,
  "definition": "Distance in the world x-y plane from the annotating agent to the centre of one of its boxes, at the time of the box. One value per box. A box whose agent has no pose at exactly that time is left out.",
  "status": "measured",
  "reason": null,
  "left_out": 1,
  "summary": {"count": 4, "min": 5.0, "p05": 5.0, "median": 25.0, "p95": 250.0, "max": 250.0},
  "histogram": {
    "edges": [0, 10, 20, 30, 40, 50, 60, 70, 80, 100, 120, 150, 200],
    "counts": [1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    "below": 0,
    "above": 1
  }
}
```

The box at exactly 10 m is in the second bin, because a bin starts at its lower edge. The box at 250 m is in `above`. The box without a pose is in `left_out`. With four values the median is the third one in order: the summary uses the rule of `coperceive validate`, the value at position `round((count - 1) * fraction)` of the sorted values, counted from 0, where a half rounds to the even number.

## More detail

- [Statistics schema](../spec/dataset-stats.schema.json)
- [Validate](../validate.md)
- `coperceive dataset stats --help`, also in the [CLI reference](../reference/cli.md)
