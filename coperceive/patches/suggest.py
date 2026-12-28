# SPDX-License-Identifier: Apache-2.0
"""The boxes a run predicted, offered as suggestions for the boxes of one agent at one sample.

A prediction is never ground truth by itself. :func:`suggest` reads the run and says, for
every box of the asked output at the sample, which box would be added to the patch or why
none can be; it changes nothing. :func:`suggestion_edits` turns the ones a person accepted
into ordinary ``add`` edits, each with a ``prediction`` that names the run, its model, the
row of ``boxes.parquet`` and the score.

A run records neither a fingerprint of the scenes it was made on nor its dataset
(``docs/spec/predictions.md``). So every row of the scene has to fit the scene as it is now,
by the checks of an import, and the answer says that nothing more was checked. A run that
records faults or added noise is refused: its boxes can be shifted by them, and the run does
not record by how much, so nothing could place them back.
"""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypeVar

from coperceive.adapters.paths import confine
from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import DEFAULT_CONFIG
from coperceive.evaluation.geometry import WorldBox, bev_iou, centre_distance_m
from coperceive.evaluation.predictions import (
    PredictionBox,
    RunMeta,
    read_boxes_with_digest,
    read_run_meta,
    validate_boxes,
)
from coperceive.evaluation.requirements import NO_NOISE, applied_faults
from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.patches.apply import PatchedScene
from coperceive.patches.format import BoxKey, Patch, PatchError, text_problem
from coperceive.patches.plan import add_edit
from coperceive.patches.propagate import in_world, propagate_to_agent

#: The BEV IoU from which a prediction counts as having a box already, unless the person
#: sets another: the overlap the evaluation asks of a match where it shows a single one.
DEFAULT_OVERLAP = DEFAULT_CONFIG.display_threshold
#: The most boxes of one output at one sample. They are compared pair by pair, so without a
#: bound a file with a million of them would keep the server busy for hours.
MAX_BOXES = 1000

_T = TypeVar("_T", str, int)


@dataclass(frozen=True)
class Ask:
    """Which predictions are asked for: the output ``agent_id`` and ``source`` of a run at
    ``time_us``, for the boxes of ``for_agent`` (None: the output's own agent). None in
    ``min_score`` and ``category`` keeps every score and class."""

    run_id: str
    agent_id: str
    source: str
    time_us: int
    for_agent: str | None = None
    min_score: float | None = None
    category: str | None = None
    overlap: float | None = None


@dataclass(frozen=True)
class Suggestion:
    """One predicted box. ``box`` is the one that would be added and ``world`` the same box
    in the world frame; ``reason`` says why it is not offered. ``iou`` is its largest BEV IoU
    with a box the agent has at the sample, and ``near`` names that box. From the overlap limit
    on, ``elsewhere`` names the label another agent has at this place, and ``twin`` is the row
    of an offered box with a higher score at this place, with the BEV IoU of the two."""

    row: int
    category: str
    score: float
    box: Annotation | None
    world: Annotation | None
    iou: float | None
    near: str | None
    reason: str | None
    elsewhere: str | None = None
    twin: tuple[int, float] | None = None


@dataclass(frozen=True)
class Suggestions:
    """Every box of the output at the sample, the highest score first. ``classes`` are those
    of the scene's own boxes, ``boxes_sha256`` the digest of the file the rows are from."""

    ask: Ask
    for_agent: str
    overlap: float
    model: str | None
    boxes_sha256: str
    classes: tuple[str, ...]
    notes: tuple[str, ...]
    places: tuple[Suggestion, ...]


def _number(value: float) -> str:
    # Nine digits tell every 32-bit score from its neighbours: 0.7 as one is 0.699999988.
    return f"{value:.9g}"


