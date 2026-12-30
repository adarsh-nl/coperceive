# SPDX-License-Identifier: Apache-2.0
"""One scene of the app's list "Scenes to review", and what its numbers were made from.

The numbers are those of ``coperceive patches queue``: both are made by
:func:`coperceive.patches.queue.folder_queue` and :func:`~coperceive.patches.queue.queue_document`.
The scene is read from disk and not kept, so ranking a library never replaces the scene that
the viewer has open.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from coperceive.adapters.scene_paths import ScenePathError, scene_path
from coperceive.disagreement import DisagreementThresholds
from coperceive.patches.format import PATCHES_DIR
from coperceive.patches.queue import folder_queue, queue_document

#: The files of a prepared scene that its queue depends on. ``images.parquet`` is not one of
#: them: choosing other camera images rewrites it and changes no box and no pose.
_SCENE_FILES = (
    "manifest.json",
    "COMPLETE.json",
    "poses.parquet",
    "annotations.parquet",
    "objects.parquet",
)
_NUMBERS = ("patch_id", "log_entries", "score", "stored_score", "progress")


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


def _stamp(paths: Sequence[Path]) -> str:
    """A digest of the size and the time of the last change of each file."""
    seen: list[list[object]] = []
    for path in paths:
        try:
            info = path.stat()
        except (OSError, ValueError):
            seen.append([path.name, None, None])
        else:
            seen.append([path.name, info.st_mtime_ns, info.st_size])
    return _digest(seen)


def _scene_id(folder: Path) -> str:
    """The id the scene records, by which its patches are found; the folder's name when the
    manifest does not say."""
    try:
        manifest: object = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return folder.name
    named = cast(dict[str, object], manifest).get("scene_id") if isinstance(manifest, dict) else ""
    return named if isinstance(named, str) and named else folder.name


def _patch_files(scenes: Path, folder: Path, patch_id: str) -> list[Path]:
    """The file of the patch ``patch_id`` of the scene ``folder``, or none where the queue
    reads none either. The scene's id comes from its manifest, which anyone can have written,
    so it must stay inside the folder of the patches; and a link in place of that folder, of
    the scene's folder in it or of the file is not followed."""
    kept_in = scenes / PATCHES_DIR
    try:
        if kept_in.is_symlink():
            return []
        file = scene_path(kept_in, _scene_id(folder)) / f"{patch_id}.json"
        return [] if file.is_symlink() else [file]
    except (OSError, ScenePathError):
        return []


def library_basis(
    scenes: Path, folder: Path, limits: DisagreementThresholds, patch_id: str | None
) -> dict[str, object]:
    """What the numbers of the scene ``folder`` depend on, as three digests: the scene's files,
    the file of the patch ``patch_id`` (None when no patch is asked for) and the limits. No
    table is read. Numbers made with another basis are out of date."""
    patch = None if patch_id is None else _stamp(_patch_files(scenes, folder, patch_id))
    return {
        "scene": _stamp([folder / name for name in _SCENE_FILES]),
        "patch": patch,
        "thresholds": _digest(limits.to_json()),
    }


def library_scene(
    scenes: Path, folder: Path, limits: DisagreementThresholds, patch_id: str | None
) -> dict[str, object]:
    """The row of the scene ``folder``: the numbers of its queue, or ``error``, why it has
    none. ``agents_with_boxes`` below 2 means that there was nothing to compare."""
    # Taken before the files are read: a change in between makes the numbers look out of
    # date, never current.
    basis = library_basis(scenes, folder, limits, patch_id)
    made = folder_queue(scenes, folder, limits, patch_id=patch_id)
    row: dict[str, object] = {
        "directory": folder.name,
        "asked_patch_id": patch_id,
        "error": made.error,
        "thresholds": limits.to_json(),
        "basis": basis,
    }
    if made.queue is None:
        nothing = dict.fromkeys(_NUMBERS)
        return {**row, **nothing, "log_entries": 0, "agents_with_boxes": 0}
    document = queue_document(made.queue, max_entries=1)
    agents = len(made.queue.analysis.current.result.agents)
    return {**row, **{name: document[name] for name in _NUMBERS}, "agents_with_boxes": agents}
