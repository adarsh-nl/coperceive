# Compare datasets

`coperceive dataset stats` writes the statistics of a folder of prepared scenes as one JSON document: how many scenes, samples, agents and boxes, which classes, how big the boxes are, how far away the objects are, how regular the timing is and how well the agents agree. `coperceive dataset diff` sets two or more of those documents side by side, as JSON and as one HTML report.

Both describe **the scenes they were given**. If you prepared 2 scenes of a dataset that has 50, the statistics describe those 2 scenes and the report compares those 2 scenes. The statistics say so in their `note` and list every scene that was read; the report says so at the top, with the number of scenes per dataset.

## Steps

1. Write the statistics of each folder of scenes. The folder is the one you open in the viewer: it holds one folder per scene.

    ```bash
    coperceive dataset stats /data/demo/scenes --label demo
    coperceive dataset stats /data/other/scenes --label other
    ```

    Each command writes `.coperceive-index/dataset-stats.json` inside the folder you named, and prints where it wrote, the totals and how long it took. The scene lists of the app and of `coperceive validate` skip a folder whose name starts with a dot. `--out FILE` writes somewhere else. You need it when the folder is read-only, or when you pass one scene folder: nothing is written inside a scene folder. `--label` is the name of these scenes in the document and in reports. Without it the label is the adapter name the scenes record.

2. Compare. Pass the folders, or the files you wrote with `--out`. The first one is the reference.

    ```bash
    coperceive dataset diff /data/demo/scenes /data/other/scenes \
      --html report.html --json diff.json
    ```

    Pass `--html`, `--json` or both. With neither there is nothing to write and the command says so. An output may not be one of the statistics files you compare (a hard link to one counts as that file), and `--html` and `--json` must name two different files.

3. Open `report.html` in a browser. It is one file with no script and nothing loaded from elsewhere, so you can mail it or keep it with your notes. It follows your system's light or dark setting.

A scene folder that cannot be read does not stop `dataset stats`. The command names it, says what to do, and leaves it out of every number; the document lists it under `unreadable`.

Cost: `dataset stats` reads each scene's tables and never the point data. Its time has three parts:

- one pass over the poses and boxes of each scene;
- for the cross-agent time difference, in each scene, the square of the poses per agent times the square of the number of agents. This is the part that grows fastest on long scenes with many agents;
- for the agreement on shared tracks, only the boxes whose track id two agents share: at each time and for each pair of agents, the number of such boxes of one agent times the number of the other. Boxes without a shared track id are never paired.

Memory grows with the number of boxes and poses, because every measured value is kept until the end. `dataset diff` reads only the documents.

Neither document holds a path, a user name or a host name, and neither does the report. They do hold scene ids, class names and the folder names of scenes that could not be read. Check the dataset's licence before you publish a document or a report made from it.

## In the app

The Library has a **Compare datasets** section under the list of scenes. It reads the statistics that `coperceive dataset stats` wrote; it does not compute them. So run step 1 first, on each dataset folder in your library folder (the Library keeps one folder per dataset), or on the library folder itself.

1. Choose **Show** next to Compare datasets. The section lists every statistics document it finds: the one in the library folder itself, and the one in each folder directly in it, at `.coperceive-index/dataset-stats.json`. Each row names its folder, its label and what it counts. A document that cannot be used, for example one from an older version of coperceive, is listed with what is wrong and cannot be ticked.
2. Tick two or more. The first one you tick is the reference: its row says **Reference**, and the others say where they come in the comparison. To choose another reference, untick it and tick it again later.
3. Choose **Show report**. The report is the page that `coperceive dataset diff --html` writes for the same documents in the same order, shown inside the app. It sits in a frame that may not run anything, send a form or open a link in the app, and the app cannot reach into it; the page itself has no script and loads nothing. A link under "Where they differ most" scrolls the frame to its section. If the documents cannot be compared, for example because they were computed with other timing limits, the section says why instead.
4. Choose **Export report…** to save that page as an HTML file. The desktop app asks where; a browser saves it as `dataset-comparison.html`. The file is the same, byte for byte, as the one `dataset diff --html` writes.

Changing what is ticked takes the report away, so what is shown always matches the ticks. **Look again** reads the list again after you have written new statistics. The exported file follows your system's light or dark setting. Inside the app, the report may follow the app's theme or your system's setting, depending on the platform.

The desktop app runs `coperceive dataset app` on the library folder to answer the section; a page served by `coperceive serve` asks that server instead (`GET /api/dataset-stats` and `POST /api/dataset-stats/report`). Both give the same answer. Neither reads a scene or writes anything. A cluster dataset viewed over SSH, or an opened result bundle, has no statistics here: run `dataset stats` where the scenes are.

## What is counted

A **sample** is one distinct pose time of a scene. **Agents** are counted once per scene. **Boxes** are counted per agent, so an object that two agents have a box for counts twice. The document says this itself, under `definitions`, so a person you send it to does not need this page.