def _checked(ask: Ask, scene: Scene) -> tuple[str, float]:
    """The agent the boxes are for and the overlap limit, or why the question is refused."""
    names = [agent.agent_id for agent in scene.agents]
    target = ask.agent_id if ask.for_agent is None else ask.for_agent
    for agent_id in (ask.agent_id, target):
        if agent_id not in names:
            raise PatchError(
                f"the scene has no agent {agent_id!r}. Choose from: {', '.join(names)}."
            )
    # Compared and not converted: a whole number from JSON can be larger than every float.
    if ask.min_score is not None and not abs(ask.min_score) <= sys.float_info.max:
        raise PatchError("the minimum score must be a finite number. Leave it out to see all.")
    overlap = DEFAULT_OVERLAP if ask.overlap is None else ask.overlap
    if not 0.0 < overlap <= 1.0:
        raise PatchError("the overlap limit must be above 0 and at most 1 (a BEV IoU).")
    named = {"run id": ask.run_id, "source": ask.source, "agent id": ask.agent_id}
    for what, value in named.items():
        problem = text_problem(value)
        if problem is not None:
            raise PatchError(
                f"the {what} {value!r} cannot be recorded in a patch: it {problem}. Import the "
                "predictions again under another name."
            )
    return target, overlap


def _refuse_faults(root: Path, meta: RunMeta) -> bool:
    """Refuse a run made with faults or noise. True: the run records whether it was."""
    provenance: Mapping[str, object] = meta.provenance or {}
    path = confine(root, f"{meta.run_id}/perturbation.json")
    beside = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    recorded = [item for item in (provenance.get("perturbation"), beside) if item is not None]
    noise = provenance.get("eval_noise")
    faults = sorted({name for item in recorded for name in applied_faults(item)})
    what = None
    if any(not isinstance(item, Mapping) for item in recorded):
        what = "records a perturbation that is not an object, so nobody can tell what was changed"
    elif faults:
        more = ", ..." if len(faults) > 5 else ""
        what = f"was made with faults injected ({', '.join(faults[:5])}{more})"
    elif noise not in (None, NO_NOISE):
        what = f"was made with noise added to the model's inputs ({str(noise)[:60]!r})"
    if what is not None:
        raise PatchError(
            f"run {meta.run_id!r} {what}. That can shift its boxes, and the run does not record "
            "by how much, so they are not offered as labels. Choose a run made without faults."
        )
    return bool(recorded) or noise is not None


def _read(root: Path, scene: Scene, run_id: str) -> tuple[RunMeta, list[PredictionBox], str, bool]:
    """The run and its boxes of the scene, checked against the scene as it is now."""
    try:
        meta = read_run_meta(root, run_id)
        told = _refuse_faults(root, meta)
        boxes, digest = read_boxes_with_digest(root, run_id, scene.scene_id)
    except PatchError:
        raise
    except (CoperceiveError, OSError, ValueError, OverflowError, RecursionError) as error:
        raise PatchError(
            f"the predictions of run {run_id!r} cannot be read for this scene: {error}. Choose "
            "another run, or run or import this one again."
        ) from None
    try:
        validate_boxes(scene, meta, boxes)
    except CoperceiveError as error:
        raise PatchError(
            f"run {run_id!r} does not fit this scene as it is prepared now: {error}. It may have "
            "been made on another version of the scene or on another scene with the same id, or "
            "its files are damaged. Run the model on this scene again, or choose another run."
        ) from None
    return meta, list(boxes), digest, told


def _label(box: Annotation, key: BoxKey) -> str:
    track = "no track id" if box.track_id is None else f"track id {box.track_id}"
    added = "" if key.added_by is None else f", added by edit {key.added_by}"
    return f"{box.category} with {track}{added}"


def _footprint(world: Annotation) -> WorldBox:
    return WorldBox(world.center, world.size_lwh, world.box_from_rpy)


def _apart(a: WorldBox, b: WorldBox) -> bool:
    """Too far apart to touch at any yaw. It only saves time: the BEV IoU would be 0."""
    reach = math.hypot(*a.size_lwh[:2]) + math.hypot(*b.size_lwh[:2])
    return centre_distance_m(a, b) > reach


def _nearest(world: Annotation, live: Sequence[tuple[_T, WorldBox]]) -> tuple[float, _T] | None:
    """The live box with the largest BEV IoU, by the evaluation's own function."""
    mine = _footprint(world)
    found = [(bev_iou(mine, other), name) for name, other in live if not _apart(mine, other)]
    found = [item for item in found if item[0] > 0.0]  # also drops NaN, of absurdly large boxes
    return max(found, key=lambda item: item[0], default=None)


