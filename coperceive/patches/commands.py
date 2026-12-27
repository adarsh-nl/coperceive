# SPDX-License-Identifier: Apache-2.0
"""``coperceive patches check``, ``patches new`` and ``patches apply``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from coperceive.adapters.scene_paths import ScenePathError, scene_path
from coperceive.errors import CoperceiveError
from coperceive.patches.apply import apply_patch
from coperceive.patches.files import create_patch, patch_location, write_patched_copy
from coperceive.patches.format import (
    PATCHES_DIR,
    PatchError,
    check_patch,
    counted,
    load_patch,
    read_document,
)
from coperceive.store import read_scene

_SCENES = "Directory of scene directories. The scene is the directory named by its scene id."


def add_parser(sub: Any) -> None:
    patches = sub.add_parser(
        "patches",
        help="Start, check and apply annotation patches (edits to a scene's boxes).",
        description="An annotation patch is a JSON file of edits to the boxes of one scene. "
        f"It is kept beside the scenes, in SCENES/{PATCHES_DIR}/SCENE/. Checking a patch "
        "applies it in memory; applying it writes a corrected copy into a new folder. The "
        "scene and the raw dataset are never changed.",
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


def _guard(action: Callable[[argparse.Namespace], None]) -> Callable[[argparse.Namespace], None]:
    def run(args: argparse.Namespace) -> None:
        try:
            action(args)
        except PatchError as error:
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
    print(
        f"patch {patch.patch_id} for scene {patch.scene_id}: format ok, "
        f"{counted(len(patch.history), 'log entry', 'log entries')}, "
        f"{counted(len(patch.edits), 'edit', 'edits')} in effect, {undone} undone"
    )
    if args.history:
        for row in patch.history:
            detail = f"{row.op} {row.state}" if row.entry == "edit" else f"of {row.target}"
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
