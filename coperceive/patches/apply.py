# SPDX-License-Identifier: Apache-2.0
"""Apply an annotation patch to a scene in memory.

``apply_patch`` never touches a file: it takes a :class:`Scene` and returns a new one.
A box is named by a key made of fields the scene has (see :class:`BoxKey`); a key that
fits no box, or more than one, stops the patch at that edit with an error. Nothing is
guessed. The same scene and the same patch always give the same result.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from coperceive.diagnostics import shared_objects
from coperceive.model import Agent, Annotation, BoxFrame, Scene
from coperceive.patches.format import (
    BoxKey,
    Edit,
    Patch,
    PatchError,
    counted,
    fingerprint,
    row_digest,
)
from coperceive.patches.propagate import pose_at
from coperceive.se3 import SE3


@dataclass(frozen=True, order=True)
class Keyframe:
    """A box marked as a keyframe by an edit in effect, and still present. ``key`` names it
    in a later edit, also where another box of the sample has the same track id."""

    agent_id: str
    track_id: str
    time_us: int
    key: BoxKey = field(default=BoxKey(), compare=False)


@dataclass(frozen=True)
class PatchedScene:
    """The result of a patch: the new scene and what the edits in effect did to it.

    Boxes keep the order of the scene's table, with added boxes after them in log
    order. ``edited`` counts the scene's own boxes that an edit changed and that are
    still present. ``scene.objects`` is the shared-id table of the new boxes.
    """

    scene: Scene
    keyframes: tuple[Keyframe, ...]
    added: int
    deleted: int
    edited: int


@dataclass
class _Box:
    box: Annotation
    row: str | None  # digest of the row in the scene's table; None for an added box
    added_by: str | None = None
    alive: bool = True
    keyframe: bool = False


class _Refused(Exception):
    pass


def apply_patch(scene: Scene, patch: Patch) -> PatchedScene:
    """Apply the edits in effect, in log order. Raises :class:`PatchError` when the
    patch belongs to another scene or another state of this one, and at the first edit
    that cannot be applied, naming the edit and the reason."""
    return apply_patch_with_keys(scene, patch)[0]


def apply_patch_with_keys(scene: Scene, patch: Patch) -> tuple[PatchedScene, tuple[BoxKey, ...]]:
    """:func:`apply_patch`, and the key that names each box of the result in a later edit.

    ``keys[i]`` names ``patched.scene.annotations[i]``: ``BoxKey(row=...)`` with the digest
    of its row in the scene's table for one of the scene's own boxes (the digest of the
    row as stored, also after edits changed the box), ``BoxKey(added_by=...)`` with the id
    of the edit that added it for an added box.
    """
    if patch.scene_id != scene.scene_id:
        raise PatchError(
            f"patch {patch.patch_id} belongs to scene {patch.scene_id!r}, and this is scene "
            f"{scene.scene_id!r}. Apply it to the scene it was made for."
        )
    rows = [row_digest(box) for box in scene.annotations]
    found = fingerprint(rows)
    if found != patch.annotations_sha256:
        raise PatchError(
            f"patch {patch.patch_id} was made for another state of scene {scene.scene_id!r}: "
            f"it records {counted(patch.annotation_count, 'box', 'boxes')} with fingerprint "
            f"{patch.annotations_sha256[:12]}, and the scene now has "
            f"{counted(len(rows), 'box', 'boxes')} with fingerprint {found[:12]}. "
            "The scene's boxes changed after the patch was started, "
            "for example because the scene was prepared again. Apply the patch to the scene "
            "it was made for, or start a new patch."
        )
    boxes = [_Box(box, row) for box, row in zip(scene.annotations, rows, strict=True)]
    samples: dict[tuple[str, int], list[_Box]] = {}
    for item in boxes:
        samples.setdefault((item.box.agent_id, item.box.time_us), []).append(item)
    agents = {agent.agent_id: agent for agent in scene.agents}
    for edit in patch.edits:
        try:
            agent = agents.get(edit.agent_id)
            if agent is None:
                names = ", ".join(sorted(agents))
                raise _Refused(f"the scene has no agent {edit.agent_id!r}. Its agents: {names}.")
            added = _apply(edit, agent, samples.setdefault((edit.agent_id, edit.time_us), []))
        except _Refused as reason:
            raise PatchError(f"edit {edit.id} ({edit.op}) cannot be applied: {reason}") from None
        if added is not None:
            boxes.append(added)
    alive = [item for item in boxes if item.alive]
    kept = tuple(item.box for item in alive)
    keys = tuple(
        BoxKey(added_by=item.added_by) if item.row is None else BoxKey(row=item.row)
        for item in alive
    )
    objects = shared_objects(kept)
    if set(objects) == set(scene.objects):
        objects = scene.objects
    patched = PatchedScene(
        scene=replace(scene, annotations=kept, objects=objects),
        keyframes=tuple(
            sorted(
                Keyframe(item.box.agent_id, item.box.track_id, item.box.time_us, key)
                for item, key in zip(alive, keys, strict=True)
                if item.keyframe and item.box.track_id is not None
            )
        ),
        added=sum(1 for item in boxes if item.alive and item.row is None),
        deleted=sum(1 for item in boxes if not item.alive and item.row is not None),
        edited=sum(
            1
            for item, original in zip(boxes, scene.annotations, strict=False)
            if item.alive and item.box is not original
        ),
    )
    return patched, keys


def find_box(
    scene: Scene, keys: Sequence[BoxKey], agent_id: str, time_us: int, key: BoxKey
) -> Annotation:
    """The one box of ``agent_id`` at ``time_us`` in a patched scene that ``key`` names, by
    the rules an edit follows; ``keys`` are :func:`apply_patch_with_keys`'. Raises
    :class:`PatchError` with an edit's own reason when no box, or more than one, fits."""
    sample = [
        _Box(box, name.row, name.added_by)
        for box, name in zip(scene.annotations, keys, strict=True)
        if box.agent_id == agent_id and box.time_us == time_us
    ]
    try:
        return _find(key, sample, _where(agent_id, time_us)).box
    except _Refused as reason:
        raise PatchError(str(reason)) from None