def _carried(
    scene: Scene, box: PredictionBox, target: str
) -> tuple[Annotation | None, Annotation | None, str | None]:
    """The box to add for ``target``, the same box in the world frame, and why there is none.

    For the output's own agent it is the row's numbers in the row's frame. For another
    agent it is :func:`propagate_to_agent`'s, stored in the frame the row is in.
    """
    try:
        own = Annotation(
            agent_id=box.agent_id,
            time_us=box.time_us,
            track_id=None,
            category=box.category,
            center=box.center,
            size_lwh=box.size_lwh,
            box_from_rpy=box.box_from_rpy,
            frame=box.frame,
        )
        world = in_world(scene, own)
        if target == box.agent_id:
            return own, world, None
        carried = propagate_to_agent(scene, own, target)
    except ValueError:
        return None, None, "its numbers are too large to place it in the scene."
    why = None if carried.reason is None else f"{carried.reason}."
    return carried.body if box.frame is BoxFrame.BODY else carried.world, world, why


def _with_twins(places: Sequence[Suggestion], limit: float) -> tuple[Suggestion, ...]:
    """Name, for each offered box, the one listed before it that it overlaps by the limit or
    more: two predictions of one object, of which only one is a missing label."""
    offered: list[tuple[int, WorldBox]] = []
    marked: list[Suggestion] = []
    for place in places:
        if place.reason is None and place.world is not None:
            twin = _nearest(place.world, offered)
            offered.append((place.row, _footprint(place.world)))
            if twin is not None and twin[0] >= limit:
                place = replace(place, twin=(twin[1], twin[0]))
        marked.append(place)
    return tuple(marked)


def suggest(
    patched: PatchedScene,
    keys: Sequence[BoxKey],
    patch: Patch,
    stored: Scene,
    root: Path,
    ask: Ask,
) -> Suggestions:
    """The run's boxes that answer ``ask``, for ``patched`` (``patch`` applied to ``stored``).

    A box is not offered when it is below the minimum score, of another class than the one
    asked for, already accepted for this agent, cannot be placed, or overlaps a box the agent
    has, of any class, with a BEV IoU of the limit or more. It is listed with that reason.
    An offered box says when another agent has a label at its place, or when it overlaps an
    offered one with a higher score, by the same limit.
    """
    scene = patched.scene
    target, limit = _checked(ask, scene)
    meta, boxes, digest, told = _read(root, scene, ask.run_id)
    if ask.source not in meta.source_names:
        raise PatchError(
            f"run {ask.run_id!r} has no source {ask.source!r}. Its sources: "
            f"{', '.join(sorted(meta.source_names)) or 'none'}."
        )
    output = (ask.agent_id, ask.source, ask.time_us)
    asked = [
        (row, box)
        for row, box in enumerate(boxes)
        if (box.agent_id, box.source, box.time_us) == output
    ]
    if len(asked) > MAX_BOXES:
        raise PatchError(
            f"run {ask.run_id!r} has {len(asked)} boxes of this output at this sample, and at "
            f"most {MAX_BOXES} can be compared with each other. Choose a run that keeps fewer, "
            "for example one made with non-maximum suppression or a higher score threshold."
        )
    live: list[tuple[str, WorldBox]] = []
    others: list[tuple[str, WorldBox]] = []
    alive: set[str | None] = set()
    for box, key in zip(scene.annotations, keys, strict=True):
        if box.time_us != ask.time_us:
            continue
        mine = box.agent_id == target
        if mine:
            alive.add(key.added_by)
        world = in_world(scene, box)
        if world is not None:
            name = _label(box, key) if mine else f"{box.agent_id} has a {_label(box, key)}"
            (live if mine else others).append((name, _footprint(world)))
    accepted = {
        edit.prediction.row: edit.id
        for edit in patch.edits
        if edit.prediction is not None
        and edit.id in alive
        and (edit.prediction.run_id, edit.prediction.boxes_sha256) == (ask.run_id, digest)
    }
    places: list[Suggestion] = []
    for row, box in asked:
        added, world, reason = _carried(scene, box, target)
        near = None if world is None else _nearest(world, live)
        seen = None if world is None else _nearest(world, others)
        elsewhere = None
        if seen is not None and seen[0] >= limit:
            elsewhere = f"{seen[1]} at this place (BEV IoU {seen[0]:.2f})"
        unusable = text_problem(box.category)
        if row in accepted:
            reason = f"already accepted, as edit {accepted[row]}."
        elif unusable is not None:
            reason = f"its class cannot be recorded in a patch: it {unusable}."
        elif ask.category is not None and box.category != ask.category:
            reason = f"its class is {box.category}, and you asked for {ask.category}."
        elif ask.min_score is not None and box.score < ask.min_score:
            reason = (
                f"its score {_number(box.score)} is below your minimum {_number(ask.min_score)}."
            )
        elif reason is None and near is not None and near[0] >= limit:
            reason = (
                f"{target} already has a box here: {near[1]}, BEV IoU {near[0]:.2f}, at or above "
                f"the limit {_number(limit)}. Raise the limit to be offered it."
            )
        iou, name = (None, None) if near is None else near
        kept = added if reason is None else None
        places.append(
            Suggestion(row, box.category, box.score, kept, world, iou, name, reason, elsewhere)
        )
    places.sort(key=lambda place: (-place.score, place.row))
    model = meta.model if text_problem(meta.model) is None else None
    return Suggestions(
        ask=ask,
        for_agent=target,
        overlap=limit,
        model=model,
        boxes_sha256=digest,
        classes=tuple(sorted({box.category for box in stored.annotations})),
        notes=_notes(ask, target, meta, model, told, len(scene.agents)),
        places=_with_twins(places, limit),
    )


