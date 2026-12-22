# v0.2 B4: assisted cross-agent annotation

Written on 2026-12-22 against `release/v0.2.0` at `d5ea9b5`. B4 lands in about seven parts. This note is kept up to date by each part;
part 1 (the data model and the geometry, no UI and no HTTP route) is described in full, the later parts as a plan.

## 1. What existed on the base

- Ground truth is `annotations.parquet` inside the scene folder (`coperceive/store.py`, `ANNOTATION_SCHEMA`), read into `Annotation`
  (`coperceive/model.py`): agent, time, nullable track id, class, centre, size, quaternion, nullable visibility, frame `body` or `world`.
  **There is no row id**, and no rule that `(agent_id, time_us, track_id)` is unique.
- Poses are `world_from_body` samples per agent; `SE3.from_rpy_deg` builds `Rz(yaw) @ Ry(pitch) @ Rx(roll)` (`coperceive/se3.py`). Left-handed
  sources are reflected once at ingest (ADR 0012), so everything in a prepared scene is right-handed, in metres.
- Time lookups (`coperceive/query.py`), interpolated pose lookup (`coperceive/transform.py`), same-time pairing of two agents' boxes
  (`coperceive/assoc.py`) and the shared-id table rule (`coperceive/diagnostics.py`, `shared_objects`; the writer refuses a scene whose
  `objects` table is not exactly that rule's result).
- Nothing for editing: no patch format, no edit mode, no undo stack, no keyframes, and no writer for any dataset's own format. Preparing
  a scene again deletes its folder first when the scene is incomplete or its adapter changed (`coperceive/adapters/ingest.py`, `ingest_one`),
  and the viewer lists as scenes only folders that hold `manifest.json` (`coperceive/viewdata.py`, `scene_directories`).

## 2. Decisions that hold for every part

- **Where a patch lives.** In a folder beside the scene folders, `<scenes root>/annotation-patches/<scene_id>/<patch_id>.json`. Never
  inside a scene folder (preparing the scene again can delete it) and never in a raw dataset. A patch never changes the scene it
  belongs to; a corrected dataset is always a copy written somewhere else.
- **Evaluation stays unpatched in v0.2.** Scores are computed against the scene's own boxes unless a later part says otherwise.
- **Per-agent lists stay per agent.** ADR 0012 says that at ingest each agent's box list is stored once and nothing is copied between
  agents. Propagation does create a box for agent B from agent A's box, but only as an explicit edit in a patch, never at ingest and
  never in the prepared scene. An export of a patched scene can therefore hold propagated boxes; the patch says which.
- **Nothing is derived when a patch is applied.** Every changed box is named by an edit in the file. A keyframe is a mark; the boxes
  between two keyframes become part of the scene only when a later part appends them as edits.

## 3. Box identity

An edit carries the agent and the sample time of its box, and one of three keys:

| Key | Names | When it fails |
| --- | --- | --- |
| `{"track_id": "42"}` | the live box of that agent and time with this track id | no such box; or several (ambiguous) |
| `{"row": "<sha256>"}` | the box whose row in the scene's table has this digest, whatever edits changed it since | no such row at that agent and time; or identical rows |
| `{"added_by": "<edit id>"}` | the box that an earlier `add` edit created | that edit is undone, or the box was deleted |

- The row digest is the sha256 of the compact JSON array of the sixteen stored values, floats written with `float.hex` so that no bit is
  lost. It exists for boxes without a track id (the scene format allows them) and for a track id that two boxes of one sample share.
- **Ambiguity is an error, never a guess.** Applying stops at that edit, names it, and for an ambiguous track id lists the row digests
  that name exactly one of the candidates, so that the edit can be rewritten. Identical rows cannot be told apart by any key and cannot
  be edited, whichever key named them; the message says so instead of offering a digest that would fail again.
- An `add` whose track id a live box of that agent and time already carries is refused, so a patch cannot create an ambiguity.
- The track id, the agent and the time of a box cannot be edited: they are its identity. Delete and add instead.
- "Live" means not deleted by an earlier edit in effect. Whether real datasets repeat `(agent, time, track id)` is counted in the real
  verification of this part.

## 4. The patch file

One JSON object, `format` `coperceive-annotation-patch`, `format_version` 1; schema `docs/spec/annotation-patch.schema.json`, user page
`docs/guides/annotation-patches.md` (it gives the exact text a row digest is the sha256 of, with a worked row). Objects are closed: an
unknown key is refused.

- **Versioning.** A reader accepts version 1 only and refuses a newer file with a message. Until the first release that ships patches,
  a later part may add an optional key or an entry kind under version 1 (schema, checker and this note change in that pull request);
  after that release any new key, entry kind or operation raises `format_version`, and the reader keeps reading the older versions.
- `patch_id`: the file name without `.json`. `scene.scene_id`, `scene.annotation_count` and `scene.annotations_sha256` tie the patch to one
  state of one scene. The fingerprint is the sha256 over the sorted row digests, so it covers every stored value of every box and does not
  depend on row order or on how the Parquet file was written (the hash of the file, the alternative, does). A patch whose fingerprint
  differs from the scene's is refused with a message that gives both.
- `log`: an ordered list of entries. An edit has `id`, `entry: "edit"`, `op`, `agent_id`, `time_us`, the box key, the values of its
  operation and an optional `note` (up to 500 characters, written by the author). `undo` and `redo` entries have an `id` and an optional note.
- **No paths, hosts or account names.** There is no field for an author, a machine or a file, and every string is refused when it holds
  an absolute path (a `/`, `~/`, `~name/` or drive letter that no letter or digit precedes, so also inside quotes, backticks and brackets,
  or a `\\` share), a URL, an `account@host`, a host name under one of ten common top-level domains, or an IPv4 address. The rule is the
  same on every machine: it does not look up the current user. What it cannot see is listed under Risks.
- A rotation is a unit quaternion `[qw, qx, qy, qz]`, the scene's own form, so a value copied from a box and written back is unchanged.
  Euler angles (the alternative) are easier to type and lose bits; the viewer's edit mode shows degrees and converts. Lengths are metres,
  times are integer microseconds.

## 5. Operations

`set_center`, `set_rotation`, `set_size`, `set_class`, `add`, `delete` and `keyframe`; the guide has the table of their fields. An `add` makes
a box without a visibility value, stored in the frame given (the table has a frame per row, so it may differ from the agent's other
boxes; exporters decide per format). An `add` in the body frame is refused when the agent has no pose sample at exactly that time:
nothing in the library could place such a box. A `keyframe` marks a box that has a track id and changes nothing. A mark is removed only
by undo, which is last in, first out; an operation that unmarks an older keyframe is planned with part 4, under the versioning rule.

`frame` says how `center` and `rotation` are given: `body` is the body frame of `agent_id` at `time_us`, `world` the scene's world frame. When
it is the frame the box is stored in, the numbers are stored as given. Otherwise they are converted with that agent's pose at exactly that time
(`c_W = R c + t`, `Q_W = R Q`, and the inverse); without a pose sample at that time the edit is refused. After the edits the shared-id table is
computed again from the new boxes, because a class change, an add or a delete can make an id shared or not.

## 6. Undo, redo and history

The log is **append-only**, and undo and redo are entries. Replaying it from the start:

1. an edit goes into effect and empties the list of undone edits;
2. `undo` takes the most recent edit in effect out of effect and puts it on that list;
3. `redo` takes the most recently undone edit from the list and puts it back into effect.

An undo with no edit in effect, or a redo with nothing on the list, makes the file invalid. So after `e1, e2, undo, redo` both edits are in
effect; after `e1, undo, redo, undo` none is; after `e1, e2, undo, e3` the edits `e1, e3` are in effect, a following `redo` is invalid, and
`e2` stays in the file as history.

The alternative, a list of edits with a cursor, was not chosen: moving a cursor rewrites the file, and a new edit after an undo has to drop
the edits behind the cursor, which loses the history the item asks for. With a log the only change a later route makes is "append one
entry", and the per-edit history is the file itself: each edit marked applied or undone, each undo and redo with the edit it acted on
(`Patch.history`, printed by `coperceive patches check --history`). A history row holds the entry's id, kind, operation, state and
target only. The history list of part 3 also shows agent, time and note, for undone edits too (they are not in `Patch.edits`), so
part 2's history route serves each raw log entry joined with its row's `state` and `target`.

## 7. Applying a patch

`apply_patch(scene, patch)` takes a `Scene` in memory and returns a new one with counts (edited, added, deleted) and the keyframes in effect.
It reads no file, changes neither argument, and the same inputs always give the same result. Boxes keep the order of the scene's table;
added boxes follow in log order. It refuses a patch of another scene or another fingerprint, and stops at the first edit in effect that
cannot be applied with `edit <id> (<op>) cannot be applied: <what happened>. <what to do>`.

## 8. Propagation

Pure functions in `coperceive/patches/propagate.py`. Right-handed frames, metres, a pose is `world_from_body` with `p_W = R p + t`, and
`R = Rz(yaw) @ Ry(pitch) @ Rx(roll)` wherever angles appear (ADR 0012, the geometry conventions page, the scene format).

**Across agents at one sample.** For a box of agent A with centre `c_A` and rotation `Q_A` in A's body frame, and the poses `(R_A, t_A)`,
`(R_B, t_B)` at that sample:

```text
c_W = R_A c_A + t_A        Q_W = R_A Q_A
c_B = R_B^T (c_W - t_B)    Q_B = R_B^T Q_W
```

The size, the class and the track id are kept; the visibility is dropped, because agent B did not record one. When A (for a body-frame
box) or B has no pose sample at exactly the box's time the result is "no pose", with the agent named. The caller may ask for B's nearest
sample within a tolerance in microseconds (default 0; a tie keeps the earlier sample); the result is then stamped with that sample's time.
Poses are never interpolated here: an interpolated pose would put a made-up number into ground truth.

**Along a track.** For two keyframes of one agent's track at `t0 < t1`, and each pose time `t` of that agent with `t0 < t < t1`, with
`u = (t - t0) / (t1 - t0)`:

- centre, in the **world** frame: `c(t) = c0 + u (c1 - c0)`. Interpolating body-frame centres would bend the path with the agent's own motion.
- size: `s(t) = s0 + u (s1 - s0)`.
- yaw of the world rotation, in degrees: `a(t) = a0 + u d`, where `d = a1 - a0` wrapped into (-180, 180], the shorter arc. **Tie:** a
  difference of half a turn is taken as +180, so the yaw increases (counter-clockwise seen from above). Angles are read back from
  quaternions, where yaw 90 and yaw -90 differ by 180 give or take a rounding step, so a wrapped difference within 1e-9 degrees of 180
  counts as the tie; rounding never picks the direction.
- roll: the same rule as yaw. Pitch, which lies in [-90, 90]: linear, `p(t) = p0 + u (p1 - p0)`, never wrapped (from 90 to -90 it passes
  0; a wrap would turn the box onto its roof at the midpoint). Options were to hold both from the earlier keyframe (a jump at the later
  one), to slerp the whole rotation (then "yaw along the shorter arc" and its tie rule have no separate meaning), or this. Chosen because
  the box meets both keyframes, a level box stays level, and each angle has a definition a test can state. At a pitch of exactly 90
  degrees up or down roll and yaw turn about one axis; the decomposition then reports roll 0.
- class, track id and frame are the first keyframe's; the visibility is absent. A body-frame result is converted back with the pose at `t`.

Nothing is produced at or outside the keyframes, and only boxes marked by a `keyframe` edit in effect anchor anything (`PatchedScene.keyframes`).
`interpolate_track` fills the agent's own pose times, so an agent with few pose samples (a fixed mast with a first and a last stamp) gets
nothing in between; there the caller gives the times, for example another agent's sample times, to `interpolate_world`.

## 9. Parts

| Part | Content | Needs from part 1 |
| --- | --- | --- |
| 1 (this) | format, schema, checker, undo and redo log, `apply_patch`, propagation functions, `coperceive patches check`, guide | |
| 2 | the patch writer, used by `coperceive patches new` and by the route that creates a patch: one function gives `<scenes>/annotation-patches/<scene_id>/<patch_id>.json`, the file is created exclusively and never overwritten, and a link in place of `annotation-patches` or of the scene's folder in it, a scene that is itself named `annotation-patches` and an id the checker refuses are each refused with a message that names the place or the id and says what to do; a `--patches` override for the folder, needed where the scenes root is read-only or is a cache mirror of a cluster dataset viewed over SSH (a patch kept in a cache is lost with it); the prepared-scene copy (`patches apply --out`, through `write_scene`, refusing the scene folder, anything inside it and a non-empty folder); routes: list patches, append an entry, undo, redo, history, the patched frame (POST only for changes) | `new_patch`, `load_patch`, `apply_patch`, `PATCHES_DIR`; the frame document carries each box's key (`row_digest`) |
| 3 | the viewer's edit mode behind a setting that is off: numeric fields, add, delete, undo and redo buttons, the history list | the operations and `frame`; `Patch.history` |
| 4 | propagation in the UI: "copy to the other agents", "fill between keyframes" | `propagate_to_agent`, `interpolate_track`, `PatchedScene.keyframes`; it appends the results as ordinary edits, decides whether one action is one undo step (an optional grouping key) and adds the operation that unmarks a keyframe |
| 5 | model predictions as editable suggestions | `add`; an optional provenance key |
| 6 | the review queue: it reads the agent-disagreement report, orders scenes by its scene score and samples by its per-sample scores, and turns a disagreement record into a box key by the record's agent, time and track id, or by `row_digest` for a box without one | `row_digest`, `BoxKey`; a "reviewed" mark as a new entry kind |
| 7 | exporters per dataset format, with a "what the format can represent" table; turns the setting on | `PatchedScene.scene` |

The prepared-scene copy and the command that starts a patch (with the code that decides where a patch file is written) were planned for
part 1 and moved to part 2 to keep this part within the size limit for one pull request, so this part writes no file at all. Until then
a patch is started from Python (`new_patch`; the guide shows how), a patched scene exists in memory only (`apply_patch`), and
`coperceive patches check --scenes` applies a patch without writing anything.

## 10. Risks

- **Identity.** Keys rest on fields that datasets fill differently. An untracked box can only be named by its digest, which changes with
  any change of its row, so a patch does not survive a re-prepare that changes numbers. That is intended (the fingerprint refuses it);
  carrying a patch over to a changed scene is not planned.
- **Ids across agents.** A carried box keeps its track id, which is right only where ids are scene-wide. The geometry conventions page
  says V2V4Real keys are per file and DAIR-V2X-C ids are list positions that restart every frame: there a carried box needs its id cleared,
  and a "track" over time is not an object. Parts 4 and 7 state this per dataset.
- **Text rule.** It is a net, not a guarantee. It cannot see a bare host label or account name without `@` (`node17`, `alice`), a host
  under a top-level domain outside its list, an IPv6 address, a relative path (`labels/fix.json`), an absolute path right after a letter or
  digit of any script (it reads as a relative one) or one whose slash no letter, digit, `_` or `.` follows: a patch still has to be read before
  it is shared. It also refuses harmless text: "see fig.de" as a host name, a four-part version number as an address, `5 °/s` as a path.
- **The fingerprint covers the annotation table only.** A value given in the other frame, a body-frame box and every propagation also
  depend on the pose table. A scene prepared again with the same boxes and other poses still accepts the patch, and its stored numbers
  then mean other places in the world. A pose fingerprint in `scene` is a candidate for the part that first writes patches from the app.
- **Linear interpolation** is a labelling aid, not a motion model. **Cost:** applying hashes every box of the scene once.
- **Poses that are not exactly rigid.** `SE3.inverse` is the conjugate, so a pose quaternion whose norm is not 1 scales a round trip between
  agents. Whether any prepared dataset has such poses is measured in the real verification of this part.
- **Formats.** A dataset format may be unable to hold an edit (one shared list cannot hold a per-agent box). Part 7 states this per format;
  only "reading the exported files gives the patched boxes" can be promised, never byte equality with the original files.
- **Desktop shortcuts.** The native Edit menu already owns the platform's undo and redo keys; part 3 keeps visible buttons as the sure path.