def _where(agent_id: str, time_us: int) -> str:
    return f"agent {agent_id} at {time_us} us"


def id_taken(agent_id: str, time_us: int, track_id: str) -> str:
    """The reason given where an added box would repeat a live box's track id."""
    return (
        f"{_where(agent_id, time_us)} already has a box with track id {track_id!r}, and a "
        "second one would make that id name two boxes. Change the existing box, or add the "
        "new one with another track id or with none."
    )


def _apply(edit: Edit, agent: Agent, sample: list[_Box]) -> _Box | None:
    """Apply one edit to the boxes of its agent and time. Returns the box an ``add`` made."""
    where = _where(edit.agent_id, edit.time_us)
    if edit.op == "add":
        if edit.track_id is not None and any(
            item.alive and item.box.track_id == edit.track_id for item in sample
        ):
            raise _Refused(id_taken(edit.agent_id, edit.time_us, edit.track_id))
        if edit.center is None or edit.size_lwh is None or edit.rotation is None:
            raise _Refused("an added box needs a centre, a rotation and a size.")
        if edit.category is None or edit.frame is None:
            raise _Refused("an added box needs a class and a frame.")
        if edit.frame is BoxFrame.BODY and pose_at(agent, edit.time_us) is None:
            raise _Refused(
                f"the box is given in the body frame, and agent {agent.agent_id} has no pose at "
                f"exactly {edit.time_us} us, so nothing could place it in the scene. Give it "
                "in the world frame, or at the time of one of the agent's pose samples."
            )
        added = _Box(
            Annotation(
                agent_id=edit.agent_id,
                time_us=edit.time_us,
                track_id=edit.track_id,
                category=edit.category,
                center=edit.center,
                size_lwh=edit.size_lwh,
                box_from_rpy=edit.rotation,
                frame=edit.frame,
            ),
            None,
            edit.id,
        )
        sample.append(added)
        return added
    if edit.box is None:
        raise _Refused("the edit names no box.")
    item = _find(edit.box, sample, where)
    box = item.box
    if edit.op == "delete":
        item.alive = False
    elif edit.op == "keyframe":
        if box.track_id is None:
            raise _Refused(
                "the box has no track id, and a keyframe anchors the interpolation along a "
                "track. Mark a box that has a track id."
            )
        item.keyframe = True
    elif edit.op == "clear_keyframe":
        if not item.keyframe:
            raise _Refused(
                "the box is not marked as a keyframe at this point of the log, so there is no "
                "mark to remove. Leave this edit out, or name the box that is marked."
            )
        item.keyframe = False
    elif edit.op == "set_size" and edit.size_lwh is not None:
        item.box = replace(box, size_lwh=edit.size_lwh)
    elif edit.op == "set_class" and edit.category is not None:
        item.box = replace(box, category=edit.category)
    elif edit.op == "set_center" and edit.center is not None:
        stored = _stored_from_edit(edit, box, agent)
        item.box = replace(box, center=edit.center if stored is None else stored.apply(edit.center))
    elif edit.op == "set_rotation" and edit.rotation is not None:
        stored = _stored_from_edit(edit, box, agent)
        turned = edit.rotation if stored is None else stored.compose(edit.rotation)
        item.box = replace(box, box_from_rpy=turned.translation(0.0, 0.0, 0.0))
    else:
        raise _Refused("the operation is unknown to this Coperceive, or its value is missing.")
    return None