def _notes(
    ask: Ask, target: str, meta: RunMeta, model: str | None, told: bool, agents: int
) -> tuple[str, ...]:
    """What the person has to know before accepting a box, because no check can tell."""
    notes = [
        "The run does not record which version of the scene it was made on, or its dataset. Only "
        "the scene id, the agents and the sample times were checked: compare each box with the "
        "points before you keep it."
    ]
    if not told:
        notes.append("The run does not say whether its inputs had faults or added noise.")
    if target != ask.agent_id:
        notes.append(
            f"These are boxes of {ask.agent_id}, carried to {target} by the two agents' poses. "
            f"{target} may not see the object."
        )
    elif agents > 1 or ask.source == "fused":
        notes.append(
            "A cooperative output can hold objects that only another agent sees, and the run does "
            f"not say which. {target} may not see every one of these boxes."
        )
    if model is None:
        why = "names no model" if meta.model == "" else "has a model name a patch may not hold"
        notes.append(f"The run {why}, so an accepted box records the run id without a model.")
    return tuple(notes)


def suggestion_edits(
    plan: Suggestions,
    accept: Sequence[tuple[int, str | None]],
    *,
    boxes_sha256: str,
    note: str | None = None,
) -> list[dict[str, object]]:
    """The ``add`` edits, without ids, of the accepted rows with the track id given for each
    (None: none). A row that cannot be added refuses the whole step. ``note`` goes on the
    first edit. ``boxes_sha256`` is the digest of the suggestions the person chose from."""
    if boxes_sha256 != plan.boxes_sha256:
        raise PatchError(
            f"the predictions of run {plan.ask.run_id!r} changed after the suggestions were "
            "read. Nothing was written. Ask for the suggestions again."
        )
    if not accept:
        raise PatchError("no suggestion was accepted. Nothing was written. Choose at least one.")
    rows = {place.row: place for place in plan.places}
    edits: dict[int, dict[str, object]] = {}
    for row, track_id in accept:
        place = rows.get(row)
        if place is None or row in edits:
            why = "is not one of these suggestions" if place is None else "is accepted twice"
            raise PatchError(f"row {row} {why}. Nothing was written. Ask for them again.")
        if place.box is None:
            raise PatchError(f"row {row} cannot be added: {place.reason} Nothing was written.")
        prediction: dict[str, object] = {
            "run_id": plan.ask.run_id,
            "model": plan.model,
            "agent_id": plan.ask.agent_id,
            "source": plan.ask.source,
            "boxes_sha256": plan.boxes_sha256,
            "row": row,
            "score": place.score,
        }
        edits[row] = {**add_edit(place.box), "track_id": track_id, "prediction": prediction}
    made = list(edits.values())
    if note is not None:
        made[0]["note"] = note
    return made
