# Annotation patches

An annotation patch is a JSON file of edits to the 3D boxes of one prepared scene: move, turn, resize or re-class a box, add one, delete one, or mark a keyframe. The scene and the raw dataset are never changed. Coperceive reads the scene, applies the patch in memory and works with the result.

This page covers the file, the `coperceive patches new`, `check`, `apply`, `export` and `queue` commands, editing boxes in the viewer, the routes of the app's server and the Python functions. Evaluation does not read patches: scores are computed against the scene's own boxes. To evaluate against corrected boxes, write a corrected copy of the scene (below) and evaluate that copy instead.

## Where a patch lives

Beside the scene folders, never inside one:

```text
scenes/
  demo-junction/                 the prepared scene (not touched)
  annotation-patches/
    demo-junction/
      review-1.json              one patch; a scene can have several
```

Preparing a scene again can delete and rewrite its folder, so a patch kept inside it would be lost. The `annotation-patches` folder is not listed as a scene.

`coperceive patches new` creates a patch file only where no file of that name exists, and never writes through a link: it stops when `annotation-patches`, or the scene's folder inside it, is a link. It also stops for an id the patch format would refuse, for a patch id that no file can have on Windows (`CON`, `nul.x`), and for a scene that is itself named `annotation-patches`, in any letter case (its patches would lie inside its own folder; keep them elsewhere with `--patches`).

Where the scenes folder is read-only, or is a cache that mirrors a cluster's scenes (a patch kept in a cache is lost with the cache), keep the patches in a folder of your own with `--patches DIR`: the patch is then `DIR/<scene id>/<patch id>.json`. `DIR` may be a link you made, but it must lie outside the folder of every prepared scene in the scenes folder and outside the raw dataset that a cluster scene's `raw` link leads to, and the scene's folder inside `DIR` must not be a link.

## Start a patch and check it

After `coperceive demo create /data/demo`:

```bash
coperceive patches new demo-junction review-1 --scenes /data/demo/scenes
```

It prints the path of the new file, here `/data/demo/scenes/annotation-patches/demo-junction/review-1.json`. A patch id is 1 to 64 letters, digits, `.`, `_` or `-`, starting with a letter or digit. A scene id that starts with `-` goes after `--`: `coperceive patches new --scenes DIR -- -my-scene review-1`. When the patch already exists the command stops and leaves the file as it is: choose another id, or keep adding to that patch.

The file records the scene's id, its number of boxes and a fingerprint of its boxes, and has an empty `log`. Add entries to `log` in an editor:

```json
"log": [
  {"id": "e1", "entry": "edit", "op": "set_center", "agent_id": "cav-a", "time_us": 1000000,
   "box": {"track_id": "car-1"}, "frame": "world", "center": [-33.0, -1.5, 0.75],
   "note": "0.25 m to the left, onto the lidar returns"},
  {"id": "e2", "entry": "edit", "op": "keyframe", "agent_id": "cav-a", "time_us": 1000000,
   "box": {"track_id": "car-1"}},
  {"id": "e3", "entry": "edit", "op": "delete", "agent_id": "cav-b", "time_us": 1000000,
   "box": {"track_id": "ped-5"}},
  {"id": "e4", "entry": "undo"}
]
```

```bash
coperceive patches check /data/demo/scenes/annotation-patches/demo-junction/review-1.json \
  --scenes /data/demo/scenes --history
```

`check` lists every problem of the file with its place (`$.log[2].frame: ...`). With `--scenes` it also applies the patch to the scene in memory and prints how many boxes were edited, added and deleted; nothing is written. `--history` prints each log entry: here `e1` and `e2` applied, `e3` undone, and `e4` as the undo of `e3`; an edit that is undone together with others also names the first edit of their step (`(step e5)`). The exit code is 1 when the file or an edit is refused.

## Write a corrected copy

```bash
coperceive patches apply /data/demo/scenes/annotation-patches/demo-junction/review-1.json \
  --scenes /data/demo/scenes --out /data/demo/patched/demo-junction
```

`apply` applies the patch to its scene and writes the result into `--out` as a new prepared scene: the scene's tables with the patched boxes, its points, and a `COMPLETE.json` that names the patch and the fingerprints of the boxes before and after. It prints how many boxes were edited, added and deleted. The scene, its folder and the patch are only read.

`--out` must be a new folder or an empty one. It must lie outside the folder of every prepared scene in `--scenes`, outside its `annotation-patches` folder and outside the raw dataset that a cluster scene's `raw` link leads to, however the path is written: directly, through a link, through `..`, or in other letter case on a file system that ignores case. A patch that cannot be applied writes nothing. Name the folder after the scene id, inside a folder of its own as above, and open `/data/demo/patched` as a scenes folder in the viewer, or evaluate against it.

Camera image paths are written as recorded. They are relative to the scene's folder, so the copy does not show the camera images; the command says how many there are. `COMPLETE.json` is written under a temporary name and renamed last, so if writing fails part way the folder holds an incomplete copy without it: delete the folder and run the command again. Two commands that write into the same folder at the same time never mix their files: the second one stops. The copy is in Coperceive's prepared-scene format. For the dataset's own format, export the labels.

## Export the labels in the dataset's own format

```bash
coperceive adapters ingest generic --raw-root examples/generic/driving --out /data/own/scenes
coperceive patches new generic-driving review-1 --scenes /data/own/scenes
# add entries to the patch, then:
coperceive patches export /data/own/scenes/annotation-patches/generic-driving/review-1.json \
  --scenes /data/own/scenes --raw examples/generic/driving --out /data/own/labels
```

`export` applies the patch and writes the scene's label files again, in the format of the raw dataset and by their names in it, into the new folder `--out`. It writes only label files, and `coperceive-label-export.json`, which records the patch and counts the boxes kept, changed, added, deleted and left out in each file. To use the labels, copy the folder's files over a copy of the dataset. The raw dataset, the scene and the patch are only read.

