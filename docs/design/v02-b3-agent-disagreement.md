# v0.2 B3: agent-disagreement view

Status: design for item B3 of v0.2. Part 1 (this document, the library, the report format and the command) and part 2 (a scene route and the viewer overlay, described under "Part 2: route and overlay") are built.

B3 shows where the agents' ground truth disagrees: objects one agent has and another does not, the same object with a pose, size or class difference beyond a threshold, and label times that do not line up. The user page is [Agent disagreement](../guides/agent-disagreement.md).

## What exists

- `coperceive/assoc.py` pairs two agents' boxes at one timestamp (`associate`: scene-object ids first, then nearest world centres inside a gate) and lists ids only one agent uses (`exclusive_annotations`, `co_annotations`). [format.md](../spec/format.md), "Cross-agent boxes", documents them. Nothing surfaces them in the CLI or the viewer, and none applies a threshold.
- `coperceive/validate.py` reports per-scene **distributions** of centre, yaw and size differences for those pairs, and pose timing per agent. It has no per-object record and its thresholds cannot be set from the command line.
- `coperceive/evaluation/evaluate.py` `world_box` places a box in the world frame; `coperceive/evaluation/geometry.py` `yaw_error_deg` wraps a yaw difference into `[0, 180]`; `coperceive/evaluation/union.py` holds the computed-pair gate (`PAIR_MIN_GATE_M`, `PAIR_SIZE_FRACTION`), specified in [eval-spec.md](../eval-spec.md) A.9.
- `coperceive/seen_by.py` says, per dataset, whether a scene records which agent observed each object. The viewer's "Seen by" colour mode uses it.

## What part 1 builds

`coperceive/disagreement.py`: `scene_disagreement(scene, thresholds=, adapter=)` for one loaded scene, `disagreement_report(root, thresholds, max_records=)` for a folder of prepared scenes, `check_report`, `report_text` and `write_report` for the file, `render_summary` for the text, and the command `coperceive disagreement ROOT`. The report format is `coperceive-disagreement` version 1, with the schema [disagreement.schema.json](../spec/disagreement.schema.json).

It reads `manifest.json` and the pose, annotation, object and image tables of each scene. It does not read point data, and it changes nothing in the scene folder.

## Definitions

**Frame.** Every box is compared in the scene world frame, placed exactly as the evaluator places ground truth: a `world` box as stored; a `body` box through the annotating agent's pose sample at exactly the box's time (`world_box`, which looks the pose up with `max_gap_us = 0`). The centre is `R p + t` and the rotation is `R_pose · R_box`. Nothing is interpolated and no box is moved in time. A `body` box whose time is not a pose sample of its agent cannot be placed; it is counted in `boxes_unplaced`, and the pair is not compared at that time (`samples_skipped`). Which frame an adapter stores is the adapter's business ([ADR 0012](../adr/0012-left-handed-sources.md) stores the OpenCOOD lists in `world` under each agent; the reflection of a left-handed source has already been applied at ingest). Yaw is the yaw of `Rz(yaw) · Ry(pitch) · Rx(roll)` of the world rotation, in degrees (`coperceive.validate.yaw_deg`).

**Labelling agents, pairs, samples.** A labelling agent has at least one annotation in the scene. Agents without annotations are listed as `unlabelled_agents` and take no part: a roadside unit that carries no boxes is not "missing" every object. Pairs are the unordered pairs of labelling agents, in scene order. A sample is one distinct annotation time of a labelling agent. A pair is compared at the times both agents label.

**Same object.** At one sample, for the pair (A, B), with the gate of two boxes `max(match_center_m, match_size_fraction × the longer box length)` on the 3D distance of their world centres:

1. Same track id, a row of the scene's object table (two or more agents use it under one category): for each box of A in row order, the first box of B in row order, not already used, with that id. The match is `shared_track`. There is no distance condition: the scene itself calls the two boxes one object.
2. Same track id that is not a row of the object table (its category differs somewhere in the scene): the same search, but only a box of B inside the gate is taken. The match is `same_id`. Outside the gate the two boxes are not paired by their id: `coperceive/assoc.py` and [format.md](../spec/format.md) say that an id the scene did not promote is not evidence of the same object.
3. Computed: among the rest, every pair inside the gate, taken greedily by distance, then A's row order, then B's. The match is `computed`. Categories are not compared. One kind of pair is left out: two boxes with **different** track ids when both agents use at least one of the two ids somewhere in the scene. There the dataset shares ids between these two agents and gives the two boxes different ones, so they are two objects, however close. Agents whose ids never coincide (each file's own numbering) and boxes without an id are paired by position as before.

Step 1 is the first step of eval-spec A.9 and of `associate`, and step 3 uses their gate and order. Steps 2 and the exception in step 3 are new: `associate` pairs every left-over box by distance alone, which is harmless for the distributions it feeds, but here it would hide a missing object behind a false pose difference with a neighbour, or lose a class conflict under one id.

**Presence.** A box of A that found no partner in B's list at that sample is a `presence` record (`agent_a` has it, `agent_b` does not). The scene format has no field for whether B could have seen an object it does not list, so the record does not say. It states what B's own list holds next to this sample: `adjacent_time_us` is B's label time just before and just after (null where there is none), and `listed_adjacent` says where B's list holds the same track id:

- `both`: at the label time before and at the one after. A one-sample gap in B's list.
- `before` or `after`: at one of the two only. The object leaves or enters B's list, which is what an own-observation list does when an object leaves or enters view; at B's first or last label time there is only one neighbour, so the value is never `both` there.
- `neither`: at none of B's neighbouring label times.
- `unknown`: nothing can be looked up, because the scene has no recorded observer field (`seen_by` is not available for it, so a list is not known to be B's own observations), the box has no track id, or B labels no other time.

This is derived from B's neighbouring label times, however far away they are (`adjacent_time_us` shows it). No range, occlusion or line-of-sight test is made. `visibility_a` copies the visibility A recorded for its own box, or null.

**Geometry.** For every pair: the 3D distance between the world centres in metres; the yaw difference in degrees, `|yaw_a − yaw_b|` wrapped into `[0, 180]` (179° against −179° is 2°; a half turn is 180°, because the evaluator does not treat a box as its own mirror image and neither does this); and the absolute difference of length, of width and of height in metres. A `geometry` record is written when a value is **above** its threshold; `exceeded` names which of `center`, `yaw`, `length`, `width`, `height`. Equal to the threshold is not above it.

**Class.** A pair whose categories differ is a `class` record. By construction it is never a `shared_track` pair.

**Timing.** Let `T_A` and `T_B` be the label times of the two agents. A time `t` of one agent that the other does not label is an offset sample. The other agent's nearest label time `t'` (a tie keeps the earlier, as the scene format's nearest-time rule) gives `gap_ms = |t − t'| / 1000`. A `timing` record is written when `gap_ms` is above `timing_ms`. When `t` and `t'` are each other's nearest and neither is labelled by the other agent, the two give one record, at the earlier time. Boxes at an offset sample are not compared with the other agent's boxes of another time, whatever the threshold: with a threshold above zero the offset is accepted silently, and it still shows in `samples_offset`. `agent_b_has_pose` says whether the other agent has a pose sample at exactly `t`. When it has one, it was recorded at that instant and its list may simply be empty: the scene format has no row for "labelled nothing here". Such records are counted apart (`timing_with_pose`) and the pair summary counts those samples (`samples_offset_with_pose`). A known limit: the one record of two mutually nearest times carries `agent_b_has_pose`, and so its weight, for the earlier time only; whether the first agent has a pose sample at the later time is visible only in `samples_offset_with_pose`, which counts both times.

## Thresholds

| Name | Default | Where the value comes from |
| --- | --- | --- |
| `center_m` | 1.0 m | `loc_centre_m` in `coperceive/evaluation/failures.py` |
| `yaw_deg` | 15° | `loc_yaw_deg` in the same file |
| `size_m` | 0.5 m per axis | **new**: the repository has no size tolerance. Half the centre limit: with equal centres a 0.5 m longer box moves each end face by 0.25 m. Our choice, not a published value |
| `timing_ms` | 0 ms | `sync_tolerance_us = 0` in `coperceive/validate.py` |
| `match_center_m` | 2.0 m | `PAIR_MIN_GATE_M` in `coperceive/evaluation/union.py` (also `computed_max_center_m` in `validate.py`) |
| `match_size_fraction` | 0.5 | `PAIR_SIZE_FRACTION` in `union.py` (also `computed_size_fraction` in `validate.py`) |

A test pins the defaults to those sources. Every threshold is a finite number of at least 0; `yaw_deg` is at most 180. The report states the thresholds it used.

## Score

Each record carries `score`: 1 for `geometry` and `class`, for `timing` when the other agent has no pose sample at that time, and for `presence` with `listed_adjacent` `both`; 0 for every other record.

```text
score(sample t) = number of geometry and class records with time_us = t
                + number of timing records with time_us = t and agent_b_has_pose = false
                + number of presence records with time_us = t and listed_adjacent = both
score(scene)    = sum of score(sample t) over the scene's samples
```

The unit is records. A pair that differs in pose and in class counts twice. The records that score 0 are the ones a correct dataset also produces: an object entering or leaving one agent's list, an object only one agent ever lists (in OPV2V each list holds that agent's own lidar hits and never the agent itself, see [the OpenCOOD dataset page](../datasets/opencood.md)), a list that may be empty, and everything `unknown`. They stay counted per sample, pair and scene under their own keys (`presence_before`, `presence_after`, `presence_neither`, `presence_unknown`, `timing_with_pose`), so a reader can order by them without recomputing. Whether the weights suit real data is open until the measured counts exist; they are written into every report.

## Report

One JSON document per run: `thresholds`, the `score` formula, unit and weights, a `summary`, one entry per scene, and `unreadable` scenes with the error text (absolute paths of the scene and the root are replaced by `.`; a scene is named by its folder name). Per scene: `seen_by` (what the scene records), `agents`, `pairs` (samples compared, skipped, offset and offset with a pose; matches by kind; counts), `shared_track` (distributions of centre and yaw difference over shared-track pairs, the same quantity `coperceive validate` reports), `samples` (every sample with its score and counts) and `records`.

A record names `kind`, `time_us`, `agent_a`, `agent_b` and, for a box, `row_a`/`row_b` (rows of `annotations.parquet`), `track_id_a`/`track_id_b`, the categories and `center_a` (A's box centre in the world frame). With the scene's `directory` that is enough to open the viewer at that sample and object.

Order is fixed: scenes by folder name; records by time, then the scene order of `agent_a`, then of `agent_b`, then kind (`presence`, `geometry`, `class`, `timing`), then A's track id as text (boxes without one last), A's world centre and last the rows. So the order does not depend on the row order of the annotation table. Counts, pairs and samples always cover every record. `records` lists at most `max_records` per scene (default 1000, 0 for all), keeping scored records first; `records_total` and `records_omitted` say what was left out.

`check_report` is the hand-written checker, kept in step with the schema (a whole number written as `5.0` is an integer to both); a test runs both on the same broken documents. `report_text` and `write_report` check first, so the command neither prints nor writes a document that does not check.

## Which datasets record what

The table is on the user page ([Agent disagreement](../guides/agent-disagreement.md), "What the other agent's list holds"). It restates `coperceive/seen_by.py` and the adapter manifests: OPV2V and Griffin record the observer, so `listed_adjacent` is looked up there; every other adapter gives `unknown`. Nothing in it was inferred from data.

## Cost

Per scene: one world placement per box (a pose lookup that is linear in the agent's pose samples), then for each pair and common sample the id step is linear in the two lists and the computed step is the product of the two box counts left after it. Timing is a binary search per offset sample. All records of one scene are held in memory. Measured cost on real scenes is in the pull request, not here.

## Part 2 and later readers

- **Scene route and viewer overlay (part 2, built).** See the next section.
- **Annotation review queue (item B4, `coperceive/patches/queue.py`).** It orders samples by `samples[].score`, and scenes by the scene `score`, from `SceneDisagreement`. It does not read a report, which cannot be tied to one state of a scene. A `presence` record with `listed_adjacent` `both` is a candidate for copying A's box to B; `geometry` and `class` records name both rows to compare.

## Part 2: route and overlay

**Route.** `GET /api/scenes/{scene_id}/disagreement?time_us=` with the command's six thresholds as optional query parameters (same names and defaults, declared as one request model, so OpenAPI lists them). The scene id goes through the scene routes' own check (`_scene_dir`, or the remote check) before any path is built; the thresholds go through `DisagreementThresholds`, so a value the command refuses is a 400 with the command's message, a value that is not a number is FastAPI's 422, and so is a parameter the route does not know (a misspelt threshold is refused, as the command refuses an unknown option, instead of being answered with the default). The answer (`SceneView.at` in `coperceive/disagreement.py`, response model `DisagreementView`) holds the scene summary (score, counts, observer field, agents), every sample as `{time_us, score}`, the shown sample with its counts, and the records at `time_us`. Each record is exactly the report's record, wrapped as `{record, box_a, box_b, pair_gate_m}`: `box_a`/`box_b` are the indexes of its boxes in that sample's frame document (the frame route lists a sample's boxes in table order, so the row's place among the rows of its time is that index), and `pair_gate_m` is the pairing gate of its two boxes (null for one box). At most 1000 records of one sample are listed (`VIEW_MAX_RECORDS`), scored ones first, the report's rule; `records_total` and `records_omitted` say what was left out. The adapter for the observer field is read from `COMPLETE.json` as the scene summary reads it.

**Cost.** The viewer asks once per sample shown. The server analyses a scene once per scene, adapter and thresholds and keeps that one result, keyed by the scene cache's path and file signature (the times of `manifest.json`, `COMPLETE.json` and `images.parquet`), so it is refreshed exactly when the scene cache reads the scene again, and no old scene is held. The routes run in a thread pool and the viewer asks at every sample while it plays (a cancelled request does not stop the server's work), so the analysis runs under a lock: a request that arrives while the first analysis runs waits for it and reads its answer instead of starting a second one. Each answer is then a binary search for the sample's records plus the list of samples.

**Overlay.** Off until the user turns it on, not saved. The viewer asks for the scene and time of the frame on screen (the frame the boxes come from) and shows an answer only when its scene and time are that frame's, so a slow answer for another sample, or for the scene just left, is dropped. The marks group carries the `scene|time` it describes and the `scene|time` of the boxes drawn; drawing a sample's boxes hides the group until it is rebuilt for that sample, and a group rebuilt while the stage already shows the next sample's boxes stays hidden, so marks never sit on another sample's boxes (the rule the points and boxes already follow). The kinds differ by line style, colour second: solid outline plus a solid line between the centres (`geometry`), long dashes (`class`), dotted outline plus a dotted ring at `center_a` (`presence`), nothing drawn (`timing`). An outline is drawn only on a box that is shown; rings and lines always. Scored samples are hollow notches on the timeline. Every jump (previous or next scored sample, a presence record's neighbouring label times, a timing record's other label time) calls `goToViewLocation` with the scene and time, the shared way to go to a place, so it is one history entry and follows the place rules of B2a.

**Ids that name two objects.** On V2V4Real equal track ids can name different objects, so the scene's id pairing reports id collisions there as large `shared_track` geometry records. Options for this part:

1. Say so in the overlay: a `shared_track` record whose centre distance is above its pair's pairing gate (`max(match_center_m, match_size_fraction × the longer length)`) is flagged in its row, drawn with a dashed joining line, and counted in the legend (`id_pairs_beyond_gate`: records, so one per pair and sample; the legend says so). Only a `geometry` record carries the centre distance, so a far pair is flagged through its `geometry` record; with the default thresholds every such pair has one (its distance is above the gate, so above `center_m`), while a route call with `center_m` above the gate can leave a far pair with only a `class` record, which is not flagged. The analysis, the report and the command do not change.
2. An opt-in pairing rule (pair by position only), as a threshold of the command and the route. It changes the records and the report's thresholds block, needs a report format change or a new field, and the same question is open for `associate`.
3. A per-dataset rule. It needs a dataset fact in code, which the first part decided against.

Chosen: 1. It is the smallest change, fully reversible (it only reads the records), uses a bound the analysis already documents, and leaves the default pairing as the scene's ids. Option 2 stays possible later and would then be decided together with `associate`.

**Not in this part.** Thresholds cannot be changed in the viewer (the route takes them; the block uses the defaults and states them). The report file is not read by the viewer.

## Risks and limits

- **`listed_adjacent` is about lists, not about sight.** `both` is a place to look, not an error by itself: an object can be hidden from B for one sample. The neighbouring label time can be far away when B labels sparsely.
- **An empty label list looks like no label list.** The scene format has no row for "this agent labelled nothing at this time". Such a time is an offset sample; A's boxes there are not compared, so no `presence` record is written for them. It shows as a `timing` record that scores 0 (`agent_b_has_pose` true) and in `samples_offset_with_pose`.
- **Ids reused for different objects.** Step 1 has no distance condition. The geometry conventions page records that the V2V4Real adapter pairs objects by each file's own key ([V4R-10](../geometry/conventions.md#v4r-10)); a run on one real scene showed that equal keys there do occur for different objects (every equal-key pair was beyond the centre threshold). They show as large `geometry` records with `match` `shared_track`, the guide says how to read them, and the exception in step 3 keeps close boxes with other keys apart. Part 2 flags such a pair in the viewer and changes no pairing (see "Ids that name two objects" under "Part 2: route and overlay" above); the same question for `associate` stays open.
- **Asynchronous agents are not compared.** Agents whose label times never coincide give only `timing` records or, under a threshold, nothing.
- **Size of the report.** Scenes with many presence differences produce many records; the cap keeps the file bounded and the counts complete.

## Decisions

- A new command and document, not new blocks in the `validate` report: the app reads that report and must keep getting the same one.
- A presence record states evidence (`listed_adjacent`, `adjacent_time_us`) and no verdict on visibility. Options were a `could_see` verdict from the same lookup (it called an object leaving view a disagreement and claimed "could not see" without a source), "the other agent lists the id anywhere in the scene" (weaker, marks most differences) and a range gate (a guess).
- An id the scene did not promote pairs two boxes only inside the pairing gate, and two different ids the two agents share are never paired by position. Options were the id alone (it paired boxes 25 m apart in the synthetic fixture) and distance alone (it pairs neighbours the dataset calls different objects).
- Own pairing loop instead of calling `associate`: ids that the scene did not promote must be paired first, and boxes are placed once per scene instead of once per call.