def _find(key: BoxKey, sample: list[_Box], where: str) -> _Box:
    """The one live box the key names. Zero or several matches are refused."""
    alive = [item for item in sample if item.alive]
    if key.added_by is not None:
        hits = [item for item in alive if item.added_by == key.added_by]
        what = f"added by edit {key.added_by}"
    elif key.row is not None:
        hits = [item for item in alive if item.row == key.row]
        what = f"whose row digest is {key.row}"
    else:
        hits = [item for item in alive if item.box.track_id == key.track_id]
        what = f"with track id {key.track_id!r}"
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise _Refused(
            f"{where} has no box {what} (it has {counted(len(alive), 'box', 'boxes')}). Check "
            "the agent, the time and the box key; a box that an earlier edit deleted cannot be "
            "changed."
        )
    # Among several boxes, only one whose row digest no other shares can still be named.
    rows = [item.row or f"added by {item.added_by}" for item in hits]
    single = sorted(row for row in rows if rows.count(row) == 1)
    if not single:
        raise _Refused(
            f"{len(hits)} boxes of {where} are identical rows {what}, so no key can name "
            "one of them. Nothing was guessed; such boxes cannot be edited by a patch."
        )
    names = ", ".join(single)
    if len(single) < len(rows):
        names += " (the others are identical rows, which no key can name)"
    raise _Refused(
        f"{len(hits)} boxes of {where} have track id {key.track_id!r}, so the key is "
        f"ambiguous. Nothing was guessed. Name one box by its row digest: {names}."
    )


def _stored_from_edit(edit: Edit, box: Annotation, agent: Agent) -> SE3 | None:
    """The transform from the frame the edit's values are in to the frame the box is
    stored in. None when they are the same frame: the values are then stored as given."""
    if edit.frame is box.frame:
        return None
    pose = pose_at(agent, edit.time_us)
    if pose is None or edit.frame is None:
        raise _Refused(
            f"the value is in the {'world' if box.frame is BoxFrame.BODY else 'body'} frame, "
            f"the box is stored in the {box.frame.value} frame, and agent {agent.agent_id} has "
            f"no pose at exactly {edit.time_us} us to convert between them. Give the value in "
            f"the {box.frame.value} frame."
        )
    world_from_body = pose.world_from_body
    return world_from_body if box.frame is BoxFrame.WORLD else world_from_body.inverse()
