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
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from coperceive.disagreement import DisagreementThresholds, SceneView
from coperceive.model import Scene
from coperceive.patches.apply import PatchedScene, apply_patch_with_keys
from coperceive.patches.files import list_patches
from coperceive.patches.format import (
    REVIEW_KINDS,
    BoxKey,
    Patch,
    PatchError,
    ReviewKey,
    annotations_fingerprint,
    box_key,
    counted,
    next_targets,
)
from coperceive.patches.plan import Plan
from coperceive.patches.queue import DEFAULT_MAX_ENTRIES, MAX_ENTRIES, Analysis, analyse
from coperceive.patches.suggest import Ask, Suggestions
from coperceive.validate import yaw_deg
from coperceive.viewdata import frame_document

# Unknown keys are refused, and numbers and text are taken only as sent (never text or true
# for a number, never a number for a text, a whole number kept whole): the patch module's
# checker sees what the client wrote.
_CLOSED = ConfigDict(extra="forbid")
#: A number of a vector, as a JSON integer or a JSON number with a fraction or exponent.
Number = StrictInt | StrictFloat
#: The operations of :data:`coperceive.patches.format.OPS`, for the generated types.
Op = Literal[
    "set_center",
    "set_rotation",
    "set_size",
    "set_class",
    "add",
    "delete",
    "keyframe",
    "clear_keyframe",
]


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


class PatchCopyRequest(BaseModel):
    """Copy a box to the ``agents`` named, all in one undo step, with ``expected_entries``
    as for an edit. ``keep_track_id`` as in the plan that was shown. ``note`` goes on the
    first new edit."""

    model_config = _CLOSED
    expected_entries: StrictInt
    agent_id: StrictStr
    time_us: StrictInt
    box: PatchBoxKeyIn
    agents: list[StrictStr]
    keep_track_id: StrictBool
    note: StrictStr | None = None


class PatchFillRequest(BaseModel):
    """Fill a track of ``agent_id`` between its keyframes at ``start_us`` and ``end_us``,
    all in one undo step, with ``expected_entries`` as for an edit. ``note`` goes on the
    first new edit."""

    model_config = _CLOSED
    expected_entries: StrictInt
    agent_id: StrictStr
    track_id: StrictStr
    start_us: StrictInt
    end_us: StrictInt
    note: StrictStr | None = None


class PatchAcceptedRow(BaseModel):
    """A suggestion to add: its ``row``, and the track id the person gives it, if any."""

    model_config = _CLOSED
    row: StrictInt
    track_id: StrictStr | None = None


class PatchAcceptRequest(BaseModel):
    """Add the suggestions of ``accept``, all in one undo step, with ``expected_entries`` as
    for an edit. The other fields are those the suggestions were asked for with, and
    ``boxes_sha256`` is the one they came with. ``note`` goes on the first new edit."""

    model_config = _CLOSED
    expected_entries: StrictInt
    run_id: StrictStr
    agent_id: StrictStr
    source: StrictStr
    time_us: StrictInt
    for_agent: StrictStr | None = None
    min_score: Number | None = None
    category: StrictStr | None = None
    overlap: Number | None = None
    boxes_sha256: StrictStr
    accept: list[PatchAcceptedRow]
    note: StrictStr | None = None

    def ask(self) -> Ask:
        return Ask(
            run_id=self.run_id,
            agent_id=self.agent_id,
            source=self.source,
            time_us=self.time_us,
            for_agent=self.for_agent,
            min_score=self.min_score,
            category=self.category,
            overlap=self.overlap,
        )


#: The kinds of :data:`coperceive.disagreement.KINDS`, for the generated types.
Kind = Literal["presence", "geometry", "class", "timing"]


class PatchReviewBox(BaseModel):
    """How the review queue names a box: exactly one of the two keys."""

    model_config = _CLOSED
    row: StrictStr | None = None
    added_by: StrictStr | None = None


class PatchReviewRequest(BaseModel):
    """Mark an entry of the review queue as reviewed (``reviewed`` false: take the mark
    back), with ``expected_entries`` as for an edit. The other fields are the entry's as the
    queue listed it: with other values now, nothing is written (409)."""

    model_config = _CLOSED
    expected_entries: StrictInt
    reviewed: StrictBool
    kind: Kind
    time_us: StrictInt
    agent_a: StrictStr
    agent_b: StrictStr
    boxes: list[PatchReviewBox] = Field(max_length=2)
    boxes_sha256: StrictStr
    record_sha256: StrictStr
    note: StrictStr | None = None

    def key(self) -> ReviewKey:
        """The key of the entry; :class:`PatchError` when the boxes cannot name one."""
        boxes = tuple(box_key(box.model_dump(exclude_none=True)) for box in self.boxes)
        if len(boxes) != REVIEW_KINDS[self.kind]:
            about = counted(REVIEW_KINDS[self.kind], "box", "boxes")
            raise PatchError(f"boxes: a {self.kind} entry is about {about}, not {len(boxes)}.")
        return ReviewKey(self.kind, self.time_us, self.agent_a, self.agent_b, boxes)


