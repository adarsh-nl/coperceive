# SPDX-License-Identifier: Apache-2.0
"""Copying a box to other agents and filling a track between keyframes: the plan, the step
of several edits in the patch log, and the app's routes for both.

Every number is made up for the test. Agent ``a`` turns 90 degrees to the left at (10, 0, 0)
and drives along world y; ``b`` hovers at (0, 0, 25) unturned; ``mast`` has two stamps only.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.diagnostics import shared_objects
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    Scene,
    StampedPose,
)
from coperceive.patches.apply import Keyframe, apply_patch, apply_patch_with_keys
from coperceive.patches.files import (
    PatchConflict,
    append_entry,
    append_step,
    create_patch,
    patch_location,
)
from coperceive.patches.format import (
    BoxKey,
    PatchError,
    check_patch,
    load_patch,
    new_patch,
    next_targets,
    read_document,
    row_digest,
)
from coperceive.patches.plan import Plan, copy_plan, fill_plan, plan_edits
from coperceive.patches.propagate import in_world, interpolate_track, propagate_to_agent
from coperceive.se3 import SE3
from coperceive.store import read_scene, write_scene
from fastapi.testclient import TestClient

SCENE = "plan-fixture"
CSRF = {"X-Coperceive-Request": "1"}
STEP = 100_000
LEVEL = SE3.identity()
SIZE = (4.0, 2.0, 1.5)


def _poses(times: tuple[int, ...], start: SE3, dy: float) -> tuple[StampedPose, ...]:
    return tuple(
        StampedPose(t, start.translation(start.tx, start.ty + dy * t / STEP, start.tz))
        for t in times
    )


def _box(
    agent_id: str,
    time_us: int,
    track_id: str | None,
    center: tuple[float, float, float],
    frame: BoxFrame = BoxFrame.BODY,
    rotation: SE3 = LEVEL,
) -> Annotation:
    return Annotation(agent_id, time_us, track_id, "car", center, SIZE, rotation, 0.5, frame)


def _scene() -> Scene:
    turned = SE3.from_rpy_deg(0.0, 0.0, 90.0).translation(10.0, 0.0, 0.0)
    hover = LEVEL.translation(0.0, 0.0, 25.0)
    pole = LEVEL.translation(-20.0, 5.0, 4.0)
    every = tuple(range(0, 5 * STEP, STEP))
    agents = (
        Agent("a", AgentType.VEHICLE, _poses(every, turned, 1.0)),
        Agent("b", AgentType.UAV, _poses((0, STEP, 250_000, 4 * STEP), hover, 0.0)),
        Agent("mast", AgentType.INFRASTRUCTURE, _poses((0, 4 * STEP), pole, 0.0)),
    )
    boxes = (
        _box("a", 0, "7", (2.0, 1.0, 0.0)),
        _box("a", 3 * STEP, "7", (2.5, 1.0, 0.0)),
        _box("a", 4 * STEP, "7", (6.0, 5.0, 0.0), rotation=SE3.from_rpy_deg(0.0, 0.0, 40.0)),
        _box("a", STEP, None, (5.0, 0.0, 0.0)),
        _box("b", 0, "7", (9.0, 2.0, -25.0)),
        _box("b", STEP, "9", (1.0, 2.0, 0.5), BoxFrame.WORLD),
    )
    clock = Clock("us", "synthetic, 10 Hz")
    return Scene(SCHEMA_VERSION, SCENE, "ENU", clock, agents, (), boxes, shared_objects(boxes))


def _edit(op: str, agent_id: str, time_us: int, **fields: object) -> dict[str, Any]:
    return {"entry": "edit", "op": op, "agent_id": agent_id, "time_us": time_us, **fields}


def _document(scene: Scene, *log: dict[str, Any]) -> dict[str, Any]:
    document = cast(dict[str, Any], new_patch(scene, "review-1"))
    document["log"] = [{"id": f"e{n}", **entry} for n, entry in enumerate(log, start=1)]
    return document


KEY_7: dict[str, object] = {"track_id": "7"}
MARKS = tuple(_edit("keyframe", "a", t, box=KEY_7) for t in (0, 4 * STEP))
GONE = _edit("delete", "a", 3 * STEP, box=KEY_7)


def _copy(scene: Scene, *log: dict[str, Any], at: tuple[str, int, str], **options: Any) -> Plan:
    patched, keys = apply_patch_with_keys(scene, load_patch(_document(scene, *log)))
    agent_id, time_us, track_id = at
    return copy_plan(patched, keys, agent_id, time_us, BoxKey(track_id=track_id), **options)


def _fill(
    scene: Scene,
    *log: dict[str, Any],
    start: int = 0,
    end: int = 4 * STEP,
    track: str = "7",
    **options: Any,
) -> Plan:
    patched, keys = apply_patch_with_keys(scene, load_patch(_document(scene, *log)))
    return fill_plan(patched, keys, "a", track, start, end, **options)


def _refused(run: Any) -> str:
    with pytest.raises(PatchError) as caught:
        run()
    return str(caught.value)


def _reasons(plan: Plan) -> dict[tuple[str, int], str | None]:
    return {(place.agent_id, place.time_us): place.reason for place in plan.places}


# --- the copy plan --------------------------------------------------------------------------


def test_a_copy_is_propagate_to_agents_box_for_every_agent_that_can_have_one() -> None:
    scene = _scene()
    plan = _copy(scene, at=("a", 4 * STEP, "7"))
    source = scene.annotations[2]
    assert (plan.action, plan.category, plan.track_id, plan.note) == ("copy", "car", "7", None)
    assert [place.agent_id for place in plan.places] == ["b", "mast"]
    for place in plan.places:
        assert place.reason is None
        assert place.box == propagate_to_agent(scene, source, place.agent_id).body
    # By hand: a stands at (10, 4, 0) turned 90 degrees, so its (6, 5, 0) is (5, 10, 0) in the
    # world and (5, 10, -25) seen from b; the box's own 40 degrees make 130 in the world.
    in_b = cast(Annotation, plan.places[0].box)
    assert in_b.center == pytest.approx((5.0, 10.0, -25.0), abs=1e-12)
    assert in_b.frame is BoxFrame.BODY and in_b.visibility is None
    turn = SE3.from_rpy_deg(0.0, 0.0, 130.0)
    assert (in_b.box_from_rpy.qw, in_b.box_from_rpy.qz) == pytest.approx((turn.qw, turn.qz))


def test_an_agent_with_the_track_or_without_a_pose_gets_no_copy_and_the_reason() -> None:
    scene = _scene()
    at_zero = _reasons(_copy(scene, at=("a", 0, "7")))
    assert at_zero[("mast", 0)] is None
    # The very reason that an add edit there is refused with.
    add = {**_edit("add", "b", 0, frame="world", category="car"), **KEY_7}
    add.update(center=[0, 0, 0], rotation=[1, 0, 0, 0], size_lwh=[1, 1, 1])
    refusal = _refused(lambda: apply_patch(scene, load_patch(_document(scene, add))))
    assert refusal == f"edit e1 (add) cannot be applied: {at_zero[('b', 0)]}"

    later = _reasons(_copy(scene, at=("a", 3 * STEP, "7")))
    assert later == {
        ("b", 3 * STEP): "no pose: agent b has no pose at exactly 300000 us",
        ("mast", 3 * STEP): "no pose: agent mast has no pose at exactly 300000 us",
    }


def test_a_world_box_is_copied_with_the_same_world_numbers_and_an_edited_box_as_edited() -> None:
    scene = _scene()
    move = _edit("set_center", "b", STEP, box={"track_id": "9"}, frame="world", center=[3, 4, 5])
    plan = _copy(scene, move, at=("b", STEP, "9"))
    copied = next(place.box for place in plan.places if place.agent_id == "a")
    assert copied is not None and copied.frame is BoxFrame.WORLD
    assert (copied.center, copied.agent_id, copied.time_us) == ((3.0, 4.0, 5.0), "a", STEP)


@pytest.mark.parametrize("dataset", ["v2v4real", "dair-v2x-c"])
def test_ids_that_are_not_shared_between_agents_are_dropped_unless_kept(dataset: str) -> None:
    scene = _scene()
    dropped = _copy(scene, at=("a", 4 * STEP, "7"), dataset=dataset)
    assert dropped.track_id is None and "no track id unless you keep it" in (dropped.note or "")
    assert all(place.box is not None and place.box.track_id is None for place in dropped.places)
    kept = _copy(scene, at=("a", 4 * STEP, "7"), dataset=dataset, keep_track_id=True)
    assert kept.track_id == "7" and kept.note == dropped.note
    assert _copy(scene, at=("a", 4 * STEP, "7"), dataset="v2xset").track_id == "7"
    assert _copy(scene, at=("a", 4 * STEP, "7"), keep_track_id=False).track_id is None


def test_a_copy_without_a_track_id_is_not_added_twice() -> None:
    scene = _scene()
    first = _copy(scene, at=("a", 4 * STEP, "7"), keep_track_id=False)
    again = _copy(scene, *plan_edits(first), at=("a", 4 * STEP, "7"), keep_track_id=False)
    assert [place.box for place in again.places] == [None, None]
    assert "already has a box with exactly these values" in (again.places[0].reason or "")


def test_a_box_that_no_key_names_and_a_scene_of_one_agent_are_refused() -> None:
    scene = _scene()
    assert "has no box with track id 'x'" in _refused(lambda: _copy(scene, at=("a", 0, "x")))
    alone = replace(scene, agents=scene.agents[:1], annotations=scene.annotations[:4], objects=())
    assert "no other agent than a" in _refused(lambda: _copy(alone, at=("a", 0, "7")))


# --- the fill plan --------------------------------------------------------------------------


def test_a_fill_is_interpolate_tracks_boxes_and_names_what_it_leaves() -> None:
    scene = _scene()
    plan = _fill(scene, *MARKS)
    boxes = {box.time_us: box for box in interpolate_track(scene, *scene.annotations[0:3:2])}
    assert sorted(boxes) == [STEP, 2 * STEP, 3 * STEP]
    by_time = {place.time_us: place for place in plan.places}
    assert sorted(by_time) == [STEP, 2 * STEP, 250_000, 3 * STEP]
    for time_us in (STEP, 2 * STEP):
        assert (by_time[time_us].box, by_time[time_us].reason) == (boxes[time_us], None)
    # b's own stamp, and a's sample that already has the track.
    assert by_time[250_000].reason == "no pose: agent a has no pose at exactly 250000 us"
    assert "agent a at 300000 us already has a box with track id '7'" in str(
        by_time[3 * STEP].reason
    )
    # By hand, halfway: the keyframes are at (9, 2, 0) and (5, 10, 0) in the world, yaw 90 and
    # 130, so the box is at (7, 6, 0) with yaw 110.
    middle = in_world(scene, cast(Annotation, by_time[2 * STEP].box))
    assert middle is not None
    assert middle.center == pytest.approx((7.0, 6.0, 0.0), abs=1e-12)
    turn = SE3.from_rpy_deg(0.0, 0.0, 110.0)
    assert (middle.box_from_rpy.qw, middle.box_from_rpy.qz) == pytest.approx((turn.qw, turn.qz))
    emptied = _fill(scene, GONE, *MARKS)  # the sample is free once its box is deleted
    assert {p.time_us: p.box for p in emptied.places}[3 * STEP] == boxes[3 * STEP]


def test_keyframes_stored_in_two_frames_are_filled_between_in_the_world_frame() -> None:
    scene = _scene()
    end = replace(scene.annotations[2], track_id=None)
    scene = replace(scene, annotations=(*scene.annotations[:1], end), objects=())
    added = _edit("add", "a", 4 * STEP, frame="world", category="car", track_id="7")
    added.update(center=[5, 10, 0], rotation=[1, 0, 0, 0], size_lwh=list(SIZE))
    plan = _fill(scene, added, *MARKS)
    half = {place.time_us: place.box for place in plan.places}[2 * STEP]
    assert half is not None and half.frame is BoxFrame.WORLD
    assert half.center == pytest.approx((7.0, 6.0, 0.0), abs=1e-12)


def test_a_fill_that_the_keyframes_do_not_allow_is_refused_with_what_to_do() -> None:
    scene = _scene()
    unmarked = _refused(lambda: _fill(scene, MARKS[0]))
    assert "at 400000 us is not a keyframe (keyframes of this track, in us: 0)" in unmarked
    assert "as a keyframe first" in unmarked
    assert "later than the first" in _refused(lambda: _fill(scene, *MARKS, start=4 * STEP, end=0))
    between = _edit("keyframe", "a", 3 * STEP, box=KEY_7)
    stopped = _refused(lambda: _fill(scene, *MARKS, between))
    assert "another keyframe between these two, at 300000 us" in stopped
    neighbours = _refused(lambda: _fill(scene, *MARKS, between, start=3 * STEP))
    assert "no sample between 300000 us and 400000 us" in neighbours
    twin = replace(scene.annotations[0], center=(0.0, 0.0, 0.0))
    doubled = replace(scene, annotations=(*scene.annotations, twin))
    marks = _edit("keyframe", "a", 0, box={"row": row_digest(twin)}), MARKS[1]
    assert "Name one box by its row digest" in _refused(lambda: _fill(doubled, *marks))
    # Where a track id names no object over time, the plan says so.
    assert "can be two objects" in (_fill(scene, *MARKS, dataset="dair-v2x-c").note or "")
    assert _fill(scene, *MARKS, dataset="v2v4real").note is None


def test_keyframes_of_two_classes_give_the_first_class_and_the_plan_says_so() -> None:
    scene = _scene()
    changed = _edit("set_class", "a", 4 * STEP, box=KEY_7, category="van")
    said = "The later keyframe has class van; the new boxes get the class of the first, car."
    plan = _fill(scene, changed, *MARKS)
    assert (plan.category, plan.note) == ("car", said)
    assert {place.box.category for place in plan.places if place.box is not None} == {"car"}
    both = _fill(scene, changed, *MARKS, dataset="dair-v2x-c").note or ""
    assert "can be two objects" in both and both.endswith(f" {said}")


def test_a_keyframe_carries_the_key_of_its_own_box_among_boxes_of_one_track_id() -> None:
    scene = _scene()
    twin = replace(scene.annotations[0], center=(0.0, 0.0, 0.0))
    doubled = replace(scene, annotations=(*scene.annotations, twin))
    key = {"row": row_digest(twin)}
    # Changed after it was marked: the key stays the digest of the row in the scene's table.
    log = _edit("keyframe", "a", 0, box=key), _edit("set_class", "a", 0, box=key, category="van")
    patched, keys = apply_patch_with_keys(doubled, load_patch(_document(doubled, *log)))
    assert patched.keyframes == (Keyframe("a", "7", 0),)
    assert patched.keyframes[0].key == BoxKey(row=row_digest(twin)) == keys[-1]


def test_the_edits_of_a_plan_put_exactly_its_boxes_into_the_scene() -> None:
    scene = _scene()
    for log, plan in (
        ((), _copy(scene, at=("a", 4 * STEP, "7"))),
        (MARKS, _fill(scene, *MARKS)),
    ):
        edits = plan_edits(plan, note="checked against the points")
        assert [edit.get("note") for edit in edits][:2] == ["checked against the points", None]
        document = json.loads(json.dumps(_document(scene, *log, *edits)))  # as the file holds it
        patched = apply_patch(scene, load_patch(document))
        assert patched.scene.annotations[: len(scene.annotations)] == scene.annotations
        expected = tuple(place.box for place in plan.places if place.box is not None)
        assert patched.scene.annotations[len(scene.annotations) :] == expected


def test_only_the_agents_asked_for_get_a_copy_and_one_that_cannot_refuses_all() -> None:
    plan = _copy(_scene(), at=("a", 0, "7"))
    assert [edit["agent_id"] for edit in plan_edits(plan, agents=["mast"])] == ["mast"]
    both = _refused(lambda: plan_edits(plan, agents=["mast", "b"]))
    assert both.startswith("agent b at 0 us already has a box") and both.endswith("written.")
    assert "'a' is not another agent" in _refused(lambda: plan_edits(plan, agents=["a"]))
    assert "no box to add at 0 places" in _refused(lambda: plan_edits(plan, agents=[]))
    nobody = _copy(_scene(), at=("a", 3 * STEP, "7"))
    assert "The first reason: no pose: agent b" in _refused(lambda: plan_edits(nobody))


# --- a step of several edits in the log -----------------------------------------------------


def _grouped(*groups: str | None) -> list[dict[str, Any]]:
    """Keyframe marks e1, e2, ... with the groups given; "undo" and "redo" are those entries."""
    log: list[dict[str, Any]] = []
    for number, group in enumerate(groups, start=1):
        if group in ("undo", "redo"):
            log.append({"id": f"e{number}", "entry": group})
            continue
        entry = {"id": f"e{number}", **_edit("keyframe", "a", 0, box=KEY_7)}
        log.append(entry if group is None else {**entry, "group": group})
    return log


def test_one_undo_takes_a_whole_step_back_and_one_redo_puts_it_back() -> None:
    document = _document(_scene())
    document["log"] = _grouped(None, "e2", "e2", "e2", "undo", "redo", "undo", "undo")
    for length, effect, targets in (
        (4, ["e1", "e2", "e3", "e4"], ("e2", None)),
        (5, ["e1"], ("e1", "e2")),
        (6, ["e1", "e2", "e3", "e4"], ("e2", None)),
        (7, ["e1"], ("e1", "e2")),
        (8, [], (None, "e1")),
    ):
        patch = load_patch({**document, "log": document["log"][:length]})
        assert [edit.id for edit in patch.edits] == effect
        assert next_targets(patch.history) == targets
        states = {row.id: row.state for row in patch.history if row.entry == "edit"}
        assert all((state == "applied") == (name in effect) for name, state in states.items())
    history = load_patch(document).history
    assert [row.target for row in history[4:]] == ["e2", "e2", "e2", "e1"]


def test_two_steps_next_to_each_other_stay_two_steps() -> None:
    document = _document(_scene())
    document["log"] = _grouped("e1", "e1", "e3", "e3", None, "undo", "undo")
    patch = load_patch(document)
    assert [edit.id for edit in patch.edits] == ["e1", "e2"]
    assert next_targets(patch.history) == ("e1", "e3")


@pytest.mark.parametrize(
    "groups",
    [
        ("e9",),  # no such edit
        ("e1", None, "e1"),  # an edit in between
        ("e1", "undo", "e1"),  # an undo in between
        (None, "e1"),  # the edit before it is not in a step
    ],
)
def test_a_group_that_does_not_continue_the_edit_before_it_is_refused(groups: Any) -> None:
    document = _document(_scene())
    document["log"] = _grouped(*groups)
    problems = check_patch(document)
    assert len(problems) == 1 and problems[0].startswith(f"$.log[{len(groups) - 1}].group: ")
    assert "the group of the edit directly before it" in problems[0]


def test_only_an_edit_takes_a_group_and_it_is_an_id() -> None:
    document = _document(_scene())
    document["log"] = [*_grouped(None), {"id": "u2", "entry": "undo", "group": "u2"}]
    assert check_patch(document) == ["$.log[1].group: is not part of an annotation patch"]
    document["log"] = [{**_grouped(None)[0], "group": 1}]
    assert [problem.split(":")[0] for problem in check_patch(document)] == ["$.log[0].group"]


def test_a_mark_is_removed_by_clear_keyframe_and_only_where_there_is_one() -> None:
    scene = _scene()
    clear = _edit("clear_keyframe", "a", 0, box=KEY_7)
    patched = apply_patch(scene, load_patch(_document(scene, *MARKS, clear)))
    assert patched.keyframes == (Keyframe("a", "7", 4 * STEP),)
    assert patched.scene.annotations == scene.annotations
    undone = _document(scene, *MARKS, clear, {"entry": "undo"})
    assert len(apply_patch(scene, load_patch(undone)).keyframes) == 2
    for log in ((clear,), (*MARKS, clear, clear)):
        refusal = _refused(lambda log=log: apply_patch(scene, load_patch(_document(scene, *log))))
        assert "is not marked as a keyframe at this point of the log" in refusal


# --- the writer -----------------------------------------------------------------------------


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _log(path: Path) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], cast(dict[str, Any], read_document(path))["log"])


def test_a_step_is_written_whole_or_not_at_all(tmp_path: Path) -> None:
    scene = _scene()
    path = create_patch(tmp_path, scene, "review-1")
    one = append_step(tmp_path, scene, "review-1", [MARKS[0]], expected_entries=0)[1]
    assert one.history[0].group is None
    # One edit is written as before there were steps: the same keys in the same order.
    assert list(_log(path)[0].items()) == list({"id": "e1", **MARKS[0]}.items())
    append_step(tmp_path, scene, "review-1", [MARKS[1], GONE], expected_entries=1)
    assert [(entry["id"], entry.get("group")) for entry in _log(path)] == [
        ("e1", None),
        ("e2", "e2"),
        ("e3", "e2"),
    ]
    before = _sha(path)
    again = [MARKS[0], GONE]  # the second cannot be applied: its box is deleted
    text = _refused(lambda: append_step(tmp_path, scene, "review-1", again, expected_entries=3))
    assert text.startswith("edit e5 (delete) cannot be applied") and "Nothing was added" in text
    bad = [MARKS[0], {**MARKS[1], "note": "from /data/labels"}]
    text = _refused(lambda: append_step(tmp_path, scene, "review-1", bad, expected_entries=3))
    assert text.startswith("the 2 edits were not added to patch review-1: edit 2 of 2: note: ")
    with pytest.raises(PatchConflict, match="its log has 3 entries"):
        append_step(tmp_path, scene, "review-1", [MARKS[0]], expected_entries=1)
    for wrong in ([], [{"entry": "undo"}], [{**MARKS[0], "group": "e4"}]):
        assert "one or more edits" in _refused(
            lambda wrong=wrong: append_step(tmp_path, scene, "review-1", wrong, expected_entries=3)
        )
    assert _sha(path) == before
    assert [item.name for item in path.parent.iterdir()] == ["review-1.json"]


def test_check_history_names_the_step_of_an_edit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scene = _scene()
    write_scene(scene, tmp_path / SCENE)
    path = create_patch(tmp_path, scene, "review-1")
    append_entry(tmp_path, scene, "review-1", GONE, expected_entries=0)
    append_step(tmp_path, scene, "review-1", MARKS, expected_entries=1)
    append_entry(tmp_path, scene, "review-1", {"entry": "undo"}, expected_entries=3)
    main(["patches", "check", str(path), "--scenes", str(tmp_path), "--history"])
    lines = capsys.readouterr().out.splitlines()
    assert "1 edit in effect, 2 undone" in lines[0]
    assert lines[1:5] == [
        "  e1  edit  delete applied",
        "  e2  edit  keyframe undone (step e2)",
        "  e3  edit  keyframe undone (step e2)",
        "  u4  undo  of e2",
    ]


# --- the routes -----------------------------------------------------------------------------


def _client(
    scenes: Path,
    *,
    adapter: str | None = "fixture",
    world_frame: str = "ENU",
    token: str | None = None,
) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, text and JSON.
    scene = replace(_scene(), world_frame=world_frame)
    write_scene(scene, scenes / SCENE)
    marker: dict[str, object] = {"scene_id": SCENE, "schema_version": SCHEMA_VERSION}
    if adapter is not None:
        marker["adapter"] = adapter
    (scenes / SCENE / "COMPLETE.json").write_text(json.dumps(marker), encoding="utf-8")
    create_patch(scenes, scene, "review-1")
    return TestClient(create_app(root=scenes, token=token))


BASE = f"/api/scenes/{SCENE}/patches/review-1"
COPY = {"agent_id": "a", "time_us": 4 * STEP}
FILL = {"agent_id": "a", "track_id": "7", "start_us": 0, "end_us": 4 * STEP}


def _ok(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _post(client: Any, what: str, expected: int, body: dict[str, Any]) -> Any:
    payload = {"expected_entries": expected, **body}
    return client.post(f"{BASE}/{what}", json=payload, headers=CSRF)


def test_the_copy_routes_show_the_plan_write_the_chosen_copies_and_undo_them_at_once(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    path = patch_location(tmp_path, SCENE, "review-1")
    scene = read_scene(tmp_path / SCENE, points=False)
    row = {"row": row_digest(scene.annotations[2])}
    before = _sha(path)
    plan = _ok(client.get(f"{BASE}/copies", params={**COPY, **row}))
    assert plan == {
        "scene_id": SCENE,
        "patch_id": "review-1",
        "entries": 0,
        "action": "copy",
        "category": "car",
        "track_id": "7",
        "note": None,
        "places": [
            {"agent_id": "b", "time_us": 4 * STEP, "reason": None},
            {"agent_id": "mast", "time_us": 4 * STEP, "reason": None},
        ],
    }
    assert _sha(path) == before  # showing the plan writes nothing

    body = {**COPY, "box": row, "agents": ["b", "mast"], "keep_track_id": True, "note": "both"}
    done = _ok(_post(client, "copies", 0, body))
    assert (done["entries"], done["undo_target"]) == (2, "e1")
    log = _log(path)
    assert [entry["group"] for entry in log] == ["e1", "e1"]
    assert [entry.get("note") for entry in log] == ["both", None]
    patched = apply_patch(scene, load_patch(read_document(path)))
    assert patched.scene.annotations[-2:] == tuple(
        propagate_to_agent(scene, scene.annotations[2], agent_id).body for agent_id in ("b", "mast")
    )
    undone = _ok(_post(client, "undo", 2, {}))
    assert undone["history"][-1] == {
        "entry": {"id": "u3", "entry": "undo"},
        "state": None,
        "target": "e1",
    }
    assert (undone["edits_in_effect"], undone["undone"]) == (0, 2)
    assert apply_patch(scene, load_patch(read_document(path))).scene == scene
    assert _ok(_post(client, "redo", 3, {}))["edits_in_effect"] == 2


def test_the_fill_routes_show_the_plan_and_fill_the_samples_that_are_free(tmp_path: Path) -> None:
    client = _client(tmp_path)
    path = patch_location(tmp_path, SCENE, "review-1")
    scene = read_scene(tmp_path / SCENE, points=False)
    early = client.get(f"{BASE}/fills", params=FILL)
    assert early.status_code == 400 and "as a keyframe first" in early.json()["detail"]
    for number, mark in enumerate(MARKS):
        edit = {key: value for key, value in mark.items() if key != "entry"}
        _ok(_post(client, "entries", number, edit))
    plan = _ok(client.get(f"{BASE}/fills", params=FILL))
    assert (plan["entries"], plan["action"]) == (2, "fill")
    free = [place["time_us"] for place in plan["places"] if place["reason"] is None]
    assert free == [STEP, 2 * STEP]
    done = _ok(_post(client, "fills", 2, FILL))
    assert (done["entries"], done["undo_target"]) == (4, "e3")
    patched = apply_patch(scene, load_patch(read_document(path)))
    boxes = interpolate_track(scene, scene.annotations[0], scene.annotations[2])
    assert patched.scene.annotations[-2:] == boxes[:2]
    full = _post(client, "fills", 4, FILL)
    assert full.status_code == 400 and "there is no box to add" in full.json()["detail"]
    clear = {"op": "clear_keyframe", "agent_id": "a", "time_us": 0, "box": KEY_7}
    _ok(_post(client, "entries", 4, clear))
    frame = _ok(client.get(f"{BASE}/frame?time_us=0"))
    row = {"row": row_digest(scene.annotations[2])}
    assert frame["patch"]["keyframes"] == [
        {"agent_id": "a", "track_id": "7", "time_us": 4 * STEP, "box": row}
    ]


def test_a_plan_made_for_an_older_log_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    client = _client(tmp_path)
    path = patch_location(tmp_path, SCENE, "review-1")
    body = {**COPY, "box": KEY_7, "agents": ["b"], "keep_track_id": True}
    _ok(_post(client, "copies", 0, body))
    before = _sha(path)
    # The same request again: a conflict, not "b already has this box".
    stale = _post(client, "copies", 0, body)
    assert stale.status_code == 409 and "its log has 1 entry" in stale.json()["detail"]
    assert _post(client, "fills", 0, FILL).status_code == 409
    again = _post(client, "copies", 1, body)
    assert again.status_code == 400 and "already has a box with track id" in again.text
    for wrong, status in (
        ({**body, "keep_track_id": "yes"}, 422),
        ({**body, "agents": "b"}, 422),
        ({**body, "path": "x"}, 422),
        ({**body, "box": {}}, 400),
        ({**body, "agents": ["mast"], "note": "from /data/labels"}, 400),
    ):
        assert _post(client, "copies", 1, wrong).status_code == status, wrong
    two_keys = client.get(f"{BASE}/copies", params={**COPY, "track_id": "7", "added_by": "e1"})
    assert two_keys.status_code == 400 and "exactly one of" in two_keys.json()["detail"]
    assert _sha(path) == before


def test_the_plan_reads_the_datasets_adapter_from_the_scene(tmp_path: Path) -> None:
    client = _client(tmp_path, adapter="v2v4real")
    asked = {**COPY, "track_id": "7"}
    plan = _ok(client.get(f"{BASE}/copies", params=asked))
    assert plan["track_id"] is None and "own file" in plan["note"]
    kept = _ok(client.get(f"{BASE}/copies", params={**asked, "keep_track_id": "true"}))
    assert kept["track_id"] == "7"


@pytest.mark.parametrize("adapter", [None, "my-own-adapter"])
def test_the_world_frame_names_the_dataset_where_the_marker_does_not(
    tmp_path: Path, adapter: str | None
) -> None:
    """As in the scene summary: a scene of these two datasets is known by its world frame
    when COMPLETE.json has no adapter, or one that Coperceive does not know."""
    asked = {**COPY, "track_id": "7"}
    for world_frame, said in (
        ("v2v4real-world", "own file"),
        ("dair-v2x-c-world", "names no object"),
    ):
        root = tmp_path / world_frame
        client = _client(root, adapter=adapter, world_frame=world_frame)
        summary = _ok(client.get(f"/api/scenes/{SCENE}"))
        assert summary["seen_by"]["dataset"] == world_frame.removesuffix("-world")
        plan = _ok(client.get(f"{BASE}/copies", params=asked))
        assert plan["track_id"] is None and said in plan["note"], world_frame
        for number, mark in enumerate(MARKS):
            edit = {key: value for key, value in mark.items() if key != "entry"}
            _ok(_post(client, "entries", number, edit))
        note = _ok(client.get(f"{BASE}/fills", params=FILL))["note"]
        if world_frame == "dair-v2x-c-world":
            assert "can be two objects" in note
        else:
            assert note is None
    # A frame that several datasets share names none, so the id is kept.
    client = _client(tmp_path / "shared", adapter=adapter, world_frame="carla-map")
    assert _ok(client.get(f"{BASE}/copies", params=asked))["track_id"] == "7"


def test_the_plan_routes_need_the_servers_token(tmp_path: Path) -> None:
    client = _client(tmp_path, token="made-up-token")
    for what in ("copies", "fills"):
        assert client.get(f"{BASE}/{what}").status_code == 401
        assert client.post(f"{BASE}/{what}", json={}, headers=CSRF).status_code == 401
        allowed = {"Authorization": "Bearer made-up-token"}
        assert client.post(f"{BASE}/{what}", json={}, headers=allowed).status_code == 403
