# SPDX-License-Identifier: Apache-2.0
"""What the annotation patch routes take and answer (``docs/guides/annotation-patches.md``).

The routes are in :mod:`coperceive.app.server`. Every read and every write goes through
:mod:`coperceive.patches.files`: its places, its checks and its one writer. The models are
declared so that the OpenAPI document and the generated TypeScript types cover the bodies.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, StrictFloat, StrictInt, StrictStr

from coperceive.model import Scene
from coperceive.patches.apply import PatchedScene, apply_patch_with_keys
from coperceive.patches.files import list_patches
from coperceive.patches.format import BoxKey, Patch, annotations_fingerprint, next_targets
from coperceive.viewdata import frame_document

# Unknown keys are refused, and numbers and text are taken only as sent (never text or true
# for a number, never a number for a text, a whole number kept whole): the patch module's
# checker sees what the client wrote.
_CLOSED = ConfigDict(extra="forbid")
#: A number of a vector, as a JSON integer or a JSON number with a fraction or exponent.
Number = StrictInt | StrictFloat
#: The operations of :data:`coperceive.patches.format.OPS`, for the generated types.
Op = Literal["set_center", "set_rotation", "set_size", "set_class", "add", "delete", "keyframe"]


class PatchStartRequest(BaseModel):
    """Start an empty patch of the scene as it is now, kept beside the scenes."""

    model_config = _CLOSED
    patch_id: StrictStr


class PatchBoxKeyIn(BaseModel):
    """How an edit names its box: exactly one of the three keys."""

    model_config = _CLOSED
    track_id: StrictStr | None = None
    row: StrictStr | None = None
    added_by: StrictStr | None = None


class PatchEditRequest(BaseModel):
    """One edit to append; the fields an operation needs are the patch format's (the
    checker refuses a missing or an extra one). ``expected_entries`` is the number of log
    entries of the patch as the client last read it: a patch that has another number
    changed meanwhile, and nothing is written (409)."""

    model_config = _CLOSED
    expected_entries: StrictInt
    op: Op
    agent_id: StrictStr
    time_us: StrictInt
    box: PatchBoxKeyIn | None = None
    frame: Literal["body", "world"] | None = None
    center: list[Number] | None = None
    rotation: list[Number] | None = None
    size_lwh: list[Number] | None = None
    category: StrictStr | None = None
    track_id: StrictStr | None = None
    note: StrictStr | None = None

    def entry(self) -> dict[str, object]:
        """The log entry, without its id: only the fields the request set."""
        fields = self.model_dump(exclude_unset=True, exclude={"expected_entries"})
        return {"entry": "edit", **fields}


class PatchStepRequest(BaseModel):
    """An undo or a redo, with ``expected_entries`` as for an edit."""

    model_config = _CLOSED
    expected_entries: StrictInt
    note: StrictStr | None = None

    def entry(self, kind: Literal["undo", "redo"]) -> dict[str, object]:
        fields = self.model_dump(exclude_unset=True, exclude={"expected_entries"})
        return {"entry": kind, **fields}


class PatchListEntry(BaseModel):
    """A patch file of the scene. ``problem`` says why it is not a usable patch of the
    scene (then the counts are null). ``matches_scene`` is false when the scene's boxes
    changed after the patch was started: it no longer applies."""

    patch_id: str
    problem: str | None
    entries: int | None
    edits_in_effect: int | None
    matches_scene: bool | None


class PatchList(BaseModel):
    """The patches of one scene. ``available`` is false, with the ``reason``, where this
    app keeps no patches (a cluster's scenes, a result bundle, a single scene folder)."""

    scene_id: str
    available: bool
    reason: str | None
    patches: list[PatchListEntry]


class PatchHistoryRow(BaseModel):
    """One log entry as the file holds it. ``state`` is ``applied`` or ``undone`` for an
    edit and null for an undo or a redo; ``target`` is the edit an undo or redo acted on."""

    entry: dict[str, Any]
    state: Literal["applied", "undone"] | None
    target: str | None


class PatchHistory(BaseModel):
    """A patch and its whole log. ``undo_target`` is the edit an undo would take out of
    effect now and ``redo_target`` the edit a redo would put back (null: nothing to undo
    or redo). After an append the new entry is the last row, with its id."""

    scene_id: str
    patch_id: str
    entries: int
    edits_in_effect: int
    undone: int
    undo_target: str | None
    redo_target: str | None
    history: list[PatchHistoryRow]


def history_view(scene_id: str, document: dict[str, object], patch: Patch) -> dict[str, object]:
    """The :class:`PatchHistory` body of a checked patch and the document it was read from."""
    log = cast(list[dict[str, object]], document["log"])
    undo, redo = next_targets(patch.history)
    rows = [
        {"entry": raw, "state": row.state, "target": row.target}
        for raw, row in zip(log, patch.history, strict=True)
    ]
    return {
        "scene_id": scene_id,
        "patch_id": patch.patch_id,
        "entries": len(log),
        "edits_in_effect": len(patch.edits),
        "undone": sum(1 for row in patch.history if row.state == "undone"),
        "undo_target": undo,
        "redo_target": redo,
        "history": rows,
    }


def patch_list(root: Path, scene: Scene) -> dict[str, object]:
    """The :class:`PatchList` body of the scene's patches in the scenes folder ``root``."""
    fingerprint = annotations_fingerprint(scene.annotations)
    rows: list[dict[str, object]] = []
    for listing in list_patches(root, scene.scene_id):
        patch = listing.patch
        rows.append(
            {
                "patch_id": listing.patch_id,
                "problem": listing.problem,
                "entries": None if patch is None else len(patch.history),
                "edits_in_effect": None if patch is None else len(patch.edits),
                "matches_scene": None if patch is None else patch.annotations_sha256 == fingerprint,
            }
        )
    return {"scene_id": scene.scene_id, "available": True, "reason": None, "patches": rows}


class PatchedFrames:
    """Frame documents of a patched scene. The patched scene is kept while the scene and
    the patch's document stay the same, so playing a patched scene applies the patch once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: tuple[Scene, str, PatchedScene, tuple[BoxKey, ...]] | None = None

    def frame(
        self, scene: Scene, document: dict[str, object], patch: Patch, time_us: int
    ) -> dict[str, object]:
        """The frame document of ``scene`` with ``patch`` applied, at ``time_us``, with each
        box's key and a ``patch`` block: what the edits in effect did to the scene."""
        text = json.dumps(document, sort_keys=True, ensure_ascii=False)
        with self._lock:
            kept = self._kept
            if kept is None or kept[0] is not scene or kept[1] != text:
                patched, keys = apply_patch_with_keys(scene, patch)
                kept = (scene, text, patched, keys)
                self._kept = kept
        _scene, _text, patched, keys = kept
        body = frame_document(patched.scene, time_us, keys=keys)
        body["patch"] = {
            "patch_id": patch.patch_id,
            "entries": len(patch.history),
            "edits_in_effect": len(patch.edits),
            "edited": patched.edited,
            "added": patched.added,
            "deleted": patched.deleted,
            "keyframes": [
                {"agent_id": mark.agent_id, "track_id": mark.track_id, "time_us": mark.time_us}
                for mark in patched.keyframes
            ],
        }
        return body
