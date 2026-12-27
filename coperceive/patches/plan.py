# SPDX-License-Identifier: Apache-2.0
"""What copying a box to other agents, or filling a track between two keyframes, would add.

A plan is made from a patched scene and changes nothing. It names every place that was
considered, one agent at one sample, with the box that would be added there or the reason
why none can be. The boxes are the ones of :mod:`coperceive.patches.propagate`:
:func:`~coperceive.patches.propagate.propagate_to_agent` for a copy and
:func:`~coperceive.patches.propagate.interpolate_track` for a fill. :func:`plan_edits`
gives the ``add`` edits of a plan, for :func:`coperceive.patches.files.append_step`.

Neither ever replaces a box: a place that already has a box with the track id is left as
it is, with the reason an ``add`` edit there would be refused with.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace

from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.patches.apply import PatchedScene, find_box, id_taken
from coperceive.patches.format import BoxKey, PatchError, counted
from coperceive.patches.propagate import (
    in_world,
    interpolate_track,
    no_pose,
    propagate_to_agent,
)

#: Datasets whose track ids do not name one object in every agent, or at every sample
#: (docs/geometry/conventions.md, V4R-10 and DAIR-15): the note a copy, or a fill, gives.
_COPY_NOTES = {
    "v2v4real": "In this dataset a track id comes from each vehicle's own file, so the same id "
    "in two agents can be two objects. The copies get no track id unless you keep it.",
    "dair-v2x-c": "In this dataset a track id is the place of a box in its sample's list, so it "
    "names no object. The copies get no track id unless you keep it.",
}
_FILL_NOTES = {
    "dair-v2x-c": "In this dataset a track id is the place of a box in its sample's list, so the "
    "same id at two samples can be two objects. Check that both keyframes are one object.",
}


@dataclass(frozen=True)
class Place:
    """One agent at one sample: the box that would be added there, or the ``reason`` why
    none can be."""

    agent_id: str
    time_us: int
    box: Annotation | None
    reason: str | None


@dataclass(frozen=True)
class Plan:
    """What a ``copy`` or a ``fill`` would add. ``track_id`` is the one the new boxes get;
    ``note`` says what to know about this dataset's track ids, or about two keyframes of
    different classes, when there is something."""

    action: str
    category: str
    track_id: str | None
    note: str | None
    places: tuple[Place, ...]


_Samples = dict[tuple[str, int], list[Annotation]]


def _samples(scene: Scene) -> _Samples:
    samples: _Samples = {}
    for box in scene.annotations:
        samples.setdefault((box.agent_id, box.time_us), []).append(box)
    return samples


def _place(samples: _Samples, box: Annotation) -> Place:
    """The place of a computed box: refused where the agent has a box that stands for it."""
    reason = None
    for other in samples.get((box.agent_id, box.time_us), []):
        if box.track_id is not None and other.track_id == box.track_id:
            reason = id_taken(box.agent_id, box.time_us, box.track_id)
            break
        if box.track_id is None and replace(other, track_id=None, visibility=None) == box:
            reason = (
                f"agent {box.agent_id} at {box.time_us} us already has a box with exactly these "
                "values. Nothing is added twice."
            )
            break
    return Place(box.agent_id, box.time_us, None if reason else box, reason)


def copy_plan(
    patched: PatchedScene,
    keys: Sequence[BoxKey],
    agent_id: str,
    time_us: int,
    key: BoxKey,
    *,
    keep_track_id: bool | None = None,
    dataset: str | None = None,
) -> Plan:
    """Copy the box that ``key`` names to every other agent of the scene, at its own time.

    Each copy is stored in the frame its box is stored in: the other agent's body frame for
    a body-frame box, the world frame for a world-frame box. An agent without a pose at
    exactly that time gets none. ``keep_track_id`` None keeps the id except in a ``dataset``
    (:func:`coperceive.seen_by.dataset_of`) whose ids are not shared between agents.
    """
    scene = patched.scene
    box = find_box(scene, keys, agent_id, time_us, key)
    others = [agent.agent_id for agent in scene.agents if agent.agent_id != agent_id]
    if not others:
        raise PatchError(
            f"the scene has no other agent than {agent_id}, so there is no agent to copy to."
        )
    note = None if box.track_id is None else _COPY_NOTES.get(dataset or "")
    keep = note is None if keep_track_id is None else keep_track_id
    track_id = box.track_id if keep else None
    samples = _samples(scene)
    places: list[Place] = []
    for other in others:
        carried = propagate_to_agent(scene, box, other)
        copied = carried.body if box.frame is BoxFrame.BODY else carried.world
        if copied is None:
            places.append(Place(other, time_us, None, carried.reason))
        else:
            places.append(_place(samples, replace(copied, track_id=track_id)))
    return Plan("copy", box.category, track_id, note, tuple(places))


def fill_plan(
    patched: PatchedScene,
    keys: Sequence[BoxKey],
    agent_id: str,
    track_id: str,
    start_us: int,
    end_us: int,
    *,
    dataset: str | None = None,
) -> Plan:
    """Fill the track of ``agent_id`` between two neighbouring keyframes in effect.

    Every sample of the scene strictly between them is a place; one where the agent has no
    pose, or already has a box of the track, gets none. The boxes are stored in the frame
    both keyframes are stored in, and in the world frame when those differ. They have the
    class of the first keyframe; ``note`` says so when the second has another one.
    """
    scene = patched.scene
    marks = [
        mark.time_us
        for mark in patched.keyframes
        if (mark.agent_id, mark.track_id) == (agent_id, track_id)
    ]
    for time_us in (start_us, end_us):
        if time_us not in marks:
            found = ", ".join(str(mark) for mark in marks) or "none"
            raise PatchError(
                f"the box with track id {track_id!r} of agent {agent_id} at {time_us} us is not "
                f"a keyframe (keyframes of this track, in us: {found}). Mark the box at each "
                "end of the gap as a keyframe first."
            )
    if start_us >= end_us:
        raise PatchError("the second keyframe must be later than the first.")
    between = [mark for mark in marks if start_us < mark < end_us]
    if between:
        raise PatchError(
            f"the track has another keyframe between these two, at {between[0]} us. Fill from "
            "one keyframe to the next one."
        )
    first, second = (
        find_box(scene, keys, agent_id, time_us, BoxKey(track_id=track_id))
        for time_us in (start_us, end_us)
    )
    if first.frame is not second.frame:
        start, end = in_world(scene, first), in_world(scene, second)
        if start is None or end is None:
            missing = no_pose(agent_id, start_us if start is None else end_us)
            raise PatchError(f"{missing}, so the keyframe there has no place in the world.")
        first, second = start, end
    try:
        boxes = interpolate_track(scene, first, second)
    except ValueError as error:
        raise PatchError(f"these keyframes cannot be filled between: {error}.") from None
    filled = {box.time_us: box for box in boxes}
    samples = _samples(scene)
    times = {pose.time_us for agent in scene.agents for pose in agent.poses}
    places = tuple(
        _place(samples, filled[time_us])
        if time_us in filled
        else Place(agent_id, time_us, None, no_pose(agent_id, time_us))
        for time_us in sorted(times)
        if start_us < time_us < end_us
    )
    if not places:
        raise PatchError(
            f"the scene has no sample between {start_us} us and {end_us} us, so there is "
            "nothing to fill."
        )
    notes = [_FILL_NOTES[dataset]] if dataset in _FILL_NOTES else []
    if first.category != second.category:
        notes.append(
            f"The later keyframe has class {second.category}; the new boxes get the class of "
            f"the first, {first.category}."
        )
    return Plan("fill", first.category, track_id, " ".join(notes) or None, places)


def _sentence(text: str) -> str:
    return text if text.endswith(".") else f"{text}."


def plan_edits(
    plan: Plan, *, agents: Collection[str] | None = None, note: str | None = None
) -> list[dict[str, object]]:
    """The ``add`` edits of a plan, without ids, in the plan's order. ``note`` goes on the
    first of them.

    ``agents`` names the agents to add to; one that cannot get a box refuses the whole
    step. Without it every place that can get a box does.
    """
    places = plan.places
    if agents is not None:
        unknown = sorted(set(agents) - {place.agent_id for place in places})
        if unknown:
            raise PatchError(
                f"{unknown[0]!r} is not another agent of the scene. Choose from: "
                f"{', '.join(place.agent_id for place in places)}. Nothing was written."
            )
        places = tuple(place for place in places if place.agent_id in agents)
        refused = [_sentence(place.reason) for place in places if place.reason is not None]
        if refused:
            raise PatchError(f"{' '.join(refused)} Nothing was written.")
    boxes = [place.box for place in places if place.box is not None]
    if not boxes:
        first = places[0].reason if places else None
        why = f" The first reason: {_sentence(first)}" if first else ""
        many = counted(len(places), "place", "places")
        raise PatchError(f"there is no box to add at {many}.{why} Nothing was written.")
    edits: list[dict[str, object]] = []
    for box in boxes:
        turn = box.box_from_rpy
        edits.append(
            {
                "entry": "edit",
                "op": "add",
                "agent_id": box.agent_id,
                "time_us": box.time_us,
                "frame": box.frame.value,
                "track_id": box.track_id,
                "category": box.category,
                "center": list(box.center),
                "rotation": [turn.qw, turn.qx, turn.qy, turn.qz],
                "size_lwh": list(box.size_lwh),
            }
        )
    if note is not None:
        edits[0]["note"] = note
    return edits
