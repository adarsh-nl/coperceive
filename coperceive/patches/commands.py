# SPDX-License-Identifier: Apache-2.0
"""``coperceive patches new``, ``apply``, ``export``, ``check`` and ``queue``."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from coperceive.adapters.scene_paths import ScenePathError, scene_path
from coperceive.disagreement import (
    KINDS,
    DisagreementError,
    add_threshold_options,
    thresholds_of,
)
from coperceive.errors import CoperceiveError
from coperceive.patches.apply import apply_patch
from coperceive.patches.export import MANIFEST, LabelExport, export_labels
from coperceive.patches.files import create_patch, patch_location, write_patched_copy
from coperceive.patches.format import (
    PATCHES_DIR,
    PatchError,
    check_patch,
    counted,
    load_patch,
    patch_id_problem,
    read_document,
)
from coperceive.patches.label_formats import LABEL_FORMATS
from coperceive.patches.queue import DEFAULT_MAX_ENTRIES, library_queue
from coperceive.store import read_scene
from coperceive.viewdata import scene_directories

_SCENES = "Directory of scene directories. The scene is the directory named by its scene id."


def add_parser(sub: Any) -> None:
    patches = sub.add_parser(
        "patches",
        help="Start, check and apply annotation patches (edits to a scene's boxes).",
        description="An annotation patch is a JSON file of edits to the boxes of one scene. "
        f"It is kept beside the scenes, in SCENES/{PATCHES_DIR}/SCENE/. Checking a patch "
        "applies it in memory; applying it writes a corrected copy of the scene into a new "
        "folder, and exporting it writes the corrected label files in the dataset's own format "
        "into a new folder. The scene and the raw dataset are never changed.",
    )
    commands = patches.add_subparsers(dest="patches_command", required=True)

    new = commands.add_parser(
        "new",
        help="Start an empty patch for a scene: one new file, never overwritten.",
        description="Write an empty patch for the scene as it is now, to "
        f"SCENES/{PATCHES_DIR}/SCENE_ID/PATCH_ID.json, and print its path. The file is "
        "created only when no file of that name exists. Add entries to its log in an "
        "editor, then check it with `coperceive patches check`.",
    )
    new.add_argument("scene_id", help="The scene's id: the name of its directory in --scenes.")
    new.add_argument(
        "patch_id",
        help="The new patch's id and its file name without .json: 1 to 64 letters, digits, "
        "'.', '_' or '-', starting with a letter or digit.",
    )
    new.add_argument(
        "--scenes",
        required=True,
        help=_SCENES + f" The scene is only read; the patch is written to SCENES/{PATCHES_DIR}/"
        "SCENE_ID/ unless --patches is given.",
    )
    new.add_argument(
        "--patches",
        default=None,
        metavar="DIR",
        help=f"Keep the patch in DIR/SCENE_ID/ instead of SCENES/{PATCHES_DIR}/SCENE_ID/: for "
        "a scenes directory that is read-only or is a cache of a cluster's scenes (a patch "
        "kept in a cache is lost with it). DIR must lie outside every scene's directory and "
        "outside the raw dataset.",
    )
    new.set_defaults(func=_guard(_new))

    apply = commands.add_parser(
        "apply",
        help="Write a copy of a patch's scene with the patch applied, as a new prepared scene.",
        description="Apply a patch to its scene and write the result into --out as a "
        "prepared scene: the scene's tables with the patched boxes, its points, and a "
        "COMPLETE.json that names the patch. Camera image paths are written as recorded; the "
        "image files are not copied. The scene and the patch are only read.",
    )
    apply.add_argument("patch", help="Path to a patch file.")
    apply.add_argument("--scenes", required=True, help=_SCENES + " The scene is only read.")
    apply.add_argument(
        "--out",
        required=True,
        metavar="DIR",
        help="The directory to write the copy into: new or empty, and outside every scene's "
        "directory and outside the raw dataset. Name it after the scene id, inside a directory "
        "of its own, to open that directory as a scenes directory.",
    )
    apply.set_defaults(func=_guard(_apply_copy))

    export = commands.add_parser(
        "export",
        help="Write the corrected label files of a patch's scene in the dataset's own format.",
        description="Apply a patch to its scene and write the scene's label files again, in the "
        "raw dataset's own format and by their original names, into the new folder --out with "
        f"a {MANIFEST} that counts what changed. Boxes without an edit keep their recorded "
        "values and fields. Only label files are written: copy them over a copy of the dataset "
        "to use them. The raw dataset, the scene and the patch are only read. Datasets: "
        f"{', '.join(LABEL_FORMATS)}.",
    )
    export.add_argument("patch", help="Path to a patch file.")
    export.add_argument("--scenes", required=True, help=_SCENES + " The scene is only read.")
    export.add_argument(
        "--raw",
        required=True,
        metavar="DIR",
        help="The raw dataset the scene was prepared from (what `coperceive adapters ingest` "
        "got as --raw-root). It is only read. Boxes that differ from the scene's are refused.",
    )
    export.add_argument(
        "--out",
        required=True,
        metavar="DIR",
        help="The folder to create. It must not exist yet, and must lie outside every scene's "
        "directory, the patches folder and the raw dataset.",
    )
    export.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="An adapter parameter that the scene does not record, for example split=val for "
        "dair-v2x-c. Repeatable.",
    )
    export.add_argument(
        "--leave-out",
        action="store_true",
        help="Export also when the format cannot hold a part of the patch: that part is left "
        "out, and listed in the output and in the manifest. Without this the export is refused.",
    )
    export.add_argument(
        "--json",
        action="store_true",
        help="Print the manifest as JSON, with the folder as out, instead of text.",
    )
    export.set_defaults(func=_guard(_export))

    check = commands.add_parser(
        "check",
        help="Check a patch file and, with --scenes, that it applies to its scene.",
    )
    check.add_argument("patch", help="Path to a patch file.")
    check.add_argument(
        "--scenes",
        default=None,
        help=_SCENES + " The patch is applied in memory and nothing is written.",
    )
    check.add_argument(
        "--history",
        action="store_true",
        help="Also print every log entry: each edit as applied or undone, with the first edit "
        "of its step when several edits are undone together and the run, row and score of a box "
        "that was accepted from a run's predictions, and each undo and redo.",
    )
    check.set_defaults(func=_guard(_check))

    queue = commands.add_parser(
        "queue",
        help="List where the agents' boxes disagree, in the order to review it.",
        description="Print the review queue of one scene, or of every scene in --scenes with the "
        "highest score first: the records of `coperceive disagreement`, the samples of a scene "
        "by their score, each open, reviewed, or reviewed before something changed (stale). With "
        "--patch-id a scene is taken with that patch applied: the entries its edits removed are "
        "listed as resolved, or as replaced when others took their place. It is the queue of "
        "Edit boxes in the viewer, which is where an entry is marked as reviewed. Nothing is "
        "written.",
    )
    queue.add_argument(
        "scene_id", nargs="?", default=None, help="Only this scene (default: every scene)."
    )
    queue.add_argument("--scenes", required=True, help=_SCENES + " The scenes are only read.")
    queue.add_argument(
        "--patch-id",
        default=None,
        metavar="ID",
        help="The patch to apply, in each scene that has one of this id; the other scenes are "
        "taken as they are stored. Without it no patch is applied and no mark is read.",
    )
    queue.add_argument(
        "--patches",
        default=None,
        metavar="DIR",
        help=f"Read the patches from DIR/SCENE_ID/ instead of SCENES/{PATCHES_DIR}/SCENE_ID/.",
    )
    queue.add_argument("--kind", choices=KINDS, default=None, help="List only this kind.")
    queue.add_argument(
        "--unreviewed", action="store_true", help="List only the open and the stale entries."
    )
    queue.add_argument(
        "--max-entries",
        type=int,
        default=DEFAULT_MAX_ENTRIES,
        metavar="N",
        help="List at most N entries per scene, records with a score first; 0 lists all. The "
        f"counts always cover every entry. Default {DEFAULT_MAX_ENTRIES}.",
    )
    queue.add_argument("--json", action="store_true", help="Print the queue as JSON.")
    add_threshold_options(queue)
    queue.set_defaults(func=_guard(_queue))


def _guard(action: Callable[[argparse.Namespace], None]) -> Callable[[argparse.Namespace], None]:
    def run(args: argparse.Namespace) -> None:
        try:
            action(args)
        except (PatchError, DisagreementError) as error:
            print(str(error), file=sys.stderr)
            raise SystemExit(1) from None
        except (CoperceiveError, OSError, ValueError, KeyError) as error:
            print(
                f"cannot read the scene: {type(error).__name__}: {error}. Check that --scenes "
                "holds prepared scenes (`coperceive validate` reports what is wrong with one).",
                file=sys.stderr,
            )
            raise SystemExit(1) from None

    return run


def _scene_folder(scenes: str, scene_id: str) -> Path:
    try:
        folder = scene_path(Path(scenes), scene_id)
    except ScenePathError as error:
        raise PatchError(
            f"{error}. A scene is read only from a real directory inside {scenes}, never "
            "through a link: point --scenes at the directory that holds the scene itself."
        ) from None
    if not (folder / "manifest.json").is_file():
        raise PatchError(
            f"{scenes} has no scene directory named {scene_id!r} (a scene directory holds "
            "manifest.json). Point --scenes at the directory that contains the scene."
        )
    return folder


def _new(args: argparse.Namespace) -> None:
    scenes = Path(str(args.scenes))
    scene_id, patch_id = str(args.scene_id), str(args.patch_id)
    patches = None if args.patches is None else Path(str(args.patches))
    patch_location(scenes, scene_id, patch_id, patches=patches)  # refused before any read
    scene = read_scene(_scene_folder(str(args.scenes), scene_id), points=False)
    if scene.scene_id != scene_id:
        raise PatchError(
            f"the scene in directory {scene_id!r} records the scene id {scene.scene_id!r}, so "
            "a patch of it could not be found again by its id. Name the directory after the "
            "scene id, or prepare the scene again."
        )
    path = create_patch(scenes, scene, patch_id, patches=patches)
    print(
        f"wrote {path}: patch {patch_id} of scene {scene_id} "
        f"({counted(len(scene.annotations), 'box', 'boxes')}), with an empty log"
    )


def _apply_copy(args: argparse.Namespace) -> None:
    patch = load_patch(read_document(Path(str(args.patch))))
    folder = _scene_folder(str(args.scenes), patch.scene_id)
    out = Path(str(args.out))
    patched = write_patched_copy(folder, patch, out)
    print(
        f"wrote a patched copy of scene {patch.scene_id} to {out}: "
        f"{counted(len(patched.scene.annotations), 'box', 'boxes')} ({patched.edited} edited, "
        f"{patched.added} added, {patched.deleted} deleted), "
        f"{counted(len(patched.keyframes), 'keyframe', 'keyframes')}; the scene is unchanged"
    )
    images = len(patched.scene.images)
    if images:
        print(
            f"{counted(images, 'camera image path', 'camera image paths')} written as recorded: "
            "they are relative to the scene's directory, and the image files were not copied"
        )


def _export(args: argparse.Namespace) -> None:
    path, out = Path(str(args.patch)), Path(str(args.out))
    params: dict[str, str] = {}
    for item in cast(list[str], args.param):
        name, sep, value = item.partition("=")
        if not sep or not name:
            raise PatchError(f"--param expects NAME=VALUE, got {item!r}")
        params[name] = value
    patch = load_patch(read_document(path))
    result = export_labels(
        _scene_folder(str(args.scenes), patch.scene_id),
        patch,
        Path(str(args.raw)),
        out,
        patch_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        params=params,
        leave_out=bool(args.leave_out),
    )
    if args.json:
        print(json.dumps({**result.to_json(), "out": str(out)}, indent=2))
        return
    for line in _export_lines(result, out):
        print(line)


def _export_lines(result: LabelExport, out: Path) -> list[str]:
    changed = sum(1 for file in result.files if file.changed or file.added or file.deleted)
    lines = [
        f"wrote the labels of scene {result.scene_id} in the {result.dataset} format to {out}: "
        f"{counted(len(result.files), 'file', 'files')} ({changed} changed), "
        f"{counted(result.total('kept'), 'box', 'boxes')} as recorded, "
        f"{result.total('changed')} changed, {result.total('added')} added, "
        f"{result.total('deleted')} deleted; the raw dataset is unchanged"
    ]
    if result.fields_kept:
        lines.append(
            "other fields of the changed boxes are as recorded and may not hold any more: "
            + ", ".join(result.fields_kept)
        )
    if result.fields_emptied:
        lines.append(
            "fields that described a changed box where it was are set to null: "
            + ", ".join(result.fields_emptied)
        )
    if not LABEL_FORMATS[result.dataset].holds_ids:
        lines.append("this format has no track ids: a box's id is its position in the file")
    if result.keyframe_marks_not_written:
        marks = counted(result.keyframe_marks_not_written, "keyframe mark", "keyframe marks")
        lines.append(f"{marks} not written: no label format holds them")
    if result.left_out:
        lines.append(f"left out, {len(result.left_out)}:")
        lines += [f"  {item}" for item in result.left_out]
    return lines


def _check(args: argparse.Namespace) -> None:
    document = read_document(Path(str(args.patch)))
    problems = check_patch(document)
    if problems:
        listed = "\n".join(f"  {problem}" for problem in problems)
        raise PatchError(
            f"{args.patch} is not a usable annotation patch, "
            f"{counted(len(problems), 'problem', 'problems')}:\n"
            f"{listed}\nCorrect the file and check it again."
        )
    patch = load_patch(document)
    undone = sum(1 for row in patch.history if row.state == "undone")
    reviews = counted(len(patch.reviews), "review", "reviews")
    print(
        f"patch {patch.patch_id} for scene {patch.scene_id}: format ok, "
        f"{counted(len(patch.history), 'log entry', 'log entries')}, "
        f"{counted(len(patch.edits), 'edit', 'edits')} in effect, {undone} undone"
        + (f", {reviews} in effect" if patch.reviews else "")
    )
    if args.history:
        for row in patch.history:
            did = "" if row.op is None else f"{row.op} "
            detail = f"of {row.target}" if row.state is None else f"{did}{row.state}"
            if row.group is not None:
                detail += f" (step {row.group})"
            if row.prediction is not None:
                made = row.prediction
                detail += f" (from run {made.run_id}, row {made.row}, score {made.score:.4g})"
            print(f"  {row.id}  {row.entry}  {detail}")
    if args.scenes is not None:
        scene = read_scene(_scene_folder(str(args.scenes), patch.scene_id), points=False)
        patched = apply_patch(scene, patch)
        print(
            f"applies: {counted(len(scene.annotations), 'box', 'boxes')} before, "
            f"{len(patched.scene.annotations)} after ({patched.edited} edited, {patched.added} "
            f"added, {patched.deleted} deleted), "
            f"{counted(len(patched.keyframes), 'keyframe', 'keyframes')}"
        )


def _queue(args: argparse.Namespace) -> None:
    root = Path(str(args.scenes))
    if args.patches is not None and args.patch_id is None:
        raise PatchError("--patches says where to look for a patch: give its id with --patch-id.")
    problem = None if args.patch_id is None else patch_id_problem(args.patch_id)
    if problem is not None:
        raise PatchError(f"{args.patch_id!r} cannot be a patch id: it {problem}.")
    if args.max_entries < 0:
        raise PatchError(
            f"--max-entries is {args.max_entries}. Give 0 to list every entry, or a number above 0."
        )
    if args.scene_id is not None:
        folders = [_scene_folder(str(args.scenes), str(args.scene_id))]
    else:
        folders = scene_directories(root) if root.is_dir() else []
        if not folders or folders == [root]:
            raise PatchError(
                f"{args.scenes} holds no scene directory (one with manifest.json). Give the "
                "directory that contains the scene directories."
            )
    result = library_queue(
        root,
        folders,
        thresholds_of(args),
        patch_id=args.patch_id,
        patches=None if args.patches is None else Path(str(args.patches)),
        kind=args.kind,
        unreviewed=bool(args.unreviewed),
        max_entries=args.max_entries,
    )
    unreadable = cast(list[dict[str, str]], result["unreadable"])
    if args.scene_id is not None and unreadable:
        raise PatchError(unreadable[0]["error"])
    if result["scenes_with_patch"] == 0:
        broken = counted(len(unreadable), "scene", "scenes")
        raise PatchError(
            f"no scene here has a patch {args.patch_id}"
            + (f" ({broken} could not be read)" if unreadable else "")
            + ". Check the id and the folder (--patches), or leave --patch-id out to list the "
            "scenes as they are stored."
        )
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        for line in _queue_lines(result):
            print(line)


def _queue_lines(result: dict[str, object]) -> list[str]:
    limits = cast(dict[str, float], result["thresholds"])
    rows = cast(list[dict[str, Any]], result["scenes"])
    lines = [
        f"Review queue of {counted(len(rows), 'scene', 'scenes')}, highest score first. "
        + "Thresholds: "
        + ", ".join(f"{name} {value:g}" for name, value in limits.items())
        + "."
    ]
    if result["patch_id"] is not None:
        having = counted(cast(int, result["scenes_with_patch"]), "scene has", "scenes have")
        lines.append(f"{having} a patch {result['patch_id']}.")
    for row in rows:
        queue = cast(dict[str, Any], row["queue"])
        done = cast(dict[str, int], queue["progress"])
        unused = counted(done["unused_marks"], "mark", "marks")
        lines.append("")
        lines.append(
            f"{row['directory']}: score {queue['score']:g}, {done['reviewed']} of "
            f"{done['entries']} reviewed, {done['stale']} stale, {done['resolved']} resolved"
            + (f", {done['replaced']} replaced" if done["replaced"] else "")
            + (f", {unused} for an entry that is gone" if done["unused_marks"] else "")
            + (f" (patch {queue['patch_id']})" if queue["patch_id"] is not None else "")
        )
        for name, what in (("entries", "entries"), ("gone", "resolved or replaced")):
            listed = cast(list[dict[str, Any]], queue[name])
            lines += [f"  {_queue_line(entry)}" for entry in listed]
            left = cast(int, queue[f"{name}_total"]) - len(listed)
            if left:
                lines.append(f"  and {left} more {what}: raise --max-entries to list them")
    for item in cast(list[dict[str, str]], result["unreadable"]):
        lines.append(f"{item['directory']}: not read: {item['error']}")
    return lines


def _queue_line(entry: dict[str, Any]) -> str:
    record = cast(dict[str, Any], entry["record"])
    boxes: list[str] = []
    for side, key in zip("ab", cast(list[dict[str, str]], entry["boxes"]), strict=False):
        track = record[f"track_id_{side}"]
        name = f"row {key['row'][:8]}" if "row" in key else f"added by {key['added_by']}"
        named = "" if track is None else f" {track}"
        boxes.append(f"{record[f'category_{side}']}{named} ({name})")
    found = f" (found {entry['count']} times: identical boxes)" if entry["count"] > 1 else ""
    state = str(entry["state"])
    if entry["replaced_by"]:
        names = cast(list[dict[str, Any]], entry["replaced_by"])
        now = [f"{key['kind']} of {key['agent_a']}, {key['agent_b']}" for key in names]
        state += f" by {'; '.join(dict.fromkeys(now))}"
    if entry["stale_because"]:
        state += f" ({', '.join(entry['stale_because'])} changed)"
    note = "" if entry["note"] is None else f'\t"{entry["note"]}"'
    return (
        f"{entry['sample_score']:g}\t{record['time_us']} us\t{record['kind']}\t"
        f"{record['agent_a']}, {record['agent_b']}\t{' and '.join(boxes) or '-'}{found}\t"
        f"{state}{note}"
    )
