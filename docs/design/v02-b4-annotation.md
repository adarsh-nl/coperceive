# v0.2 B4: assisted cross-agent annotation

Written on 2026-12-22 against `release/v0.2.0` at `d5ea9b5`; section 11 added on 2026-12-24 at `b874536`, section 12 on 2026-12-25 at `b1abe78`, section 13 on 2026-12-26 at `8322ead`, section 14 on 2026-12-26 at `5784e6e`,
sections 15 and 16 on 2026-12-27 at `f731df1`, section 17 on 2026-12-28 at `399defe`, sections 18 and 19 on 2026-12-28 at `f67f0b5`. B4 lands in about eight parts. This note is kept up to date by each part;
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
  between two keyframes become part of the scene only when they are appended as edits (section 14).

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
  operation, an optional `note` (up to 500 characters, written by the author) and an optional `group` (section 14). An `add` may carry
  `prediction` (section 16). A `review` (section 17) marks an entry of the review queue. `undo` and `redo` entries have an `id` and an
  optional note.
- **No paths, hosts or account names.** There is no field for an author, a machine or a file, and every string is refused when it holds
  an absolute path (a `/`, `~/`, `~name/` or drive letter that no letter or digit precedes, so also inside quotes, backticks and brackets,
  or a `\\` share), a URL, an `account@host`, a host name under one of ten common top-level domains, or an IPv4 address. The rule is the
  same on every machine: it does not look up the current user. What it cannot see is listed under Risks.
- A rotation is a unit quaternion `[qw, qx, qy, qz]`, the scene's own form, so a value copied from a box and written back is unchanged.
  Euler angles (the alternative) are easier to type and lose bits; the viewer's edit mode shows degrees and converts. Lengths are metres,
  times are integer microseconds.

## 5. Operations

`set_center`, `set_rotation`, `set_size`, `set_class`, `add`, `delete`, `keyframe` and `clear_keyframe`; the guide has the table of their fields. An `add` makes
a box without a visibility value, stored in the frame given (the table has a frame per row, so it may differ from the agent's other
boxes; exporters decide per format). An `add` in the body frame is refused when the agent has no pose sample at exactly that time:
nothing in the library could place such a box. A `keyframe` marks a box that has a track id and changes nothing. A mark is removed
by undo, which is last in, first out, or by `clear_keyframe` (part 4), which unmarks any box that is marked at that point of the log.

`frame` says how `center` and `rotation` are given: `body` is the body frame of `agent_id` at `time_us`, `world` the scene's world frame. When
it is the frame the box is stored in, the numbers are stored as given. Otherwise they are converted with that agent's pose at exactly that time
(`c_W = R c + t`, `Q_W = R Q`, and the inverse); without a pose sample at that time the edit is refused. After the edits the shared-id table is
computed again from the new boxes, because a class change, an add or a delete can make an id shared or not.

## 6. Undo, redo and history

The log is **append-only**, and undo and redo are entries. Replaying it from the start:

(For "edit" read "step" where edits carry a `group`, section 14. A `review`, section 17, is a step like an edit.)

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
| 2a | the patch writer and the prepared-scene copy (section 11): `coperceive patches new`, `coperceive patches apply --out`, `coperceive.patches.files` | `new_patch`, `load_patch`, `apply_patch`, `PATCHES_DIR` |
| 2b (section 12) | routes: list patches, start one (through 2a's writer), append an entry, undo, redo, history, the patched frame (POST only for changes) | 2a's `patch_location` and `create_patch`; the frame document carries each box's key (`row_digest`) |
| 3 (section 13) | the viewer's edit mode behind a setting that is off: numeric fields, add, delete, undo and redo buttons, the history list | 2b's routes and `row_digest`; the operations and `frame` |
| 4 (section 14) | propagation in the UI: "copy to the other agents", "fill between keyframes"; the `group` key that makes several edits one undo step; the `clear_keyframe` operation | `propagate_to_agent`, `interpolate_track`, `PatchedScene.keyframes`, 2b's writer; the results are ordinary `add` edits |
| 5 (section 16) | the boxes a run predicted as suggestions for one agent at one sample; the `prediction` key that says which row of which run an added box came from | `add`, `propagate_to_agent`, 2b's writer, part 4's plan and `append_step`; the results are ordinary `add` edits |
| 6 (section 17) | the review queue of the open scene in the card, the `review` entry kind, `coperceive patches queue` for a scene or a library in scene order | `row_digest`, `BoxKey`; the agent-disagreement analysis; part 4's copy |
| 6b (section 18) | the library's scene order in the viewer: a list of the scenes with their scores and progress, computed one scene at a time, and a way to open one with its patch. Split from 6 to keep one pull request within the size limit | 6's `library_queue`; part 3's card |
| 7a (section 15) | exporters per dataset format with a "what the format can hold" table: `coperceive patches export`, `coperceive.patches.export`, `label_formats` | `apply_patch_with_keys`, `row_digest`; 2a's rule for where a copy may be written |
| 7b (section 19) | an **Export labels…** button in the viewer's Edit boxes card, over 7a's `export_labels` through a route; turns the setting on | 7a; 2b's routes; part 3's card |

The prepared-scene copy and the command that starts a patch (with the code that decides where a patch file is written) were planned for
part 1 and moved to part 2 to keep part 1 within the size limit for one pull request, so part 1 writes no file at all. Part 2 is split in
two for the same reason: 2a writes files (section 11), 2b adds the routes.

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

## 11. Part 2a: patch files and the prepared-scene copy

`coperceive/patches/files.py`; the commands are `coperceive patches new SCENE_ID PATCH_ID --scenes DIR [--patches DIR]` and
`coperceive patches apply PATCH --scenes DIR --out DIR`.

**Where a patch file goes.** `patch_location` gives `<scenes>/annotation-patches/<scene_id>/<patch_id>.json`, or
`<patches>/<scene_id>/<patch_id>.json` with the override, and creates nothing. It refuses, each with a message that names the place or
the id and says what to do:

- a scene id or a patch id that the checker refuses (the same functions as the checker, so a file the writer makes always passes it),
  and a patch id that no file can have on Windows (`CON`, `nul.x`: the rule scene ids already follow);
- a scene named `annotation-patches` in any letter case when the patches are kept in the scenes folder (on a file system that ignores
  case, `Annotation-Patches` is that folder);
- a link in place of `<scenes>/annotation-patches`, and a link in place of the scene's folder in the patches folder (with or without
  the override; through `scene_path`, the rule the scene folders follow);
- a place that is, lies inside or is reached through the folder of the scene or of any other prepared scene of `<scenes>` (a folder
  with `manifest.json`), or the raw dataset that one of their `raw` links leads to (the rule for protected places below).

The folder named with `--patches` may itself be a link: the user named it. Options were to refuse it like the default folder, which
stops a user who keeps patches on another disk through a link of their own, or to follow it. Chosen: follow it, because the reason for
refusing a link in the default place (a link inside a dataset folder that nobody chose leads somewhere unexpected) does not hold for a
folder the user typed.