class QueueFilter(BaseModel):
    """What the review queue route lists: every entry, one kind, or only the unreviewed."""

    model_config = _CLOSED
    kind: Kind | None = None
    unreviewed: bool = False
    max_entries: Annotated[int, Field(ge=1, le=MAX_ENTRIES)] = DEFAULT_MAX_ENTRIES


class PatchQueueProgress(BaseModel):
    """Counts of the whole queue of a scene, whatever is listed. ``resolved`` and ``replaced``
    are entries the edits removed, the latter for another entry; ``unused_marks`` are marks
    whose entry is not in the queue any more."""

    entries: int
    reviewed: int
    stale: int
    resolved: int
    replaced: int
    unused_marks: int


class LibraryBasis(BaseModel):
    """What the numbers of one scene of the list were made from, as digests: the scene's
    files, the file of the patch asked for (null when none was) and the thresholds. A part
    that differs now says that the numbers are out of date, and why."""

    scene: str
    patch: str | None
    thresholds: str


class LibraryScene(BaseModel):
    """One scene of the list of scenes to review, with the numbers of ``coperceive patches
    queue``. ``patch_id`` is the patch they are for: ``asked_patch_id`` where the scene has a
    patch of that id, else null (the boxes as stored). ``error`` says why a scene has no
    numbers. With ``agents_with_boxes`` below 2 there was nothing to compare."""

    directory: str
    asked_patch_id: str | None
    error: str | None
    patch_id: str | None
    log_entries: int
    agents_with_boxes: int
    score: float | None
    stored_score: float | None
    progress: PatchQueueProgress | None
    thresholds: dict[str, float]
    basis: LibraryBasis


class PatchQueueKey(BaseModel):
    """What names an entry of the review queue. A box is ``{"row": ...}`` or
    ``{"added_by": ...}``, agent A's first."""

    kind: Kind
    time_us: int
    agent_a: str
    agent_b: str
    boxes: list[dict[str, str]]


class PatchSuggestion(BaseModel):
    """One box the run predicted. ``row`` counts the rows of the run's file for the scene.
    ``center`` (metres) and ``yaw_deg`` are in the world frame, null where the box has no
    place there. ``reason`` is null for a box that can be added, and says why not everywhere
    else. ``overlap_iou`` is its largest BEV IoU with a box the agent has here (``near``).
    ``scene_class`` is false for a class that no box of the prepared scene has. From the
    overlap limit on, ``other_agent`` says which label another agent has at this place, and
    ``overlaps_row`` is the row of an offered box with a higher score at this place, with
    ``overlaps_row_iou``."""

    row: int
    category: str
    scene_class: bool
    score: float
    center: list[float] | None
    size_lwh: list[float] | None
    yaw_deg: float | None
    overlap_iou: float | None
    near: str | None
    other_agent: str | None
    overlaps_row: int | None
    overlaps_row_iou: float | None
    reason: str | None


class PatchSuggestions(BaseModel):
    """What the run predicted for the output ``agent_id`` and ``source`` at ``time_us``, as
    boxes for ``for_agent``, for the patch as it is with ``entries`` log entries. Nothing is
    written. ``suggestions`` holds every box, the highest score first. ``overlap`` is the
    BEV IoU from which an existing box counts as the same, ``scene_classes`` the classes of
    the scene's own boxes, and ``notes`` what no check can tell."""

    scene_id: str
    patch_id: str
    entries: int
    run_id: str
    model: str | None
    agent_id: str
    source: str
    for_agent: str
    time_us: int
    min_score: float | None
    category: str | None
    overlap: float
    boxes_sha256: str
    scene_classes: list[str]
    notes: list[str]
    suggestions: list[PatchSuggestion]


class PatchPlanPlace(BaseModel):
    """One agent at one sample. ``reason`` is null where a box would be added, and says why
    none can be everywhere else."""

    agent_id: str
    time_us: int
    reason: str | None