`--raw` is the folder the scene was prepared from (`--raw-root` of `coperceive adapters ingest`). Its boxes must be the ones the scene has: a folder whose boxes differ from the scene's in number, agent, time, track id, class, place, size, rotation or visibility is refused. A difference only in fields Coperceive does not read, such as `speed`, is not noticed, and the export then holds that folder's values. A `dair-v2x-c` scene does not record its split: add `--param split=val`, or `train`. `--out` must not exist yet and must lie outside the raw dataset and the places a [corrected copy](#write-a-corrected-copy) may not lie in. `--json` prints the manifest.

What stays as it was:

- A file without an edit is copied byte for byte. In the other files every value of an unedited box, and every field Coperceive does not read, is kept; the layout and the comments of a YAML file are not.
- An edited box gets the new centre, angles, size or class, and nothing else about it is known. `speed`, `ass_id` and `obj_type`, the visibility in Griffin and further CSV columns keep the recorded value, which may not be true any more. In a DAIR-V2X-C label whose corners changed, the fields that describe the old place (`3d_location`, `3d_dimensions`, `rotation`, `2d_box`, `alpha`, `occluded_state`, `truncated_state`) are set to null. The command names these fields. After a change of class alone it names only further CSV columns, because the other fields do not depend on the class.
- An added box has the fields that place it, its class and its id, and no others.

Every dataset Coperceive has an adapter for can be exported. What its format can hold:

| Dataset | Label files | Whose boxes | Track id | Class | Tilt | Visibility |
| --- | --- | --- | --- | --- | --- | --- |
| `opv2v` | `.yaml` per frame | each agent's own | a whole number, required | none: every box reads as `vehicle`, another class cannot be held | yes | no |
| `v2xset` | `.yaml` per frame | each agent's own | a whole number, required | none: every box reads as `vehicle`, another class cannot be held | yes | no |
| `v2v4real` | `.yaml` per frame | each agent's own | a whole number, required | `obj_type`, which Coperceive does not read: another class cannot be held | yes | no |
| `v2x-real` | `.yaml` per frame | each agent's own | a whole number, required | `obj_type`: the classes the adapter knows, and those already in the scene's files | yes | no |
| `dair-v2x-c` | `.json` per frame | one shared list, on agent `vehicle`: a box of `infrastructure` cannot be held | none: ids are list positions, so a given id cannot be held, and deleting a box renumbers those after it | `Car`, `Truck`, `Van`, `Bus`, and those already in the scene's files | no: a tilted box cannot be held | no |
| `griffin` | `.txt` per frame | each agent's own | a whole number, required | any one word | yes, except in a file whose lines have 9 fields | yes: kept as recorded, and an added box has none |
| `generic` | one `.csv` per agent | each agent's own; an agent without a `boxes` file cannot hold one | optional | any text | no: a tilted box cannot be held | no |

Every format holds a box only where the dataset has a label file for that agent at that time, and none holds keyframe marks. The adapters' own rules for reading these files are in the [geometry conventions](../geometry/conventions.md). A scene prepared with an adapter of your own has no export; use `coperceive patches apply`.

When the format cannot hold a part of the patch, the export stops, lists every such part and writes nothing. With `--leave-out` it writes the rest and lists what is missing, in its output and in the manifest: a class or a tilt that cannot be held stays as recorded on that box, and a new box that cannot be held is not written.

In DAIR-V2X-C the order of the eight corners is not documented, and Coperceive may read length and width the other way round than other tools do (finding DAIR-10 of the geometry conventions). A new box follows Coperceive's order. Its corners are at the right places; another tool can see its heading turned by 90 degrees.

Before the folder gets its name, the written files are read back with the adapter and compared with the patched boxes, to within a thousandth of a millimetre and a millionth of a radian. An export that is stopped part way leaves a folder `.NAME.partial` beside `--out` and never one that looks finished; delete it and run the command again.

## The file

The schema is [`annotation-patch.schema.json`](../spec/annotation-patch.schema.json). Top level: `format` (`coperceive-annotation-patch`), `format_version` (1), `patch_id`, `scene` and `log`. Unknown keys are refused.

`scene` holds `scene_id`, `annotation_count` and `annotations_sha256`. The fingerprint covers every stored value of every box, in any row order. A patch is refused for a scene whose boxes changed after the patch was started, for example because the scene was prepared again with a changed adapter; the message gives both fingerprints. The fingerprint does not cover the poses.

The fingerprint and the `row` key below are built from row digests. A row digest is the sha256, as 64 lower-case hexadecimal digits, of one box written as a compact JSON array in UTF-8: `[agent_id, time_us, track_id, category, cx, cy, cz, length, width, height, qw, qx, qy, qz, visibility, frame]`, the sixteen columns of the scene's annotation table in order, with `,` between the values and no spaces. `time_us` is a JSON integer. Every other number is a string, the hexadecimal form that Python's `float.hex` prints (`0x1.8000000000000p+0` for 1.5), so no digit is lost. A missing track id or visibility is `null`. Text is a JSON string with characters outside ASCII written as they are (Python's `json.dumps` with `ensure_ascii=False`). A body-frame box of agent `a` at time 0 with track id `7`, class `car`, centre (2, 1, 0.5), size (4, 2, 1.5), no rotation and no visibility is the sha256 of this line:

```text
["a",0,"7","car","0x1.0000000000000p+1","0x1.0000000000000p+0","0x1.0000000000000p-1","0x1.0000000000000p+2","0x1.0000000000000p+1","0x1.8000000000000p+0","0x1.0000000000000p+0","0x0.0p+0","0x0.0p+0","0x0.0p+0",null,"body"]
```

`annotations_sha256` is the sha256 of the row digests of all boxes of the scene, sorted and joined by one newline character, with none at the end. `new_patch` computes it, and `row_digest` gives the digest of one box (see [From Python](#from-python)).

Every edit has `id` (unique in the log), `entry: "edit"`, `op`, `agent_id`, `time_us` (microseconds, an integer) and an optional `note` of up to 500 characters.

| `op` | Also needs | What it does |
| --- | --- | --- |
| `set_center` | `box`, `frame`, `center: [x, y, z]` in metres | Replaces the centre. |
| `set_rotation` | `box`, `frame`, `rotation: [qw, qx, qy, qz]`, a unit quaternion | Replaces the rotation. |
| `set_size` | `box`, `size_lwh: [length, width, height]` in metres, each above 0 | Replaces the size. |
| `set_class` | `box`, `category` | Replaces the class. |
| `add` | `frame`, `track_id` (a string or `null`), `category`, `center`, `rotation`, `size_lwh`; optional `prediction` | Adds a box for that agent and time, stored in `frame`, without a visibility value. In the body frame the agent needs a pose sample at exactly that time. |
| `delete` | `box` | Removes the box. |
| `keyframe` | `box` | Marks a box that has a track id as an anchor for interpolation. Changes nothing. |
| `clear_keyframe` | `box` | Removes the mark of a box that is a keyframe. Refused when it is not one. |

`frame` says how `center` and `rotation` are given: `"body"` is the body frame of `agent_id` at `time_us` (x forward, y left, z up), `"world"` is the scene's world frame. When that is the frame the box is stored in, the numbers are stored as written. Otherwise they are converted with the agent's pose at exactly that time, and the edit is refused when the agent has no pose sample there. Yaw 90° about z is `[0.7071067811865476, 0, 0, 0.7071067811865476]`.

`box` names the box with exactly one key:

- `{"track_id": "car-1"}`: the box of that agent and time with this track id.
- `{"row": "<64 hex digits>"}`: the box whose row in the scene's table has this row digest (above), for a box without a track id. The digest stays the box's name after edits changed it.
- `{"added_by": "e7"}`: the box that the `add` edit `e7` created.

A key that fits no box, or more than one, stops the patch at that edit: `edit e1 (delete) cannot be applied: 2 boxes of agent cav-a at 1000000 us have track id 'car-1', so the key is ambiguous. Nothing was guessed. Name one box by its row digest: ...`. Boxes whose rows are identical in every value cannot be named by any key and cannot be edited by a patch. The track id, agent and time of a box cannot be edited; delete the box and add another.

`prediction` says that an added box was [accepted from a run](#suggestions-from-a-run): `{"run_id": "det-v1", "model": "my detector 1.0", "agent_id": "cav-a", "source": "fused", "boxes_sha256": "<64 hex digits>", "row": 12, "score": 0.83}`, all seven and no other. `agent_id` and `source` name the output, `row` counts the rows of the run's `boxes.parquet` for the scene from 0, `boxes_sha256` is the sha256 of that file, and `model` is `null` when the run names none or one that the next paragraph refuses. The checker does not look for the run: a patch can be shared without it.

No path, host name or account name belongs in a patch: it is kept beside a dataset and shared with it. A string is refused, in a note too, when it holds an absolute path (also inside quotes, backticks or brackets), a link, `name@host`, a host name that ends in a common domain such as `.org` or `.edu`, or an IPv4 network address. Text such as `left/right`, `N/A`, `km/h` or `1/2` is fine; a slash right after a symbol is taken for a path, so write `deg/s`, not `°/s`. The rule is a net, not a guarantee: it cannot recognise a bare machine or account name, a host under another domain, an IPv6 address, a relative path, or a path written right after a letter or digit, so read a patch before you share it.

A `review` marks an entry of the [review queue](#the-review-queue) as reviewed: `{"id": "m2", "entry": "review", "reviewed": true, "kind": "presence", "time_us": 0, "agent_a": "a", "agent_b": "b", "boxes": [{"row": "<64 hex digits>"}], "thresholds": {...}, "boxes_sha256": "<64 hex digits>", "record_sha256": "<64 hex digits>"}` and an optional `note`. `boxes` holds one key for `presence`, two for `geometry` and `class` and none for `timing`, each a `row` or an `added_by`. With `reviewed: false` it takes the mark back. It changes no box. The app writes these entries; the digests make them impractical to write by hand. A Coperceive from before reviews refuses a patch that holds one.

## Undo, redo and history

A review is undone and redone like an edit.

The log only grows. `{"id": "...", "entry": "undo"}` takes the most recent edit in effect out of effect; `{"entry": "redo"}` puts the most recently undone edit back. A new edit after an undo ends the chance to redo, and the undone edit stays in the file as history. An undo or a redo with nothing to act on makes the file invalid. Only the edits in effect are applied, in log order.

**Several edits as one step.** Edits that follow each other in the log and carry the same `group` are undone and redone together. The value is the `id` of the first edit of the step, which carries it too:

```json
{"id": "e5", "entry": "edit", "op": "add", "group": "e5", "agent_id": "cav-b", ...},
{"id": "e6", "entry": "edit", "op": "add", "group": "e5", "agent_id": "rsu", ...},
{"id": "u7", "entry": "undo"}
```

Here `u7` takes `e5` and `e6` out of effect. A `group` that is neither the edit's own id nor the group of the entry directly before it makes the file invalid, so a step is never split. `group` is optional: an edit without it is a step of its own, and a patch without any means what it always did.

## In the app's server

The server that `coperceive serve` starts reads and writes the patches of the scenes it serves, through the same code as the commands: the same place beside the scenes, the same checks and the same writer. The viewer's [Edit boxes](#in-the-viewer) uses these routes and nothing else. They need the server's token like every other `/api` route, and each `POST` also the `X-Coperceive-Request: 1` header. Changes are `POST` only.

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/api/scenes/{scene_id}/patches` | `{scene_id, available, reason, patches}`: each patch file of the scene, in the order of the patch ids, with `patch_id`, `entries`, `edits_in_effect` and `matches_scene` (false once the scene's boxes changed after the patch was started), or with its `problem` when it is not a usable patch of the scene. Listing creates nothing. |
| POST | `/api/scenes/{scene_id}/patches` | `{"patch_id": "review-1"}`: `coperceive patches new` for that scene; the answer is the new patch's history. 409 when that patch exists. |
| GET | `/api/scenes/{scene_id}/patches/{patch_id}/history` | `{scene_id, patch_id, entries, edits_in_effect, undone, undo_target, redo_target, history}`: every log entry as the file holds it (`entry`), each edit's `state` (`applied` or `undone`) and the edit each undo or redo acted on (`target`). `undo_target` is the edit an undo would take out of effect now, `redo_target` the one a redo would put back; for a step of several edits each names its first edit, as `target` does. |
| POST | `/api/scenes/{scene_id}/patches/{patch_id}/entries` | One edit: the fields of its operation (table above, without `id` and `entry`) and `expected_entries`. Answers the history, with the new entry last. |
| POST | `/api/scenes/{scene_id}/patches/{patch_id}/undo` | `{"expected_entries": 3}`, with an optional `note`: appends an `undo`. |
| POST | `/api/scenes/{scene_id}/patches/{patch_id}/redo` | The same for a `redo`. |
| GET | `/api/scenes/{scene_id}/patches/{patch_id}/queue` | The [review queue](#the-review-queue) of the scene with the patch applied, as `coperceive patches queue --json` gives it per scene; nothing is written. Optional: `kind=`, `unreviewed=true` and `max_entries=` (200; at most 1000). |
| GET | `/api/scenes/{scene_id}/review-progress?patch_id=` | One scene of [Scenes to review](#scenes-to-review): `{directory, asked_patch_id, error, patch_id, log_entries, agents_with_boxes, score, stored_score, progress, thresholds, basis}`, with the numbers `coperceive patches queue` gives for it. `patch_id` in the answer is null where the scene has no patch of that id: the numbers are then for the boxes as stored. `error` is the command's reason for a scene it cannot read. |
| GET | `/api/scenes/{scene_id}/review-basis?patch_id=` | `{scene, patch, thresholds}`: digests of what those numbers depend on now. A part that differs from the row's `basis` says that the row is out of date. |
| POST | `/api/scenes/{scene_id}/patches/{patch_id}/reviews` | `{expected_entries, reviewed, kind, time_us, agent_a, agent_b, boxes, boxes_sha256, record_sha256}` as the queue listed the entry, and an optional `note`: marks it, or with `reviewed: false` takes the mark back. 409 when the queue holds it no more, or with other values; 400 when `boxes` cannot name an entry of that kind. |
| GET | `/api/scenes/{scene_id}/patches/{patch_id}/copies?agent_id=&time_us=` | What copying one box to every other agent at its sample would add ([Copy and fill](#copy-and-fill)); nothing is written. Name the box with one of `track_id=`, `row=` or `added_by=`. `keep_track_id=true` or `false` overrides whether the copies keep the track id. |
| POST | `/api/scenes/{scene_id}/patches/{patch_id}/copies` | `{expected_entries, agent_id, time_us, box, agents, keep_track_id}` and an optional `note`: adds the copies to the `agents` named, as one step. |
| GET | `/api/scenes/{scene_id}/patches/{patch_id}/fills?agent_id=&track_id=&start_us=&end_us=` | What filling a track between two neighbouring keyframes would add; nothing is written. |
| POST | `/api/scenes/{scene_id}/patches/{patch_id}/fills` | `{expected_entries, agent_id, track_id, start_us, end_us}` and an optional `note`: adds a box at every sample that can get one, as one step. |
| GET | `/api/scenes/{scene_id}/patches/{patch_id}/suggestions?run_id=&agent_id=&source=&time_us=` | The boxes a run predicted for that output at that sample, as [suggestions](#suggestions-from-a-run); nothing is written. Optional: `for_agent=` (another agent to add them for), `min_score=`, `category=` and `overlap=` (the BEV IoU from which an existing box counts as the same). |
| POST | `/api/scenes/{scene_id}/patches/{patch_id}/suggestions` | The same fields, with `expected_entries`, the `boxes_sha256` of the answer, `accept: [{"row": 12, "track_id": null}]` and an optional `note`: adds the accepted boxes, as one step. |
| GET | `/api/scenes/{scene_id}/patches/{patch_id}/label-export` | `{scene_id, patch_id, entries, unavailable, format, params, run}`: what the scene's label format can hold, the parameters of its adapter with the value the scene records, or why its labels cannot be exported here, and the server's last check or export (`run`: `state` `running`, `done` or `failed`, with `outcome` or `problem`), which may be one of another patch. |
| POST | `/api/scenes/{scene_id}/patches/{patch_id}/label-export` | `{expected_entries, write, raw, out, params, leave_out}`: `coperceive patches export` for the patch, or with `write: false` a check that writes nothing. The answer comes at once, with `run` running; `GET` says how it ended. 409 while another one runs. |
| GET | `/api/scenes/{scene_id}/patches/{patch_id}/frame?time_us=` | The scene's frame document at that sample with the patch applied, and a `patch` block: `patch_id`, `entries`, `edits_in_effect`, `edited`, `added`, `deleted` and the `keyframes` in effect, each with the `box` key that names it in an edit. |

An edit to append, for example:

```json
{"expected_entries": 0, "op": "set_center", "agent_id": "cav-a", "time_us": 1000000,
 "box": {"track_id": "car-1"}, "frame": "world", "center": [-33.0, -1.5, 0.75]}
```

`expected_entries` is the number of log entries the patch had when you last read it. When the file has another number, someone changed it meanwhile: nothing is written, and the answer is 409; read the history again and repeat the change. The server gives each new entry its id: `e<n>` for an edit, `m<n>` for a review, `u<n>` for an undo and `r<n>` for a redo, where `n` is the entry's place in the log counted from 1 (the next free number if a hand-written entry took that id). An `add` names its box `{"added_by": "e<n>"}` in later edits.

The two `GET` routes for a copy and a fill answer `{scene_id, patch_id, entries, action, category, track_id, note, places}`: `entries` is the log length the answer holds for (send it as `expected_entries`), `track_id` the one the new boxes get, `note` what to know about the dataset's track ids or about two keyframes of different classes, or `null`, and `places` every agent and sample considered, with `reason` `null` where a box would be added and the reason where none can be. The `POST` makes the same plan again and writes all of its boxes in one write, or nothing.

`GET .../suggestions` answers the question with its limits as used, `entries`, `model`, `boxes_sha256`, `scene_classes`, `notes` (what no check can tell) and `suggestions`: every box of the output at the sample, the highest score first, with its `row`, `category`, `scene_class` (false for a class no box of the prepared scene has), `score`, `center`, `size_lwh` and `yaw_deg` in the world frame, `overlap_iou` and `near` for the existing box it overlaps most, `other_agent` (which label another agent has at this place, or `null`), `overlaps_row` and `overlaps_row_iou` (the offered box with a higher score at this place, or `null`), and `reason`, `null` where the box can be added. The `POST` makes the same list again; a row that is not offered, or a run whose file changed since, refuses the whole request.

An entry is written only when the patch with it passes the same checks as `coperceive patches check --scenes` and applies to the scene; otherwise the answer is 400 with the checker's or the apply step's message, and the file is unchanged. A field that the request format does not know, a number given for a text, a text or `true` given for a number, or a time that is not a whole number is 422; numbers are written as you sent them. A scene or a patch that does not exist is 404.

One writer at a time changes a patch file: it first creates `<patch id>.json.writing` beside it, exclusively, then reads and checks the patch, writes the new text into that file and renames it over the patch, so a reader finds the whole old file or the whole new one. Starting a patch takes the same file and then gives it the patch's name, so a reader finds no patch or the whole new one. A second writer that finds `.writing` stops with 409 and changes nothing. On Windows a file that another program has open cannot be replaced: the change is then a 409 too, and repeating it once the file is closed works. If a writer stopped part way (the computer turned off), that file stays and every change is refused with a message that names it: when no other Coperceive is changing the patch, delete it.

**Box keys in the frame document.** Every box of `GET /api/scenes/{scene_id}/frame` carries `row_digest`, its row digest (above): the key that names it in an edit, and the only one for a box without a track id. In a patched frame each box carries `row_digest` and `added_by`: the digest of the box's row in the scene as stored, also after edits changed the box, and `null`; or, for a box an `add` created, `null` and the id of that edit.

**Folders for the label export.** `raw` and `out` are full paths on the computer the server runs on (`~` is the home folder of its account), and the only folders outside the served one that a route takes. They follow the rules of `coperceive patches export`: `raw` is only read, and `out` must not exist. They are read only from the body of a `POST`, which needs the server's token and the request header above. Without a token the server answers only this computer's own names on its own port, and a web page of another origin cannot send the header, so it can neither start an export nor find out whether a folder exists. Other accounts of the same computer can reach a server without a token: on a shared computer, start it with one (`--token-file`). A server on an address that other computers can reach (`--host`) exports no labels, with or without a token: use the command there.

**Where the server keeps no patches.** Patches go only into `annotation-patches` beside the scenes of the served folder, with the rules of [Where a patch lives](#where-a-patch-lives); the server has no `--patches` folder. It refuses, and `GET .../patches` answers `available: false` with the reason, for scenes read from a cluster over SSH (the local folder is a cache, and a patch in it would be lost with it: on the cluster, use `coperceive patches new --patches DIR`, and `coperceive patches export` where the raw dataset is), for an opened result bundle (read-only), and when the served folder is itself one scene folder. A scene whose folder is a link, a link in place of `annotation-patches`, of the scene's folder in it or of a patch file, and a patch folder that would lie inside a prepared scene or inside the raw dataset a scene's `raw` link leads to are refused with 400 and the reason. A patch file that is a link is never read or written: `GET .../patches` lists it with that problem, and starting a patch of that name is 409, as for any existing file.

## In the viewer

The viewer's right panel has an **Edit boxes** card for the scene on screen. It starts closed: choose **Show**. It then stays shown when you go to another scene, until you choose **Hide** (after **Close patch**, while a patch is open). To take the card away, turn off **Edit boxes** in the main window's Settings → Viewer (it is on by default).

1. **Open a patch.** The card lists the scene's patches with their number of entries. A patch that no longer matches the scene's boxes, or that cannot be read, is listed with the reason and cannot be opened. To start one, type a patch id and choose **Start a patch** (the same as `coperceive patches new`). While a patch is open, everything the viewer draws from the scene's frames shows the scene with that patch applied: the 3D view, the scene card's counts, the Selected card, the map of agents and boxes around the selection, and the timeline's box count at each sample (read again for every sample after each change). What the server computes from the scene, such as scores, agent disagreement and payload sizes, still uses the boxes as stored. **Close patch** goes back to the scene as stored.
2. **Choose a box**: click it in the 3D view or choose it in **Box at this sample**, which names each box by its class, track id, agent, place and key, so that two boxes with the same track id read apart. A click takes the drawn box nearest to you: where a prediction of the run chosen in the Predictions card stands in front, choose the box in the list, or hide the prediction's source in that card. The fields show the box's centre in metres in the world frame, its size in metres and its yaw in degrees, counter-clockwise about the world z axis, as the view draws it, and its class.
3. **Change it**: edit the fields and choose **Apply changes**, or press Enter in a field. Each changed group (centre, size, yaw, class) becomes one edit in the patch, and one step of undo. A new yaw keeps the box's roll and pitch. **Delete box** deletes it.
4. **Add a box**: **Add a box…** opens a form at the sample on screen, filled with a copy of the selected box without its track id (move it), or, with no box selected, the place and heading of the scene's first agent; choose the agent the box belongs to, give the class and the size, and an optional track id. A new box is level and stored in the world frame.
5. **Copy and fill** copies the selected box to the other agents and fills a track between two keyframes; see [Copy and fill](#copy-and-fill).
6. **Suggestions from a run** lists the boxes a run predicted at the sample and adds the ones you accept; see [Suggestions from a run](#suggestions-from-a-run).
7. **Review queue** lists where the agents' boxes disagree and leads to each place; see [The review queue](#the-review-queue). **Scenes to review**, at the top of the card, does the same for the scenes of the library; see [Scenes to review](#scenes-to-review).
8. **Undo** and **Redo** say which edit, or which edits of one step, they would act on, and append an undo or a redo to the patch (the file keeps everything; see [Undo, redo and history](#undo-redo-and-history)). The platform's undo keys are not used for this; they stay with the text fields.
9. **Export labels…** writes the corrected label files in the dataset's own format into a new folder; see [Export from the viewer](#export-from-the-viewer).
10. **History** lists every entry of the patch in order, the edits of one step in one line: what each edit did, with its numbers, agent and time, whether it is applied or undone (in words), each undo and redo with the edit it acted on, and the note. **Note for the next change** adds a note to the next change you make.

The viewer writes nothing itself: every change is a request to the app's server, which appends one entry, or one step of entries, to the patch file with the checks above. Numbers are sent as world-frame values; for a box stored in an agent's body frame the server converts them with that agent's pose at that sample. Fields refuse what the patch format refuses (a size of 0 or less, a number that is not finite, an empty class, a class or track id over 200 characters, a note over 500, counting characters as the format does); a note or a track id of spaces only counts as none. Anything else the server refuses, such as a path in a note, is shown with the server's reason, and nothing is written.

If the patch changed after the card read it (another window, a second Coperceive, or an editor), the change is refused and nothing is written. The card says so, reads the patch again and shows its history as it is now: check it, then make the change again. If that second read fails too, the card says so and that the history shown may be out of date: close the patch and open it again. Leaving a scene closes its patch in the card. What you typed there and did not apply is kept while the viewer is open on this library, and is back when you open that patch again; **Close patch** keeps it in the same way. If a box changed since you typed into its fields, the fields show its values as they are now, and the card says what you had typed. A box whose stored values are identical to another box's cannot be named by any key, and the card says so instead of offering its fields. Scenes read from a cluster and opened result bundles have no patches; the card gives the reason.

### The review queue

**Show the queue** lists every place where two agents' boxes disagree in this scene with the open patch applied: the records of [`coperceive disagreement`](agent-disagreement.md) under its default limits. The samples with the highest score come first, and equal scores in time order. Each entry says the time, the kind, the two agents, the object and its state: **open**, **reviewed** or **stale**. Entries that the edits of this patch removed are listed below the others: **resolved**, or **replaced** when the agents now disagree there in another way. A replaced entry names the entries that took its place, and is not counted as resolved. Example: a box moved away from its partner turns one **Class** entry into two **Only one agent** entries.

A walk through one entry of each sort:

1. Open or start a patch, then **Show the queue**. The line above the list says how far you are: `0 of 5 reviewed, 0 entries resolved by this patch.`
2. Choose an entry **Only one agent** and **Open entry** (or press Enter in the list). The view goes to its sample, and the box of the agent that has the object is selected.
3. Look at the points. If the other agent should have the object, choose **Copy to the other agents…**: only the agent that lacks it is ticked. **Add 1 box** writes the copy, and the entry moves to **Gone with this patch**, as resolved.
4. **Next unreviewed** opens the next entry, here a **Pose or size** entry. **Open the box of …** selects the second agent's box. Suppose the difference is right as it is: write why in **Note for the next change**, and choose **Mark as reviewed**. Only an entry that you opened, or chose in the list, can be marked.
5. Close the viewer and come back later: open the same patch and show the queue. Both are as you left them.

**Take back the mark** undoes the review of the chosen entry at any time; **Undo** takes back the last change of the patch, a mark included. **Kind of disagreement** and **Unreviewed only** shorten the list; at most 200 entries are listed, those with a score first, and the counts always cover all. In the list J goes to the next unreviewed entry and K to the one before.

A mark holds for what you saw. The entry comes back as **stale**, with the reason, when a box of it changed, when other limits are used, or when something around it changed: the pose of an agent whose box the entry names or a neighbouring label time (the scene was prepared again), or what the other agent lists next to this sample. The last can be your own edit: on a dataset that records the observer, copying the object to the other agent at the next sample changes what this entry says. When the entry of a mark is gone, the line above the list says so. Boxes with exactly the same values cannot be told apart: they are one entry with their number, and a mark is for all of them. An entry cannot be opened when no agent has a pose at its time, because the viewer has no such sample, or when its box was deleted; the card says which.

On a dataset without an observer field an object that only one agent lists scores 0, because nothing says that the other agent should have seen it. Those entries come last: choose the kind **Only one agent** to go through them.

For all scenes of a folder in the order to work through them, or for a script:

```bash
coperceive patches queue --scenes /data/demo/scenes --patch-id review-1 --unreviewed
```

It prints the same entries, marks and order, the scene with the highest score first (`--json` for a program), with one scene id for that scene alone. `--center-m` and the other limits are those of `coperceive disagreement`; a mark made under other limits shows as stale. `--patch-id` stops with an error when no scene that could be read has a patch of that id. The viewer has the same order of scenes in [Scenes to review](#scenes-to-review). Entries are marked in the viewer; no command changes a patch's log.

### Scenes to review

**Show the scenes**, at the top of the **Edit boxes** card, lists the scenes of the library in the order to work through them: the highest score first, equal scores by folder name, as `coperceive patches queue` does. Nothing is compared until you ask:

1. **Patch id to count with** says which patch the numbers are for. It starts with the patch that is open. Leave it empty to count the boxes as stored, without any marks.
2. **Rank 12 scenes** reads the scenes one after another and says which one it is at. You can look at other scenes, and edit, meanwhile. **Stop** ends the run and keeps what is ranked; the button then ranks the rest. Hiding the list or the card does not stop a run.
3. Each line says the score, how many entries are reviewed, and the patch it was counted with. A scene that has no patch of that id is counted **as stored**. A scene that cannot be compared is listed last; choose it to read why. The others go on.
4. **Open scene**, or Enter in the list, goes to the scene, opens its patch of that id, also one that was started after the count, and shows its review queue. Where the scene has no such patch the card says so and opens none: open one of the scene's patches, or start one. The id is filled in for you, but only **Start a patch** creates it.

The numbers are the command's for the same scenes and patch id, under the default limits of `coperceive disagreement`. The command also lists folders that have a `manifest.json` but no `COMPLETE.json`; the viewer does not show those scenes at all. And the command follows a scene folder that is a link to a place outside the scenes folder; the app reads nothing there, so the list says that the scene could not be compared, and why.

The rows stay while the viewer is open on this library; they are not saved. A row is marked **out of date**, with the reason, when its patch changed (also by another program), when its scene was prepared again, or when the app compares with other limits. It keeps its old numbers and place until you rank again, which reads only the scenes without current numbers. Changes made outside this window are noticed when the list is shown, also with **Show** of the card, and when the window comes to the front while it is shown; during a run, when the run ends. Another patch id is another list: ranking with it starts from the beginning.

What the list says in special cases:

- **Fewer than two agents have boxes**: "nothing to compare", with score 0, so near the end.
- **Scenes on a cluster, an opened result bundle, a single scene folder**: patches cannot be kept there, so the viewer ranks nothing, says why, and names the command to run on the computer that holds the scenes.
- **A live ROS 2 session**: it has no patches, and the card is not shown while it is on screen. It is never in the list. A run stops when you open it, and keeps its rows.

### Copy and fill

Both add boxes and never change or replace one. The card first says what will change: how many boxes, of which class and track id, for which agents and samples, and for each place that gets none, why. Nothing is written until you choose **Add**. All boxes of one **Add** are one step: one **Undo** takes them all back.

**Copy a box to the other agents.** Choose the box, then **Copy to the other agents…**. Every other agent of the scene is listed; clear the box beside an agent to leave it out. The copy is at the same place in the world at the same sample, computed as under [Propagation](#propagation), and starts from the box as the patch shows it. It is stored in the frame the box is stored in. An agent gets no copy when it has no pose at exactly that sample, or already has a box with that track id there.

**Fill between keyframes.** Choose a box and **Mark as keyframe**, go to a later sample, and mark the box with the same track id there. **Between keyframes** then lists every two neighbouring keyframes of a track; choose a pair and **Fill between keyframes…**. Every sample between them is listed. A sample gets no box when the agent has no pose there, or already has a box of that track: to replace such a box by a filled one, delete it first. There is no limit on how far apart two keyframes may be: the card gives the time between them, and a turning object needs keyframes close together. Where one keyframe is stored in the body frame and the other in the world frame, the filled boxes are stored in the world frame. Every filled box has the class of the first keyframe; when the later one has another class the card says so. **Remove keyframe mark** takes a mark away and leaves the boxes.

**Track ids.** A copy keeps the track id only where it names the same object in every agent:

| Dataset | What a track id is | Copy | Fill |
| --- | --- | --- | --- |
| V2V4Real | a key of each vehicle's own file | without the id, unless you keep it | as usual |
| DAIR-V2X-C | the place of a box in its sample's list | without the id, unless you keep it | the card warns that the same id at two samples can be two objects |
| Every other dataset | taken as the object's id in every agent | with the id, unless you clear **Keep the track id** | as usual |

The dataset is the one that the scene's `COMPLETE.json` names, or, when it names none that Coperceive knows, the one its world frame belongs to alone. A copy without a track id cannot be recognised as the object another agent already has under its own id: that agent then gets a second box. The card says so; look at the 3D view before you add it.

The commands have no counterpart: `coperceive patches` starts, checks and applies a patch and appends no edits. `patches check` and `patches apply` read copies, fills, steps and removed marks like any other entry.

### Suggestions from a run

A box a model predicted is not a label. This section shows what a run found at the sample on screen, and you decide box by box; nothing is ticked when the list opens, and nothing is written until you choose **Add**. An accepted box is an ordinary added box: move it, change its class, delete it or undo it like any other.

1. Choose the **Run** (the runs the viewer lists for the scene), the **Output of agent** and the **Source**. The boxes are suggested for the agent whose output they are; **Add for agent** takes another one, and the boxes are then carried by the two agents' poses as under [Propagation](#propagation). That agent may not see the object. The form starts with the run chosen in the Predictions card.
2. Set limits if you want to. Without a **Minimum score** every box is listed, the highest score first; the run's own note on its scores is shown, because scores of two models do not compare. **Predicted class** keeps one class.
3. **Show suggestions…** lists the boxes with class, score, place, size and yaw. Under **Not offered** are the others, each with the reason: below your minimum, another class, no pose for the agent, already accepted, or an existing box of the agent overlaps it with a BEV IoU at or above the limit. The limit is the evaluation's display threshold (0.5) unless you give another; raise it to be offered such a box. The list says which limit was used.
4. Tick the boxes that are right and choose **Add**. All of them are one step, which one **Undo** takes back. When two offered boxes overlap each other from the same limit on, whatever their classes, the one with the lower score names the other's row: add only one of them. **Choose all** leaves the lower ones out.

**Look before you keep a box.** The card does not draw the suggestions; it gives their place, size and yaw. Choose the same run in the Predictions card: the 3D view then draws its boxes, as far as that card's settings let them through. For an evaluated run these are source, status and score. The boxes of a run that is not evaluated are drawn too, in one style of their own, and are chosen by source and score.

**Boxes that only another agent sees.** A cooperative output can hold objects that the agent whose output it is does not see, and scoring counts them as right because a connected agent labelled them ([evaluation rules](../eval-spec.md)). In a dataset with labels per agent such a box is a wrong label for this agent. The run does not say which boxes these are, so the card warns for every scene with more than one agent. Where another agent has a label at the same place and sample (by the same BEV IoU limit), the suggestion names it: check whether this agent sees the object too.

An added box has no track id unless you type one beside it: the track ids in a run are the model's own numbers, not the dataset's. The class is kept as the run wrote it. When no box of the prepared scene has that class (boxes added in the patch do not count), the list says so; change it afterwards in the **Class** field.

**Which runs can be used.** A run does not record which version of the scene it was made on, or its dataset. Every box the run has for the scene must belong to an agent of the scene and lie exactly at one of its pose times, otherwise the run is refused; nothing more can be checked, and the card says so. Compare each box with the points before you keep it. A run made with faults injected or with noise added to its inputs is refused, because its boxes can be shifted and the run does not record by how much. An output with more than 1,000 boxes at the sample is refused too, because the boxes are compared with each other. A run that says nothing about faults, such as an import, is used, and the card says that it does not tell.

Each accepted box records where it came from (`prediction`, above). The history names the run, and `coperceive patches check --history` also the row and the score. [Exported label files](#export-the-labels-in-the-datasets-own-format) have no field for it: there an accepted box is a box like any other, and the patch that the export's manifest names says which boxes came from a run. The commands have no counterpart that adds suggestions, for the reason given under [Copy and fill](#copy-and-fill).

### Export from the viewer

**Export labels…** in an open patch does what [`coperceive patches export`](#export-the-labels-in-the-datasets-own-format) does, with the same files as the result.

1. The dialog names the format and what it can hold. Give the **Raw dataset folder** the scene was prepared from and a **New folder** that does not exist yet, both as full paths; both are on the computer the server runs on. A parameter the scene does not record, such as the split of a DAIR-V2X-C scene, has a field too.
2. **Check** reads the raw label files, compares them with the scene and says how many boxes would be kept, changed, added and deleted. Nothing is written. Every part of the patch that the format cannot hold is listed with the reason.
3. **Write the folder** makes the export. When something cannot be held, it waits until you tick **Leave these out of the export**; or close the dialog and change the patch.
4. The dialog then names the folder, the counts, the fields that may not be true any more or were emptied, and what was left out.

A refusal is shown in the exporter's own words. An existing folder is never written into, replaced or removed. A check or an export goes on in the server when you close the dialog, choose another scene or reload the page, and **Export labels…** shows how it ended; there is one at a time.

**Keep the viewer window of the desktop app open until an export has ended.** The export runs in the server, and the app stops its server when you close the viewer window, open another dataset or scenes folder, or quit. The export then stops too: no new folder is made, and the dialog shows nothing about it afterwards. Only the hidden folder `.NAME.partial` can be left beside the place of the new one: delete it before you export under that name again, which is refused until then. With `coperceive serve`, closing the page in the browser stops nothing; ending the command does.

A patch without an edit in effect gives the label files as recorded; the dialog says so. For a scene from an adapter of your own, whose label format Coperceive cannot write, the dialog says so and names `coperceive patches apply`. A scene read from a cluster has no patch here: run the command where the raw dataset is.

## Propagation

Two functions carry a box somewhere else. They compute boxes; they do not write them into a patch or a scene. The viewer's [Copy and fill](#copy-and-fill) uses them.

**To another agent, at the same time.** A box in agent A's body frame is placed in the world with A's pose and then in agent B's body frame with B's pose, both at the box's time. Example: A stands at (10, 0, 0) turned 90° to the left, B hovers at (0, 0, 25) unturned. A box at (2, 1, 0) in A's frame is at (9, 2, 0) in the world and at (9, 2, −25) in B's frame. Size, class and track id are kept; the visibility is dropped. Keeping the track id is right when the dataset's ids are scene-wide. Where they are not (in a prepared V2V4Real scene the ids are per vehicle file, in DAIR-V2X-C they are list positions; see the [geometry conventions](../geometry/conventions.md)), clear it before you add the box to the other agent. If either agent has no pose sample at exactly that time the answer is "no pose", naming the agent. You may ask for B's nearest pose within a tolerance you state; poses are never interpolated.

**Along a track, between two keyframes.** For each pose time of the agent strictly between the keyframes, the centre and the size are interpolated linearly, the centre in the world frame; roll and yaw each move along their shorter arc, and pitch linearly. Example: keyframes at 0 s and 0.4 s with centres (0, 0, 0) and (8, 4, 2) and yaw 170° and −170° give, at 0.1 s, the centre (2, 1, 0.5) and yaw 175°. A difference of half a turn (to within a billionth of a degree) is taken counter-clockwise. Nothing is produced at or outside the keyframes, and only boxes marked with a `keyframe` edit are anchors. An agent with only a few pose samples, such as a fixed mast, gets only those times; `interpolate_world` takes the times from you instead. This is a labelling aid, not a motion model: a turning object needs keyframes close together.

Frames, units and rotation order are those of the [scene format](../spec/format.md) and the [geometry conventions](../geometry/conventions.md): right-handed, metres, `R = Rz(yaw) · Ry(pitch) · Rx(roll)`.

## From Python

```python
from pathlib import Path
from coperceive import read_scene
from coperceive.patches.apply import apply_patch
from coperceive.patches.format import load_patch, read_document, row_digest
from coperceive.patches.propagate import interpolate_track, propagate_to_agent

scene = read_scene(Path("/data/demo/scenes/demo-junction"), points=False)
patched = apply_patch(scene, load_patch(read_document(Path("review-1.json"))))  # a new Scene
carried = propagate_to_agent(patched.scene, patched.scene.annotations[0], "cav-b")
print(carried.reason or carried.body)  # "no pose: ..." or the box in cav-b's body frame
print([row_digest(box) for box in scene.annotations if box.track_id is None][:3])  # `row` keys
```

`coperceive.patches.files` holds what the commands and the server use: `patch_location(scenes, scene_id, patch_id, patches=None)` gives the path of a patch file and creates nothing (`patch_folder` the folder), `create_patch(scenes, scene, patch_id, patches=None)` writes a new, empty patch, `read_patch_file` and `list_patches` read them, `append_entry(scenes, scene, patch_id, entry, expected_entries=...)` appends one entry with the rules of [the app's server](#in-the-apps-server), `append_step(scenes, scene, patch_id, edits, expected_entries=...)` several edits as one step, and `write_patched_copy(scene_folder, patch, out)` writes a corrected copy. Each raises `PatchError` with the reason and what to do: `PatchConflict` when a patch exists, changed meanwhile or is being written, `PatchMissing` when there is no such patch.

`coperceive.patches.export` has `check_labels(scene_folder, patch, raw_root, out, patch_sha256=..., params=...)`, which gives the result an export with `leave_out` would have and writes nothing, and `export_labels(scene_folder, patch, raw_root, out, patch_sha256=..., params=..., leave_out=False)`, which does what `coperceive patches export` does and returns the manifest's content; `coperceive.patches.label_formats.LABEL_FORMATS` is the table above.

`patched.keyframes` lists the keyframes in effect; `interpolate_track(scene, first, second)` returns the boxes between two of them. `apply_patch_with_keys(scene, patch)` also returns the key of each box of the result, and `next_targets(patch.history)` the edits an undo and a redo would act on.

`coperceive.patches.plan` holds what the viewer's copy and fill use: `copy_plan(patched, keys, agent_id, time_us, key)` and `fill_plan(patched, keys, agent_id, track_id, start_us, end_us)` give a `Plan` whose `places` each hold the box that would be added or the reason why none can be, and `plan_edits(plan)` the `add` edits to give to `append_step`.

`coperceive.patches.queue` holds the review queue: `review_queue(analyse(scene, patch, DisagreementThresholds(), adapter), patch)` gives its entries, and `queue_document` the JSON of the command and the route. `folder_queue(scenes, folder, limits, patch_id=...)` does this for one folder; `coperceive patches queue` and the viewer's list of scenes both use it, the latter through `coperceive.patches.library`.

`coperceive.patches.suggest` does the same for a run: `suggest(patched, keys, patch, scene, predictions_root, Ask(run_id, agent_id, source, time_us))` gives `Suggestions`, and `suggestion_edits(found, [(row, track_id)], boxes_sha256=found.boxes_sha256)` the edits of the accepted rows for `append_step`.

## More detail

- [`annotation-patch.schema.json`](../spec/annotation-patch.schema.json)
- [CLI reference](../reference/cli.md)