**Creating it.** `create_patch` writes `new_patch` with the exclusive mode of `open` (`"x"`), so an existing file of that name, also a
link, stops it and stays as it was. When writing fails after the file was created, it removes that file only (the one it created). The
command `patches new` reads the scene without points, checks the ids and the place before it reads anything, and refuses a scene folder
whose manifest records another scene id, because a patch of it could not be found again by its id.

**Protected places.** A patch folder or an `--out` is compared with each protected place (the scene's folder, every other prepared
scene's folder, and the target of each one's `raw` link) in three ways: as written with `..` collapsed, with every link followed, and by
file identity (device and inode) of every existing folder on the way to it, taken both as written, where the system takes `..` after the
links before it, and with links followed. Where a file system reports no file id (an inode number of 0), file identity is not used and the
paths alone are compared. The first two alone missed three spellings that lead into the raw dataset: the link's target
given directly, `--scenes` given through a link with `--out` through the real path below `raw`, and `raw/../..`, which the system
resolves above the link's target while the written form collapses to a folder beside the scene. File identity also finds a path typed in
other letter case on a file system that ignores case. Options for other scenes were to refuse only the patch's own scene (preparing another
scene again deletes a copy or patches kept in it just the same) or every prepared scene of the scenes folder. Chosen: every one, found
by its `manifest.json`.

**The copy.** `write_patched_copy` refuses an `--out` in a protected place or in `<scenes>/annotation-patches` (compared in the same
three ways: a copy written as that folder would be listed as a scene and stop every new patch, and one inside it mixes with
the patches), an `--out` that exists and is not a folder (a dangling link
too), and a folder that is not empty. Then it reads the scene with its points and applies the patch (a patch that cannot be applied
writes nothing). Only then does it claim the folder: it creates it if needed and creates `.COMPLETE.json.tmp` in it exclusively, and
stops if that file exists or anything else appeared in the folder while the scene was read, so two commands never mix their files. It
writes the result with `write_scene`, writes the marker into the claim file and renames it to `COMPLETE.json` last, so the marker is
whole or absent. A failure of the write (`OSError`, or a `ValueError` such as pyarrow's `ArrowInvalid`) gives the "incomplete copy,
delete it" message. Options for the marker were none (the app does not open a scenes folder whose scene has no `COMPLETE.json`), a
copy of the scene's own marker (it would claim to be the adapter's output, and a demo scene's generator mark would carry over), or a
marker of its own. Chosen: its own, `{scene_id, schema_version, generator: "coperceive patches apply", patch: {patch_id,
scene_annotations_sha256, annotations_sha256}}` plus the scene's `adapter` when its marker names one, so that what reads the adapter
(the visibility rules of `seen_by`) treats the copy like the scene. It has no `frames` or `samples` key, so preparing a dataset into a
folder that holds the copy never takes the copy for the adapter's finished scene (it rewrites that scene's folder, as for any unfinished
one).

Image paths are written as recorded. They are relative to the scene's folder (a cluster scene's go through its `raw` link), so the copy
shows no camera images; the command prints how many paths there are. Options were to copy the image files (for a cluster scene that is
the dataset's frames, gigabytes, possibly through the `raw` link), to make a new `raw` link (a link into a dataset from a folder the user
chose), or to drop the image rows (the copy would no longer say which images belong to it). Chosen: keep the rows and say so.

**Not in 2a.** The copy is not checked against later edits of the scene: it is a snapshot. A write failure part way leaves files in
`--out` without `COMPLETE.json` (and the claim file); the message says to delete them. Writing into a temporary folder and renaming it
would need a folder beside `--out`, which may not be writable.

## 12. Part 2b: the routes of the app's server

