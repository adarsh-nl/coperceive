# SPDX-License-Identifier: Apache-2.0
"""``coperceive patches check``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from coperceive.adapters.scene_paths import ScenePathError, scene_path
from coperceive.errors import CoperceiveError
from coperceive.patches.apply import apply_patch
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
        help="Check annotation patches (edits to a scene's boxes).",
        description="An annotation patch is a JSON file of edits to the boxes of one scene. "
        f"It is kept beside the scenes, in SCENES/{PATCHES_DIR}/SCENE/. Checking a patch "
        "applies it in memory: nothing is written, and the scene and the raw dataset are "
        "never changed.",
    )
    commands = patches.add_subparsers(dest="patches_command", required=True)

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
        help="Also print every log entry: each edit as applied or undone, each undo and redo.",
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