- `totals`: scenes, samples, agents and boxes. They are what `scenes` (one row per scene) adds up to.
- `adapters`: scenes per adapter name, or `unknown` when a scene folder does not record one.
- `agent_types`: agents per type.
- `classes`: boxes per class. The built-in OPV2V, V2XSet and V2V4Real adapters write one class, `vehicle`, so for those datasets this table has a single row and each box size a single entry. The report says so where a dataset has a single class.
- `unreadable`: scene folders that could not be read, by folder name and kind of error. No number includes them.
- `coverage`: the share of boxes that have a visibility value, and the share that have a track id.
- `timing`: gaps and missing frames, summed over agents, and how often another agent has no pose at the reference agent's time. The rule for a gap is the one `coperceive validate` uses. The block also holds the three limits the numbers were computed with: `gap_factor` (1.5), `sync_tolerance_us` (0: the other agent must have a pose at exactly that time) and `nearest_tolerance_us` (1,000,000: a nearest pose more than 1 s away does not count). `dataset diff` refuses documents whose limits differ.

## Distributions and their bins

Every distribution has a summary (count, minimum, 5 %, median, 95 %, maximum) and a histogram. The bin edges are fixed for this version of the format, so two documents always compare bin by bin. A bin holds `edge <= value < next edge`, so a value on an edge is in the bin that starts there. `below` counts the values under the first edge and `above` the values at or over the last edge.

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

`dataset diff` checks every document before it uses it: the format version, the schema, the bin edges, that the bins and the totals add up, and that there is exactly one entry for every distribution (the three box sizes once per class). A file that fails, or has another format version, is refused with the place that is wrong: make that document again with `coperceive dataset stats`. A document whose `timing` limits are not those of the first document is refused too; the message names each limit with both values. Then run `dataset stats` again on both folders with the same version of coperceive and compare the new files.

## Reading the comparison

For every count table and every distribution the comparison gives each dataset's count and share per bin, the share minus the first dataset's share, and one **distance**: half the sum of the absolute share differences. 0 means the same shape, 1 means no bin in common. `differing` in the JSON names every part that is not the same in all datasets: `totals`, `timing`, a count table, a coverage block or a distribution. A distribution counts as different when its counts, its summary, its status, its reason or the number of values left out differ. The last line the command prints is their number.

"Where they differ most" in the report lists the count tables and distributions in three groups: first by distance, largest first; then the ones marked "no values in one dataset", where one of the two has something to measure and the other has not; then the ones whose shares do not differ (distance 0, or no values in either). The adapters table is not ranked, because two datasets differ there by what they are.

In the report a bin written `10–20` holds the values from 10 up to, but not including, 20. Every dataset has its own labelled row of bars, and every number is also in a table, so nothing depends on colour. Each column of numbers is headed with the label of the dataset it belongs to, and each value of a distribution with its unit. A share is that dataset's count in the bin as a percentage of its count in the whole table or distribution; a share minus the first is in percentage points.

The report escapes every name that comes from the data; that is what keeps a name from becoming markup. Behind it, the page carries a content security policy that allows its own style and nothing else, so a browser that applies the policy loads and runs nothing from the page.

## The comparison document

`--json` writes the comparison as JSON with `format` `coperceive-dataset-diff` and `format_version` 1. It has no schema file; this section describes it. Every list named `datasets` holds one entry per statistics document, in the order the documents were given. The keys:

- `note`: the sentence that this compares the scenes each document was computed from.
- `datasets`: per document its `label`, and its `totals`, `scenes` and `unreadable` unchanged. A label that an earlier document already has is followed by ` (2)`, ` (3)` and so on.
- `differing`: the names of the parts that differ, in this order: `totals`, the count tables, the coverage blocks (`coverage.visibility`), `timing`, the distributions; a distribution of one class is named like `box_height_m[car]`.
- `definitions`: what the totals, the count tables and `unreadable` mean, as in a statistics document.
- `tables`: `adapters`, `agent_types` and `classes`, each with `name`, `bins` (every key any document has, sorted), `identical` and `datasets`.
- `coverage`: `visibility` and `track_id`, each with `name`, `definition` (from the first document), `identical` and `datasets`, whose entries are the documents' blocks without their definition.
- `timing`: `definition` (from the first document) and `datasets`, the documents' `timing` blocks without their definition.
- `measures`: one entry per distribution, the three box sizes once per class that any document has, with `name`, `title` (the heading in the report), `class` (`null` when not per class), `unit`, `whole`, `definition`, `edges`, `bins`, `identical` and `datasets`.

An entry of `datasets` in `tables` or `measures` has:

- `counts`: the counts per bin. In `measures` they are in the order below the first edge, each bin, at or over the last edge, so there is one count more than there are edges. In `tables` a key the document lacks counts 0.
- `shares`: each count divided by the sum of the counts.
- `share_differences`: each share minus the first dataset's share. For the first dataset, when it has values, they are all 0 and its `distance` is 0.
- `distance`: half the sum of the absolute share differences.
- in `measures` also `status`, `reason`, `left_out` and `summary` from the document. A class that a document has no box of is `not_recorded` with the reason "These scenes have no box of this class.", `left_out` 0 and `summary` `null`.

`bins` beside `datasets` labels the counts in the same order: `< 0`, `0–10`, …, `≥ 200` for a distribution. A dataset without values has `counts` `null` (in `measures`) or only zeros (in `tables`); its `shares`, `share_differences` and `distance` are then `null`. When the first dataset has no values, `share_differences` and `distance` are `null` for every dataset, since there is nothing to subtract from.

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
- `coperceive dataset stats --help` and `coperceive dataset diff --help`, also in the [CLI reference](../reference/cli.md)