Routes in `coperceive/app/server.py`, their models and documents in `coperceive/app/patch_views.py`; what they read and write is in
`coperceive.patches.files` (`patch_folder`, `read_patch_file`, `list_patches`, `append_entry`, and 2a's `create_patch`), so the CLI and the
server share one place rule, one checker and one writer.

| Method | Path | |
| --- | --- | --- |
| GET | `/api/scenes/{scene_id}/patches` | the scene's patches, or `available: false` with the reason |
| POST | `/api/scenes/{scene_id}/patches` | `create_patch`; 409 when the file exists |
| GET | `.../patches/{patch_id}/history` | each raw log entry with its row's `state` and `target` (section 6), `undo_target`, `redo_target` |
| POST | `.../patches/{patch_id}/entries`, `.../undo`, `.../redo` | `append_entry` |
| GET | `.../patches/{patch_id}/frame?time_us=` | the frame document of `apply_patch_with_keys`' scene, with a `patch` block |

**Who gives an entry its id.** The server: `e<n>`, `u<n>`, `r<n>`, with `n` the entry's place in the log counted from 1, or the next free
number. Options were the client (two windows could pick the same id, and every client would have to know the id rule) or the server.
Chosen: the server, under the writer's lock, so ids are unique by construction; the answer's last history row tells the client the id it
needs for a later `added_by`.

**Stale clients.** Every append carries `expected_entries`, the log length the client read. A different length is 409 and nothing is
written. Options were last-writer-wins (two windows, or an editor and the app, would silently interleave edits made against different
states) or this compare-and-append. Chosen because an undo appended against a log that changed meanwhile would undo someone else's edit.

**One writer.** `append_entry` creates `<patch id>.json.writing` exclusively before it reads the patch, writes the new text into it,
flushes it to disk and renames it over the patch (`os.replace`); a lock in the process makes requests of one server wait for each other
instead of colliding. Options were an advisory lock (`fcntl` exists on Linux and macOS only, and the desktop app runs on Windows too),
writing in place (a reader could see half a file), or a lock file separate from the temporary file (two files to clean up after a crash).
Chosen: the temporary file is the lock, the pattern of 2a's `.COMPLETE.json.tmp`. Taking it before the read means a second process
can never append on top of an older read. A crash leaves the file; every later change is refused with a message that names it and
says to delete it when no other Coperceive is writing. `create_patch` takes the same file first, writes the new patch into it and links
it to the patch's name (`os.link`, which never replaces a file), so a reader finds no patch or the whole new one and an append in that
moment is a 409, not a refusal of a half-written file; where the file system has no hard links (FAT, some network shares) it writes a file
created exclusively under that name while it holds the writer's file. In the process, reads of a patch file take the same lock as the
writer, because Windows cannot replace a file that is open for reading; a replace that another program blocks is a 409 to try again.

**What is written.** The new document must pass `check_patch` and the patch with the new entry must apply to the scene the server has
open (`apply_patch`), so an entry that the checker or the apply step would refuse never reaches the file. Problems of the new entry are
named without their `$.log[n]` place. The request models close every object, take numbers and text only as sent (a JSON string or
`true` is never turned into a number, a whole number stays whole), and list the operations for the generated types; what they let through
reaches the checker unchanged, and every other rule is the checker's, so the two cannot drift.

**Box keys in the frame document.** Every box of `GET .../frame` gains `row_digest` (section 3). The patched frame names a box by the
digest of its row in the unpatched scene (the `row` key keeps naming it after edits) or by `added_by`; `apply_patch_with_keys` returns
these keys beside `apply_patch`'s result, so `PatchedScene` and its comparisons are unchanged. The patched scene is kept while the cached
scene object and the patch's document stay the same, so playback applies a patch once. The cost of the digest is one sha256 of a short
line per box and frame request; it is not cached (unmeasured, part of the real verification).

**Where the server keeps no patches.** Only `<served folder>/annotation-patches`; the server has no `--patches` option (no setting
change in this part). Refused with the reason: scenes read from a cluster over SSH (the local folder is a cache), an opened result bundle
(read-only), a served folder that is itself a scene (there is no "beside"), a scene folder that is a link (`scene_path`), and every place
`patch_location` refuses, the raw dataset behind a `raw` link included. A patch file that is a link is never read or written.

**Not in 2b.** The viewer's edit mode (part 3); a pose fingerprint in `scene` (section 10, for the part that first writes patches from
the app's UI); a `--patches` folder for the server; caching row digests per scene.

## 13. Part 3: the viewer's edit mode

`web/src/viewer/AnnotationEditPanel.tsx` (the card), `annotationEdit.ts` (fields, request bodies and history lines; pure),
`annotationApi.ts` (the requests), `annotationEditSetting.ts` (the setting) and a frame source in `cache.ts`. No change to the
server, the patch format or the CLI: the card uses 2b's routes only.

**The setting.** `annotation_editing` in the app's state, off by default until part 7b, Settings → Viewer → **Edit boxes (preview)**, shown
and changed in the main window only (the viewer window reads it through its preferences and may not write it, like the
streaming settings). While it is off the viewer shows no card and asks the server nothing about patches. Part 7b turned it on (section 19).
Options were a hidden key (like the experiment builder before its screen) or a row now. Chosen: a row, because this part is the
screen; the row says it is a preview and what is missing.

**One writer.** The browser never writes a patch. Opening a patch reads its history; every change is one `POST` with
`expected_entries` set to the log length of the last history the card holds, and the answer (the new history) replaces it. A 409
leaves the file as it is: the card shows the server's reason, reads the history again, says that it did, and leaves the change
to be made again (it is never repeated by itself: the change was made against a state that no longer exists). A 400 shows the
checker's or the apply step's message. While a request is on its way the action buttons are marked `aria-disabled` and do nothing.

**What the 3D view draws.** While a patch is open the frame cache reads `.../patches/{patch_id}/frame` instead of `.../frame`,
for every frame request of the scene. Its revision is the log length: a new length drops the cached frame documents (point sweeps
stay, a patch does not change them) and the sample on screen is drawn again. A frame request still on its way when the source
changes is not failed: its HTTP request is let go and the sample is asked again of the new source, and only that answer is kept
and returned, so the playback buffer, the pose loader of Pose over time and the speed read-outs neither stop nor see an old
state. The panels that show boxes are therefore the patched ones: the 3D view, the scene card's counts, the Selected card and the
map around the selection follow the drawn frame, and the timeline's box count per sample (the telemetry series) is read again for
every sample after each change. Options for that series were to retry an interrupted sample only (the samples read before the
change would keep the old counts) or to read the scene again; chosen: read again, because it is the only one that is right, at
the cost of one patched-frame request per sample and change, which the server answers from its one cached patched scene.
Everything the server computes from the scene (scores, disagreement, payload sizes) uses the stored boxes. Closing the patch,
turning the setting off or choosing another scene goes back to the scene's own frames.

**Which key.** An edit names a scene's box by its `row` digest and a box the patch added by `added_by`, never by track id.
Options were the track id where it is unique (a readable file) or the digest always. Chosen: the digest, because a track-id key
is resolved against the boxes in effect when the patch is replayed, so undoing an older delete could make a later edit
ambiguous and the undo would be refused. The history list names the box by its key and gives its agent and time. A box whose
row is identical to another's cannot be named by any key: the card says so instead of offering fields. The card keeps its own
selection by that key: a box chosen in its list (or just added) stays the selected one even where two boxes of one agent at one
sample share a track id, and the list names each box by class, track id, agent, place (to 0.1 m) and key, so such boxes read
apart. A box clicked in the 3D view is followed as the view outlines it: `followPick` and the outline now prefer the box at the
picked place in the sample's list while it has the same agent and track id, and only then look the track id up, so the second
of two boxes that share a track id stays picked (for a unique track id nothing changes).

**Which frame.** Centre and rotation are always sent with `frame: "world"`, the frame every box is drawn in, so the fields hold
the numbers on screen; the server converts them for a box stored in the body frame with the agent's pose at that sample. An
added box is stored in the world frame. Options were the box's own frame (the frame document does not say which it is, and the
numbers would not match the view) or the world. Because the file keeps world numbers, a scene prepared again with other poses
keeps an edited box at the same place in the world; the pose fingerprint of section 10 is therefore still not added (it would
change the format for a case that world-frame edits do not have).

**Fields.** Centre x, y, z and size length, width, height in metres with three decimals, yaw in degrees with two, and the class.
The fields of a box are refilled from its drawn values whenever the box or the sample changes. Apply sends one edit per changed
group, in the order centre, size, yaw, class, so each is one undo step; within a changed group the numbers left as shown are sent
with the box's exact values, not the rounded text. A new yaw keeps the box's roll and pitch (`R = Rz(yaw) · Ry(pitch) · Rx(roll)`,
read back from the drawn rotation). The card refuses what the checker would: a number that is not finite or not in decimal
notation, a size of 0 or less, an empty class, a class or track id over 200 characters and a note over 500, counted in characters
(code points) as the checker counts them, not in UTF-16 units; a class of spaces is sent, as the checker accepts it. A note or a
track id of spaces only counts as none (it is not sent), which is a choice of the card, not a refusal. The text rule (paths,
hosts, addresses) stays the server's, whose message is shown, so the two cannot drift. An optional note goes with the next change
and is cleared after it.

**Add and delete.** Add box opens a form at the sample on screen: a copy of the selected box without its track id, or, with
none selected, the first agent's place and heading with the size left empty; a new box is level (roll and pitch 0). Once the
frame that holds it is drawn, the new box is selected. Delete box deletes the selected box and clears the selection. After an
undo or a redo, and after a 409, a selected box without a track id is unselected, because a box put back or taken out moves the
boxes after it in the sample's list and the viewer follows such a box by its place in that list.

**Undo and redo** are buttons, each described by the entry it would act on (`undo_target`, `redo_target`), marked `aria-disabled`
when there is none. There are no keyboard shortcuts for them: the platform's undo keys belong to the native Edit menu and to the text
fields (section 10). **History** lists every log entry in order: what an edit did, with its numbers, the agent and the time, and
`applied` or `undone` written out (an undone edit is also struck through; the word is the signal), each undo and redo with the
edit it acted on, and the note.