class PatchPlan(BaseModel):
    """What a copy or a fill would add to the patch as it is with ``entries`` log entries.
    Nothing is written. ``track_id`` is the one the new boxes would get, and ``note`` what to
    know about the dataset's track ids or about two keyframes of different classes."""

    scene_id: str
    patch_id: str
    entries: int
    action: Literal["copy", "fill"]
    category: str
    track_id: str | None
    note: str | None
    places: list[PatchPlanPlace]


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
    edit or a review and null for an undo or a redo; ``target`` is what an undo or redo acted
    on. Edits of one undo step carry the same ``group`` in their entry, the id of the first of
    them, and an undo or redo of the step has that id as its target."""

    entry: dict[str, Any]
    state: Literal["applied", "undone"] | None
    target: str | None


class PatchHistory(BaseModel):
    """A patch and its whole log. ``undo_target`` is the edit an undo would take out of
    effect now and ``redo_target`` the edit a redo would put back (null: nothing to undo
    or redo); for a step of several edits, its first edit. After an append the new entry is
    the last row, with its id."""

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


def plan_view(scene_id: str, patch: Patch, plan: Plan) -> dict[str, object]:
    """The :class:`PatchPlan` body of a plan made for ``patch`` as it was read."""
    return {
        "scene_id": scene_id,
        "patch_id": patch.patch_id,
        "entries": len(patch.history),
        "action": plan.action,
        "category": plan.category,
        "track_id": plan.track_id,
        "note": plan.note,
        "places": [
            {"agent_id": place.agent_id, "time_us": place.time_us, "reason": place.reason}
            for place in plan.places
        ],
    }


def suggestions_view(scene_id: str, patch: Patch, found: Suggestions) -> dict[str, object]:
    """The :class:`PatchSuggestions` body of the suggestions made for ``patch`` as read."""
    ask = found.ask
    return {
        "scene_id": scene_id,
        "patch_id": patch.patch_id,
        "entries": len(patch.history),
        "run_id": ask.run_id,
        "model": found.model,
        "agent_id": ask.agent_id,
        "source": ask.source,
        "for_agent": found.for_agent,
        "time_us": ask.time_us,
        "min_score": ask.min_score,
        "category": ask.category,
        "overlap": found.overlap,
        "boxes_sha256": found.boxes_sha256,
        "scene_classes": list(found.classes),
        "notes": list(found.notes),
        "suggestions": [
            {
                "row": place.row,
                "category": place.category,
                "scene_class": place.category in found.classes,
                "score": place.score,
                "center": None if place.world is None else list(place.world.center),
                "size_lwh": None if place.world is None else list(place.world.size_lwh),
                "yaw_deg": None if place.world is None else yaw_deg(place.world.box_from_rpy),
                "overlap_iou": place.iou,
                "near": place.near,
                "other_agent": place.elsewhere,
                "overlaps_row": None if place.twin is None else place.twin[0],
                "overlaps_row_iou": None if place.twin is None else place.twin[1],
                "reason": place.reason,
            }
            for place in found.places
        ],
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


class ReviewQueues:
    """The analysis behind the review queue, kept while the scene, the edits in effect and the
    thresholds stay the same: marking entries never compares the boxes again. Requests that
    arrive while an analysis runs wait for it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: Analysis | None = None

    def analysis(
        self,
        scene: Scene,
        patch: Patch,
        applied: tuple[PatchedScene, tuple[BoxKey, ...]],
        limits: DisagreementThresholds,
        adapter: str | None,
    ) -> Analysis:
        with self._lock:
            kept = self._kept
            stored: SceneView | None = None
            if kept is not None and (kept.limits, kept.adapter) == (limits, adapter):
                stored = kept.stored if kept.scene is scene else None
            if kept is None or stored is None or kept.edits != patch.edits:
                kept = analyse(scene, patch, limits, adapter, stored=stored, applied=applied)
                self._kept = kept
        return kept


class PatchedFrames:
    """The patched scene and its frame documents. The patched scene is kept while the scene
    and the patch's document stay the same, so playing it applies the patch once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: tuple[Scene, str, PatchedScene, tuple[BoxKey, ...]] | None = None

    def patched(
        self, scene: Scene, document: dict[str, object], patch: Patch
    ) -> tuple[PatchedScene, tuple[BoxKey, ...]]:
        """``apply_patch_with_keys(scene, patch)``, from the last call where nothing changed."""
        text = json.dumps(document, sort_keys=True, ensure_ascii=False)
        with self._lock:
            kept = self._kept
            if kept is None or kept[0] is not scene or kept[1] != text:
                patched, keys = apply_patch_with_keys(scene, patch)
                kept = (scene, text, patched, keys)
                self._kept = kept
        return kept[2], kept[3]

    def frame(
        self, scene: Scene, document: dict[str, object], patch: Patch, time_us: int
    ) -> dict[str, object]:
        """The frame document of ``scene`` with ``patch`` applied, at ``time_us``, with each
        box's key and a ``patch`` block: what the edits in effect did to the scene."""
        patched, keys = self.patched(scene, document, patch)
        body = frame_document(patched.scene, time_us, keys=keys)
        body["patch"] = {
            "patch_id": patch.patch_id,
            "entries": len(patch.history),
            "edits_in_effect": len(patch.edits),
            "edited": patched.edited,
            "added": patched.added,
            "deleted": patched.deleted,
            "keyframes": [
                {
                    "agent_id": mark.agent_id,
                    "track_id": mark.track_id,
                    "time_us": mark.time_us,
                    "box": {"row": mark.key.row}
                    if mark.key.added_by is None
                    else {"added_by": mark.key.added_by},
                }
                for mark in patched.keyframes
            ],
        }
        return body
