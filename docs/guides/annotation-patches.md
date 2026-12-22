# Annotation patches

An annotation patch is a JSON file of edits to the 3D boxes of one prepared scene: move, turn, resize or re-class a box, add one, delete one, or mark a keyframe. The scene and the raw dataset are never changed. Coperceive reads the scene, applies the patch in memory and works with the result.

This page covers the file, the `coperceive patches check` command and the Python functions. Evaluation does not read patches: scores are computed against the scene's own boxes.

## Where a patch lives

Beside the scene folders, never inside one:

```text
scenes/
  demo-junction/                 the prepared scene (not touched)
  annotation-patches/
    demo-junction/
      review-1.json              one patch; a scene can have several
```

Preparing a scene again can delete and rewrite its folder, so a patch kept inside it would be lost. The `annotation-patches` folder is not listed as a scene. A scene that is itself named `annotation-patches` cannot have patches: theirs would lie inside its own folder.

## Start a patch and check it

The command line checks a patch; it does not create one. Start a patch from Python. After `coperceive demo create /data/demo`:

```python
import json
from pathlib import Path
from coperceive import read_scene
from coperceive.patches.format import new_patch

scenes = Path("/data/demo/scenes")
scene = read_scene(scenes / "demo-junction", points=False)
path = scenes / "annotation-patches" / scene.scene_id / "review-1.json"
path.parent.mkdir(parents=True, exist_ok=True)
with path.open("x", encoding="utf-8") as handle:  # "x": never overwrite a patch
    json.dump(new_patch(scene, "review-1"), handle, indent=2)
```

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

`check` lists every problem of the file with its place (`$.log[2].frame: ...`). With `--scenes` it also applies the patch to the scene in memory and prints how many boxes were edited, added and deleted; nothing is written. `--history` prints each log entry: here `e1` and `e2` applied, `e3` undone, and `e4` as the undo of `e3`. The exit code is 1 when the file or an edit is refused.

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
| `add` | `frame`, `track_id` (a string or `null`), `category`, `center`, `rotation`, `size_lwh` | Adds a box for that agent and time, stored in `frame`, without a visibility value. In the body frame the agent needs a pose sample at exactly that time. |
| `delete` | `box` | Removes the box. |
| `keyframe` | `box` | Marks a box that has a track id as an anchor for interpolation. Changes nothing. |

`frame` says how `center` and `rotation` are given: `"body"` is the body frame of `agent_id` at `time_us` (x forward, y left, z up), `"world"` is the scene's world frame. When that is the frame the box is stored in, the numbers are stored as written. Otherwise they are converted with the agent's pose at exactly that time, and the edit is refused when the agent has no pose sample there. Yaw 90° about z is `[0.7071067811865476, 0, 0, 0.7071067811865476]`.

`box` names the box with exactly one key:

- `{"track_id": "car-1"}`: the box of that agent and time with this track id.
- `{"row": "<64 hex digits>"}`: the box whose row in the scene's table has this row digest (above), for a box without a track id. The digest stays the box's name after edits changed it.
- `{"added_by": "e7"}`: the box that the `add` edit `e7` created.

A key that fits no box, or more than one, stops the patch at that edit: `edit e1 (delete) cannot be applied: 2 boxes of agent cav-a at 1000000 us have track id 'car-1', so the key is ambiguous. Nothing was guessed. Name one box by its row digest: ...`. Boxes whose rows are identical in every value cannot be named by any key and cannot be edited by a patch. The track id, agent and time of a box cannot be edited; delete the box and add another.

No path, host name or account name belongs in a patch: it is kept beside a dataset and shared with it. A string is refused, in a note too, when it holds an absolute path (also inside quotes, backticks or brackets), a link, `name@host`, a host name that ends in a common domain such as `.org` or `.edu`, or an IPv4 network address. Text such as `left/right`, `N/A`, `km/h` or `1/2` is fine; a slash right after a symbol is taken for a path, so write `deg/s`, not `°/s`. The rule is a net, not a guarantee: it cannot recognise a bare machine or account name, a host under another domain, an IPv6 address, a relative path, or a path written right after a letter or digit, so read a patch before you share it.

## Undo, redo and history

The log only grows. `{"id": "...", "entry": "undo"}` takes the most recent edit in effect out of effect; `{"entry": "redo"}` puts the most recently undone edit back. A new edit after an undo ends the chance to redo, and the undone edit stays in the file as history. An undo or a redo with nothing to act on makes the file invalid. Only the edits in effect are applied, in log order.

## Propagation

Two functions carry a box somewhere else. They compute boxes; they do not write them into a patch or a scene.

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

`patched.keyframes` lists the keyframes in effect; `interpolate_track(scene, first, second)` returns the boxes between two of them.

## More detail

- [`annotation-patch.schema.json`](../spec/annotation-patch.schema.json)
- [CLI reference](../reference/cli.md)