**Keyboard and screen readers.** Every control is a native button, field or list; the box list selects a box without the
pointer, and Enter in a field applies. Each field has a label with its unit; a refused field is marked invalid and its problem,
kept outside the label, is its description, so the field's name stays the label alone; the card's message is a live region. Keys
typed into a field never reach the viewer's shortcuts. A button that cannot act during a request, or Undo and Redo with nothing
to act on, is marked `aria-disabled` and does nothing, instead of `disabled`, which would drop the focus to the page. When the
control with focus goes away (a patch opened, started or closed, a box deleted or added, the new-box form opened or cancelled),
focus moves to the box list, the form's first list, **Add a box…** or the card's heading.

**Not in part 3.** Propagation, keyframes and grouping several edits into one undo step (part 4); suggestions from predictions
(part 5); the review queue (part 6); exporters and turning the setting on (part 7). Editing scenes read from a cluster or a
bundle stays refused by the server, which the card shows.

**Risks.** A sample with hundreds of boxes gives a long list; the 3D view's click is the quicker way there. Each change makes the
viewer read every sample of the scene again for the timeline's box counts; on a long scene that is many small requests after each
change (bounded by the scene's sample count; how long it takes on a real long scene is unverified). The fields round to a
millimetre and a hundredth of a degree for display, so a change smaller than that cannot be typed. Every append makes the server
apply the patch again for the next frame request (2b caches one patched scene per document).

## 14. Part 4: copy and fill in the viewer

`coperceive/patches/plan.py` (what a copy or a fill would add; pure), `append_step` in `coperceive/patches/files.py`, the `group` key and
`clear_keyframe` in `format.py` and `apply.py`, four routes, and in the viewer `AnnotationPropagatePanel.tsx` (a section of the Edit boxes
card) with `annotationPropagate.ts` (wording and small choices; pure). The setting is part 3's `annotation_editing`, off until part 7b.

**One implementation.** The browser computes no box. `copy_plan` calls `propagate_to_agent` and `fill_plan` calls `interpolate_track` on the
patched scene, so a box is carried as the patch shows it, not as the dataset stores it. Both give a `Plan`: every place considered (an
agent at a sample) with the box that would be added or the reason why none can be. `plan_edits` turns it into `add` edits.

**Shown first, then written.** `GET .../copies` and `GET .../fills` answer the plan and the log length it holds for; `POST` to the same
path makes the plan again and appends it with that length as `expected_entries`. Options were to send the planned boxes back to be
written (the browser could then write boxes the operation never made), a `write` flag on one `POST` (a read behind `POST`, against 2b's
rule that only changes are `POST`), or this. The log length is compared before the plan is made, so a repeated request is a 409 and not
"the agent already has this box". The card drops a plan as soon as the log has another length, and a copy's plan when another box or
sample is chosen.

**One action, one undo step: the `group` key.** An edit may carry `group`, the id of the first edit of its step. Edits that follow each
other with the same `group` go out of effect and back together; `target`, `undo_target` and `redo_target` name the step by that first
edit. The checker refuses a `group` that is neither the edit's own id nor the group of the entry directly before it, so a step cannot be
split or joined later. Options were one undo entry per box (twenty presses for a fill of twenty samples, and a half-undone fill in
between), an entry kind that holds a list of edits (every reader of the log needs a second shape, and `added_by` an id inside it), or a
free group name (nothing says where a step starts). Chosen: the first edit's id, because it needs no new name space and the undo's
`target` keeps naming an edit. It is optional and under version 1 (section 4: no release has shipped patches yet). A patch without it is
read and written as before, byte for byte, and a step of one edit gets none.

**One write.** `append_step` gives the edits their ids and their group and writes them in one replace of the file, with 2b's lock, checks
and refusals: all of them or none. `append_entry` is the same code with one entry.

**What is never done: replacing a box.** A place that already has a box with the track id gets none, with the text an `add` there would
be refused with (one function gives both). The option was to change the existing box to the computed one, which overwrites labels by the
dozen in one press; whoever wants that deletes the boxes first, and the history then shows it. In a dataset that is labelled at every
sample a fill therefore adds something only where boxes are missing or were deleted.

**Which agents.** The plan lists every other agent; the card has a check box for each that can get a box, all set. An agent that cannot
refuses the whole `POST` if it is asked for. A pose is looked up at exactly the sample: the tolerance that `propagate_to_agent` offers is not
in the card, because the copy would then be stamped with another sample's time than the one on screen.

**Which frame.** A copy is stored in the frame of the box it is copied from (`Propagated.body` or `.world`), a filled box in the frame of its
keyframes. Keyframes in two different frames (a stored box and one added in the viewer) are both placed in the world first, where
`interpolate_track` alone would refuse them. A body-frame copy depends on the poses like every body-frame box: section 10's risk about a
scene prepared again with other poses applies to it.

**Which samples.** A fill lists every sample of the scene strictly between the keyframes, also those where only other agents have a pose
("no pose"), because those are the samples the viewer steps through. Only neighbouring keyframes are a pair. `interpolate_track` has no
limit on the time between two keyframes, and none is added: a number would have no source. The card shows the time between them and says
how the boxes move.

**Track ids per dataset** (the risk of section 10). V2V4Real ids are keys of each vehicle's file and DAIR-V2X-C ids are list positions
(findings V4R-10 and DAIR-15 of the geometry conventions): there the plan drops the id from a copy unless asked to keep it, and says why.
For DAIR-V2X-C a fill's plan says that one id at two samples can be two objects. The dataset is found by the one rule the scene summary
and the disagreement report use (`dataset_of` in `coperceive/seen_by.py`): the adapter that `COMPLETE.json` records when it is a known one,
else the dataset that the scene's world frame alone names. Every other dataset keeps the id. An id-less copy is refused only where the
same agent already has a box with exactly its values; whether another agent already has the object under another id is not detected, and
the card says so before **Add**.

**Class.** `interpolate_track` gives every box the class of the first keyframe. When the later one has another class the plan's note says
which class is used; the fill is not refused, because which of the two is right is the user's decision.

**Which box is a keyframe.** Two boxes of one agent and sample can share a track id, so a `Keyframe` carries the key of its box and the
patched frame gives it (`box`). The card marks and unmarks by that key, and two marks at one time are not offered as a pair.

**In the history** the edits of a step share one line. An undo names the step by its first and last edit.

**CLI.** There is no command that appends an edit (`patches new`, `check` and `apply` only), so there is none for a copy or a fill. `check`
and `apply` read `group` and `clear_keyframe` through the same checker and replay, and `check --history` names an edit's step. A later
command would call `copy_plan`, `fill_plan` and `append_step`.

**Keyboard and focus.** The plan's title takes the focus when it appears; **Add** and **Cancel** give it back to the button that opened the
plan, or to the section's heading when that button is gone, and so does a step to another sample while a copy's plan has it. Whether a place gets a box is written out. The list of places scrolls and is
a stop for Tab itself, because a place without a check box holds nothing that takes the focus. After an append the buttons are
`aria-disabled`, with a line that says why, until the sample is drawn with every entry the card has read: before that a mark would be
appended twice, and a plan would vanish with the redraw. A frame that has more entries than the card has read does not block them: the next
request is then a 409, and the card reads the patch again.

**Not in part 4.** Replacing existing boxes; a pose tolerance; a preview of the new boxes in the 3D view; copying a whole track to another
agent in one action.

## 15. Part 7a: the labels in the dataset's own format

`coperceive/patches/export.py` (reading, matching, refusals, writing, the check, the manifest), `coperceive/patches/label_formats.py` (one
editor per format and the table of what each holds), a `labels` method on the three kinds of adapter, `check_new_folder` in `files.py`, and
`coperceive patches export`. No route and no change in the page: the button came with part 7b (section 19), which also
turned the setting on.

**Which formats.** All seven that have an adapter: OPV2V, V2XSet, V2V4Real, V2X-Real, DAIR-V2X-C, Griffin and the generic format. The four
OpenCOOD-style ones share one editor. An adapter from an entry point or a manifest file has none: its reader can do things (a sensor frame,
a table for all samples) that nobody has written the inverse of, and the command says so and names `patches apply`.

**The raw files are read again, by the same adapter.** The prepared scene does not hold what Coperceive does not read (`speed`, `ass_id`,
`system_error_offset`, further CSV columns), so the original file is the starting point and only the edited boxes in it change. Options were
to write files from the scene alone (every unread field lost), to parse the raw files a second time in the exporter (two readers that can
differ), or a method on the adapter that gives each label file with its boxes. Chosen: the last, `labels(raw_root, scene_id, params,
overlay=None)`, which runs the code `load` runs without images, points and calibration.

**An edit reaches the right box, or nothing is written.** The raw boxes, in the adapter's order, must be the scene's boxes, one by one:
agent, time, id, class, visibility, and geometry within the tolerance. So a raw dataset whose boxes differ, as those of
another split or scene do, is refused. A version that differs only in fields Coperceive does not read is not noticed, and its values are exported. The patched boxes
keep the scene's order and an edit never names one of several identical rows (section 3), so one walk by row digest gives each recorded box its
new state. No box is matched by nearness.

**What is written of a box.** Fields are compared one by one with the scene's box. A field that no edit changed keeps its recorded value and,
in Griffin lines, its text. In the YAML files the exporter edits the tree of nodes, not the parsed values, because some releases hold numpy
values under YAML tags that a parse turns into plain numbers. Byte equality is promised only for a file without an edit, which is copied.
DAIR-V2X-C corners are stretched, turned and moved from the recorded ones: their order stays, and a small tilt that the reader
drops (DAIR-11) is not lost by moving the box.

**Fields that a change makes untrue.** They cannot be computed from the edit, so the choice is to keep, to empty or to refuse. Kept, and
named in the manifest and the output: `speed`, `ass_id` and `obj_type` in the YAML files (the object is the same one), Griffin's visibility
(its column cannot be empty, and a patched scene keeps it too), and further CSV columns. Set to null: DAIR-V2X-C's `3d_location`, `3d_dimensions`,
`rotation`, `2d_box`, `alpha`, `occluded_state` and `truncated_state`, where a label has them and its geometry changed. The release calls its
3D fields not usable (DAIR-9) and Coperceive reads none of them; an old position beside new corners would look right and be wrong, while a
null fails where it is used. A change of class alone does not touch what these fields describe, so it empties nothing and names none of them;
only further CSV columns, whose meaning is the owner's, are then named. An added box gets only what is known: no speed, no visibility, no `ass_id`.

**What cannot be held.** The table is data (`LABEL_FORMATS`), the guide shows it, and a test compares the two and the names with the adapters. An id that the reader would round is refused too.
By default a patch with such a part is refused with every part listed. `--leave-out` exports the rest and lists the parts in the output and
the manifest. On one of the scene's boxes the value that cannot be held stays as recorded and the box's other edits are written; an added
box is left out whole, except that where only its track id cannot be held it is written without it. A tilted box is never flattened. Options for the
default were a warning (dropped edits get overlooked) or refusing without a way on (one propagated box would block a whole scene).

**DAIR-V2X-C has no ids.** Ids are list positions, so deleting a box renumbers those after it. The output always says so. The
order of its corners is an open finding (DAIR-10): the adapter's length runs along corner 0 to 1. A new box is written in that same order,
because the export must read back as what the viewer showed; a tool that takes that edge as the width reads its length and width swapped and
its heading turned by 90 degrees, as it does today the other way round. The world corners themselves are right for both. If the finding is
settled in the adapter, the constant `_RING` in `label_formats.py` changes with it, and the round-trip test fails until it does. It is the only
place: the edges that a resize stretches are looked up in it.

**Round trip and tolerance.** Before the folder gets its name the written files are read by the adapter, as if copied over the raw dataset, and
compared with the patched boxes: 1e-6 m for centre and size, 1e-6 rad for the rotation. The number is an upper bound for double rounding, not a
measured error: a centre as the mean of eight corners at coordinates of a thousand kilometres is good to about 1e-9 m, an angle through a
quaternion and back to about 1e-15 rad (1e-8 where the pitch is near 90 degrees). It is far below what a label is known to. The same number
decides whether a box counts as tilted. The tests make the comparison again without this code, on the corners in the world, after a full `load` of a raw copy.

**Safety.** The raw dataset is only read. `--out` must not exist, not even as a dangling link, and may not lie in, or be reached through,
`--raw`, a folder that a link inside `--raw` leads to on the way to a label file, a prepared scene, the patches folder or the dataset a `raw` link leads to (section 11's comparison). It is stricter than
`patches apply`, which takes an empty folder, because here the finished folder is put in place by one rename: the files are written into
`.<name>.partial` beside it, created exclusively, then checked, then renamed. A failure removes that folder; a crash leaves it under that name,
and the next run says so. Relative names come from the adapter; an absolute one or one with `..` is refused. The manifest holds no absolute path.

**The manifest** `coperceive-label-export.json`: the format and its version, the Coperceive version, dataset, scene id, parameters, the patch's id and the sha256 of its file,
the fingerprint of the boxes it was made for, and per file the boxes kept, changed, added and deleted and the parts left out, the list of those parts, and
the names of the fields kept or emptied.

**Risks.** A changed YAML file loses its comments, its layout and its YAML anchor names, not its values. The whole scene's label files are read twice and
parsed; how long a long scene takes is in the pull request's measurements. Whether other tools accept a label without `speed` or the fields
listed above is unverified. A generic scene whose two agents name one box file takes no edit, because the change would reach both, and
neither does a YAML file whose `vehicles` holds a repeated or merged key, because its entries are then not its boxes one by one.

## 16. Part 5: a run's boxes as suggestions

`coperceive/patches/suggest.py` (which predicted boxes can be added, and the edits of the accepted ones; reads the run, writes nothing), the
`prediction` key in `format.py`, two routes, and in the viewer `AnnotationSuggestPanel.tsx` (a section of the Edit boxes card) with
`annotationSuggest.ts` (wording and the form; pure). The setting is part 3's `annotation_editing`, off until part 7b.

**A prediction is not a label until a person accepts it.** As in section 14, `GET .../suggestions` answers a plan, `POST` to the same path
makes it again and appends the accepted rows with `append_step`: one write, one step of undo. The plan lists every box of the asked output
at the sample, the highest score first, each with its place in the world or the reason why it is not offered. Nothing is ticked at first;
**Choose all** ticks only what is listed. There is no action over several samples, because nobody would have looked at those boxes.

**Where the boxes come from.** A run is named by its id, one of the runs the viewer already lists for the scene. No path is taken.
**What ties a run to the scene.** `run.json` records neither a fingerprint of the scenes nor a dataset name, so a run made on another version
of the scene cannot be recognised as such. Options were to refuse every run (nothing could be suggested), to add a fingerprint to the
predictions format (no existing run has one), or to check what can be checked and say the rest. Chosen: the last. Every row the run has for
the scene passes the checks of an import (`validate_boxes`: agent, source, and a time that is exactly a pose sample of the agent). One row
that fails refuses the whole run, with its number; the run may be of another version, or its files damaged. Every plan says that the version
and the dataset are not recorded. A changed pose or box at the same times is not detected: the person compares the boxes with the points.

**Runs with faults or noise are refused.** A run is refused when its recorded perturbation turns something on, or when `eval_noise` is
anything but `none` (the rule by which a leaderboard entry is refused). Converting was the option. It is not possible: with noisy poses the
boxes come from sweeps placed wrongly, the file does not say which pose each box was computed from, and with a delay the object has moved.
A run that records nothing about faults (an import) is allowed, and the plan says so. Provenance that cannot be read is refused.

**Which are offered.** The minimum score is the person's; there is no default, because score scales differ between models, and the run's own
note on its scores is shown. A class can be chosen. A box is taken to have a label already when its BEV IoU with a box that the agent has in
the *patched* scene is at the limit or above, by the evaluation's `bev_iou` and with its comparison (equal counts). The limit is the
evaluation's display threshold unless another is given, and the list's summary shows it. All classes count: a car on a labelled truck is a
wrong class, not a missing box. A filtered box stays in the answer with its reason. Raising the limit is the way to be offered an overlapping
one. A row whose box was accepted for the agent and is still in the scene is not offered again, also after that box was moved.

**Two predictions of one object.** A run can leave a car and a truck on one place, or many boxes. So the plan also compares the offered boxes
with each other, best score first, by the same function and limit. The later one names the row it overlaps and **Choose all** leaves it out.
It is not hidden, because two objects can stand closer than the limit: the person decides.

**For which agent.** A row's `agent_id` is the agent whose output it is, and a cooperative run gives one list, usually the ego's
(`docs/spec/predictions.md`). So a box is suggested for that agent. For another agent it is what `propagate_to_agent` gives, stored in the
frame of the row as a copy is, with that function's reason where the agent has no pose; the plan says that the agent may not see the
object. For its own agent the edit holds the row's numbers in the row's frame, bit for bit.

The output's own agent may not see the object either: a `fused` output is scored against the connected agents' labels too
(`docs/eval-spec.md` A.4), so a box can be right there and a wrong label for the ego in a dataset labelled per agent. Refusing such outputs
would leave out the boxes this part is for. So the plan warns, for a `fused` source and for any source when the scene has several agents
(source names are free text), and a suggestion names the label another agent has at the same place and exact time, by the same limit.

**Track ids and classes.** An accepted box has no track id unless the person types one: a run's ids are the tracker's own numbers and would
join the box to a track it does not belong to. An id the agent already uses at the sample refuses the step, as any `add`. A class is kept as
predicted. One that no box of the prepared scene has is marked so and never mapped; the Class field changes it afterwards.

**Provenance: `prediction`.** A closed object on an `add`: `run_id`, `model`, `agent_id`, `source`, `boxes_sha256`, `row`, `score`. The row number
alone is not enough, because a run can be written again; with the digest of `boxes.parquet` the row stays checkable. The file is read once,
so the digest is that of the rows shown, and a `POST` for another digest is refused. Free text in `note` was the option; a program cannot
read it back. It is optional, under version 1 (section 4). Every text passes the text rule of section 4. A run whose id, source or agent
name fails it is refused, since it could not be named; a model text that fails it (often a checkpoint path) is stored as `null`, and the plan
says so. The checker checks the shape, not that the run exists: a patch is shared without its runs. The ordinary `entries` route does not
take the key. Later edits leave it on the `add`; a copy of the box does not get it, and neither does a corrected copy of the scene, whose
table has no column for it.

**In the dataset's own format** (section 15) an accepted box is written like any added box: no label format has a field for `prediction`. The
export's manifest names the patch and its digest, and the patch says which boxes came from a run.

**CLI.** No command, for the reason of section 14: none appends an edit. `patches check --history` names the run, the row and the score.

**Hostile files.** A run can come from anywhere. The readers of the evaluation refuse wrong types, NaN, sizes of 0 or less and a quaternion
that is not of unit length, however large, with the row's number. A box whose finite numbers overflow in the world frame is listed with that
reason, and an overlap that is no number counts as none, so no NaN reaches the answer. A `run.json` nested too deeply is a refusal, and so
are more than 1,000 boxes of one output at one sample: they are compared pair by pair, and the time grows with the square of their number.

**Keyboard and focus** follow section 14. The offered boxes and the others are two lists, each a stop for Tab. An answer that arrives after a
field was changed is dropped, because it belongs to another question.

**Not in part 5.** Drawing the suggestions in the 3D view. It draws the boxes of an evaluated run chosen in the Predictions card, so the form
starts with that run, and the card says whether a run's boxes can be seen there or only once added. Also not: replacing a box by a
prediction; accepting over several samples; a scene fingerprint in `run.json`.

## 17. Part 6: the review queue

**The queue is the agent-disagreement analysis, ordered.** `coperceive/patches/queue.py` calls `scene_disagreement` and adds no score of its
own: scenes by their score, samples by theirs, both highest first, the records of a sample in the analysis' order. Equal scores go by folder
name and by time. Records with score 0 stay in the queue, at its end: on a dataset without an observer field every `presence` record scores
0, and an object one agent lacks could not be reached otherwise. The route and the command print one document, `queue_document`'s.

**Which state.** The scene with the open patch applied, because a person has to see that an edit solved an entry. The labels as stored are
analysed too: a record that is in them and not in the patched scene is listed apart, with the score it had. It is `resolved` only when the
edits left no new entry in its place. Otherwise it is `replaced`, names those entries and is not counted as resolved: moving one box of a
class pair away breaks the pair, and the two agents now disagree about each box alone. An entry took its place when the stored scene did
not have it, it is between the same two agents at the same time (for a `timing` entry also at the other label time), and it is about one
of its boxes; a `timing` entry names no box and is about everything at that time. An entry about the same boxes that was there before is
a disagreement of its own and does not count. With an empty patch the queue is exactly the analysis of the scene. Ordering by the stored labels, the alternative, would keep places still while working
but would show solved samples first and have no place for a disagreement that an edit made.

**A written report is not reused.** A report of `coperceive disagreement` names a scene by folder and records no fingerprint of its boxes or
poses, so nothing shows that it belongs to the scene as it is now, and no report describes the scene with a patch. The queue is always
computed. The app keeps one analysis, for the scene, the edits in effect and the thresholds; marking entries reads it again and compares
nothing. The routes run in the server's thread pool, one scene per request, and nothing is asked for before **Show the queue**.

**Marks: the entry kind `review`.** Section 4 allows a new entry kind under version 1 until the first release that ships patches. A Coperceive
from before this part refuses such a file (`must be an object whose entry is edit, undo or redo`) and reads no part of it. A review is a
step for undo and redo. It is not an edit: `Patch.edits` and the patched scene do not know it. `reviewed: false` takes a mark back at any
later time, which undo, last in first out, cannot; the last review of an entry counts.

- **Key** (`ReviewKey`): kind, time, agent A, agent B and the boxes, each by `row` or `added_by`. A track id is refused here: an edit may use
  it, but it could name another box later. A pair whose partner changed is another entry. Rows with the same values in every field share
  one digest, so no key tells their records apart: they are one entry with a `count`, and a mark is for all of them. Numbering them
  instead would let a mark move from one box to another when the order of the table changes.
- **What was seen:** the six thresholds, a digest of the boxes' values and a digest of the record. The record's digest covers what depends on
  more than the boxes: the place in the world of every box it names (poses; the record itself prints only agent A's centre, which stays
  when agent B's pose changes; a `presence` entry names one box, so there only the pose of the agent that has it counts), the neighbouring label times, whether the other list holds the object there, and the `count`. It
  leaves out row numbers, the score and `match` (how the pair was found, which an edit elsewhere can change). Numbers are rounded to
  6 decimals first, so that the last bit of a transform on another computer does not end a mark.
- **Stale:** when one of the three differs the entry is back, with the reason `boxes`, `thresholds` or `record` (the last only when it is the only
  one). Not only a scene prepared again gives `record`: where the observer is recorded, copying a box to the other agent at the next sample
  changes what that agent lists there, and the person's words were about the old list. A changed fingerprint of the scene's boxes refuses the whole patch, as before (section 4). A mark whose entry is gone is counted
  as `unused_marks`, which the card and the command say, and holds again if the entry returns unchanged.
- **Writing:** the client sends the entry with the digests it was shown. The server writes the mark only when its own queue holds that entry
  with those digests (409 otherwise) and adds the thresholds itself. The card marks only an entry the person opened or chose in the
  list, not the one that moves up when a marked entry leaves it, so nobody marks what they did not see.

**From an entry to the work.** Opening goes to the sample by the viewer's one way to a place and selects the box by its key in the card. For a
`presence` record that is the box of the agent that has it, and part 4's **Copy to the other agents…** then starts with only the agent that
lacks it ticked; the same box chosen in another way later starts an ordinary copy. Going to another sample, or picking another box,
before the entry's sample is drawn drops the request. An entry at a time without any pose is no sample of the viewer and says so; so does one whose box was deleted.
**Next** goes on from the entry last opened and around the end. J and K do the same in the list. N and P stay the viewer's scene keys.

**Size.** One answer lists 200 entries unless asked for more, at most 1,000, those with a score first; counts always cover the whole queue. The
filters run on the server, so entries left out are reached by kind or by listing the unreviewed only.

**CLI.** `coperceive patches queue` reads. It does not mark, for the reason of section 14: no command appends an entry to a patch.

**Not in part 6.** The scene order in the viewer (part 6b, section 18). A digest of all poses in the patch (section 10): the record's digest notices
only poses that change this entry.

## 18. Part 6b: the scenes to review

**Where.** In the **Edit boxes** card, above the scene's own patches. The toolbar's scene menu, the alternative, also holds scenes that are not
prepared, is shown with the setting off, and knows no patch. The card is only there with the setting on, so the list needs no setting.

**One function for the numbers.** `folder_queue` reads one folder and makes its queue; `library_queue` (the command) and `library_scene` (the
route) both call it, and both take the numbers from `queue_document`. A test compares every row with the command's JSON over a library that
has a patch, a mark, a tie, a scene with one labelling agent and a folder that is no scene.

**One scene per request.** The browser asks for the next scene when it has the answer for the last. So progress and **Stop** need no job on the
server, no request lasts longer than one scene, and results come one by one. A route for the whole library would need a job, a place for
its results and a way to cancel. A lock lets the server analyse one scene of the list at a time, also for two windows. **Stop** does not
interrupt the scene being read: the server finishes it and nobody waits for the answer; a new run waits for it. The route does not use
the server's decoded scene, of which there is one: it would throw out the scene on screen.

**Which patch.** One id for the whole list, as `--patch-id`: the numbers of two patches cannot be ordered against each other. A scene without that
patch is counted as stored and says so. Choosing a patch per scene, such as the newest, would hide which numbers are compared. Opening a scene
opens the patch its row names, with the queue. Without one it opens none: a patch is a file, and only **Start a patch** makes one.
A row that is out of date does not know whether the scene has the patch by now, so the patch is asked for, and the card says so when there is none.

**When a number is out of date.** The rows live in the page and are not saved. Each holds a `basis` of three digests: the size and change time of the
scene's files, the same of the patch file, and the limits. It is taken before the files are read, so a change during the reading shows as
out of date. `review-basis` gives the basis as it is now without reading a table. The page asks for it, scene by scene, when the list is
shown and when the window comes to the front, not on a timer. During a run, or while such a check is on, the question waits and is asked for every
row afterwards, because a row that was already passed can have changed. A change made in the card marks its row at once; after one that was not
confirmed, or refused because the patch had changed, the page asks for the rows again. An old row keeps its number
and place, with "Out of date" at the front of its line, because the narrow card cuts a long line off at its end: removing it would lose the order a person is working through. `images.parquet` is left out,
because choosing other camera images rewrites it and moves no box.

**A scene id that is no folder name.** The folder of a scene's patches is found by the id in the scene's manifest, which anyone can have written.
With a patch id asked for, an id that is not one folder name (`..`, or one with a separator) makes the scene one that cannot be compared, in the
route and in the command, and `review-basis` looks at no file for it. Before, such an id was refused only where the place it led to existed.
Nor does `review-basis` follow a link in place of `annotation-patches`, of the scene's folder in it or of the patch file, which the queue does not read either.

**What ends a run.** All scenes read; **Stop**; the server not reachable or refusing access; the card not offered any more (setting off, a live
session on screen), because its **Stop** button is gone; another library, which also forgets the rows. Any other refusal is that scene's reason.
Hiding the list or the whole card (section 19) ends no run: **Show** brings **Stop** back.

**Leaving a scene with work in the card.** The card belongs to one scene, so a change of scene ends it. `cardHandover.ts` carries over what must not be
lost: fields, note and new-box form that were not applied, per scene and patch, given back when that patch is opened again. A question
before leaving, the alternative, would interrupt every step through the scenes. Fields belong to a box with the values it had: when the box has others
now, the card tells what was typed and does not fill it in, because it was typed against other values. A request on its way is not cancelled, because it may
have been written. Its success marks the row and removes what was typed for it. Its failure is shown in the card on screen, naming scene
and patch; only a refusal (4xx) is told as "not written", anything else as not confirmed. Another library has objects of its own, so nothing
late from the old one reaches it. No late answer selects a box or changes a patch in the new scene.

**Risks.**

- **Time.** Ranking reads every scene once. Where a patch id is given, finding the patch's place looks at every scene folder of the library, once
  per scene that has patches. That grows with the square of the library and is not measured for many hundred scenes.
- **The basis is size and time, not content.** A program that writes a file with the same size and restores its time is not noticed. Copying a scene
  with a new time marks its row although nothing changed, which costs one more reading.
- **A scene folder that is a link to a place outside the scenes folder** is ranked by the command and not by the app, which reads nothing there. Its row says so.
- **Patches in another folder** (`--patches`) are not counted: the app reads no such folder anywhere.
- **Not saved.** After the viewer is closed the library is ranked anew. A saved list would need the same check for every row and a place to live.

## 19. Part 7b: the labels exported from the viewer, and the setting on

`coperceive/app/label_export.py` (two routes and the thread one export runs in), `check_labels`, `label_dataset` and `label_params` in
`coperceive/patches/export.py`, and in the viewer `LabelExportPanel.tsx` (the button and its dialog) with `labelExport.ts` (what is shown
when; pure) and `labelExportApi.ts`. The setting `annotation_editing` is on by default.

**One exporter.** Everything `export_labels` does before its first write is now one function, `_prepare`; `check_labels` ends there and
`export_labels` writes what it returns. So a check refuses and lists what the export would, in the same words, and the route and the
command write the same folder, byte for byte, the manifest included (it names no folder). A test holds that for four formats. The options
for the preview were a second reader of what the formats hold, which could differ, or an export into a temporary folder, which writes
although the person was told that nothing is written.

**Check, then write.** The dialog sends no export before a check of the same fields and the same log length has passed. The parts that
cannot be held are listed, and the button waits for a tick, which every new check clears. The server does not trust the page for this:
without `leave_out` it refuses such an export itself, and it makes every comparison again when it writes.

**In a thread, one at a time.** An export reads and parses every label file of the scene twice. A request that stays open for that long
can be cut off by the webview or a proxy, and the page would then not know the end. So a `POST` starts a thread and returns, and the page
asks `GET` once a second while the dialog is open and one runs. A server keeps one check or export and refuses a second (409): two at once
would double the load of the process that also serves frames, and nobody asked for a queue. There is no cancel: nothing half made is ever
visible, and a cancel would need a check point in every step of 7a.

**Leaving.** Closing the dialog, another scene of the same folder or a reload do not stop the thread; opening the dialog again shows its
state, with the fields as they were sent. Stopping it on leaving was the alternative: the person would lose a long export by a wrong click.
The thread ends with the server. With `coperceive serve` that is the end of the command, not a closed page. In the desktop app the viewer
window owns the server: closing the window, opening another dataset or scenes folder, or quitting stops it, and the export with it. The
dialog therefore asks the person, while one runs, to keep the viewer window open. What is then left is 7a's `.<name>.partial`, never the
final name, and the next export under that name is refused with the reason until the folder is deleted. The run's state is gone with the
server, so the dialog cannot tell of it. Keeping the server alive for an export, or asking before the window closes, was not done: both
change how the app ends a session, for every way to leave it.

**Who may name a folder.** These are the first routes that take folders outside the served root, and the page needs them there: the raw
dataset is never inside. The options were a folder chooser of the desktop app (the viewer window has no permission for it, and a page in
a browser has none), a list of allowed roots in the settings (one more thing to set before the first export), or a typed path with the
protection of the other changing routes. Chosen: the last, with these limits.

- The folders are read only from the body of a `POST`. The guard wants the token, or without one a `Host` that is this computer's own name
  and port, and in both cases the header `X-Coperceive-Request`, which a page of another origin can send only after a preflight that the
  server grants to no origin but `--allow-origin`. A page elsewhere can therefore not start a check, and a check is the only way to
  learn whether a folder exists. `GET` takes no folder and touches none.
- A server on an address that other computers can reach refuses both, also with the right token: a leaked token would otherwise reach the
  whole disk of the account and not only the served folder. That includes a viewer job on a cluster node, which names the command instead.
- Relative paths are refused, because they would mean a place under the folder the server was started in, which the page does not show.
- The rules for the places are 7a's `check_new_folder`, unchanged; nothing in the route creates or removes a folder.

**Beside the list of scenes.** The card's order is the order of the work: the scenes to review, the scene's patch with undo and redo, its
review queue, the boxes, copy, fill and suggestions, the export, the history. The dialog belongs to one patch of one scene and is modal,
so no scene and no patch can be chosen behind it, while a ranking that is on goes on. **Export labels…** waits, like the card's other buttons,
while a change or a patch to open is on its way, because the patch that opens would take the dialog away. An export changes no file that the
list's numbers depend on, so no row goes out of date by it.

**What cannot be exported says so.** A scene of an adapter without a label format gets 7a's reason, which names `patches apply`. A cluster
scene has no patch in the app, so there is no button; the card's reason now also names `patches export`. An empty patch can be exported,
as with the command, and the dialog says that the files would be as recorded.

**The setting, on.** A value saved before stays; a state file without the key, as every released version wrote it, reads as on. The app
writes every setting whenever it saves, so a file last written by a v0.2 development build holds the old default as a saved `false`. That
cannot be told from a choice, so it stays off there until it is turned on in Settings. With the card on for everybody it must cost
nothing for somebody who does not edit, so it starts closed, like the cards beside it, and asks the server for nothing until **Show**.
Before, it listed the patches of every scene opened. Shown or closed holds for the scenes that follow, and for another library in the same
window: the card is a new one for each scene, and a card that closed at every step would take the list of section 18 and its **Stop** away from
a person who works through it. So the choice is kept with what the cards of a library share (`cardHandover.ts`), not in the card. It is not
saved: a new window starts closed. A closed card also leaves out the question whether the list's rows still hold; **Show** asks it. A page in a browser cannot save settings, so it always has the closed card. A live
session has none. A cluster scene and an opened bundle have the card, and its reason once shown. The name lost "(preview)", which stood for the
missing export.

**Risks.** Python runs one thread at a time, so frames can come later while a long scene is parsed; the pull request measures it. Without a
token every account of the computer can reach the server, and can now make it write one new folder of label files where the server's
account may write, or ask whether a folder exists; the guide says to use a token on a shared computer. A raw folder on a drive that does
not answer keeps the one place taken until the server is restarted. The digest covers the patch as it was when the export started; a raw
file that is replaced between the check and the write is noticed only if its boxes change, as in 7a.
