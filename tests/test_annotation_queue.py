# SPDX-License-Identifier: Apache-2.0
"""The review queue: its order, its marks and when they stop holding, the entries an edit
resolves, and the same document from the app's route and from the command line.

The scene is tests/disagreement_fixture.py's. By hand, under the default thresholds:

* 100000 us: car 7 is 1.5 m apart (limit 1 m) and object 9 has two classes: 1 + 1 = 2.
* 200000 us: car 5 is 25 m apart: 1. 250000 us: only b labels, a has no pose: 1. A tie, so
  the earlier time comes first.
* 0 us: only a has car 8, and no observer is recorded, so the record scores 0.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import math
import shutil
from collections.abc import Callable
from dataclasses import fields, replace
from pathlib import Path
from typing import Any, cast, get_args

import pytest
from coperceive import cli
from coperceive.app import patch_views
from coperceive.app.server import create_app
from coperceive.diagnostics import shared_objects
from coperceive.disagreement import KINDS, DisagreementThresholds, scene_disagreement
from coperceive.model import Annotation, BoxFrame, Scene, StampedPose
from coperceive.patches import format as patch_format
from coperceive.patches.files import PatchConflict, create_patch
from coperceive.patches.format import (
    REVIEW_KINDS,
    REVIEW_LIMITS,
    PatchError,
    check_patch,
    load_patch,
    new_patch,
    next_targets,
    read_document,
)
from coperceive.patches.queue import (
    QueueEntry,
    ReviewQueue,
    analyse,
    queue_document,
    review_entry,
    review_queue,
)
from coperceive.se3 import SE3
from coperceive.store import write_scene
from fastapi.testclient import TestClient

from tests.disagreement_fixture import disagreement_scene

ROOT = Path(__file__).parents[1]
SCHEMA = json.loads((ROOT / "docs/spec/annotation-patch.schema.json").read_text(encoding="utf-8"))
SCENE = "disagree-000"
CSRF = {"X-Coperceive-Request": "1"}
LIMITS = DisagreementThresholds()
ORDER = [
    (2.0, 100_000, "geometry"),
    (2.0, 100_000, "class"),
    (1.0, 200_000, "geometry"),
    (1.0, 250_000, "timing"),
    (0.0, 0, "presence"),
]


def _queue(
    scene: Scene,
    *log: dict[str, Any],
    limits: DisagreementThresholds = LIMITS,
    adapter: str | None = None,
) -> ReviewQueue:
    document = {**new_patch(scene, "review-1"), "log": list(log)}
    assert check_patch(document) == [] and _schema_accepts(document)
    patch = load_patch(document)
    return review_queue(analyse(scene, patch, limits, adapter), patch)


def _schema_accepts(document: object) -> bool:
    validator = cast(Any, importlib.import_module("jsonschema")).Draft202012Validator(SCHEMA)
    return bool(validator.is_valid(document))


def _entry(queue: ReviewQueue, time_us: int, kind: str) -> QueueEntry:
    found = [e for e in queue.entries if (e.record.time_us, e.record.kind) == (time_us, kind)]
    assert len(found) == 1
    return found[0]


def _mark(
    queue: ReviewQueue, entry: QueueEntry, entry_id: str, *, reviewed: bool = True
) -> dict[str, Any]:
    made = review_entry(
        queue,
        entry.key,
        reviewed=reviewed,
        boxes_sha256=entry.boxes_sha256,
        record_sha256=entry.record_sha256,
    )
    return {"id": entry_id, **made}


def _move(entry_id: str, agent_id: str, track_id: str, x: float) -> dict[str, Any]:
    where = {"agent_id": agent_id, "time_us": 100_000, "box": {"track_id": track_id}}
    place = {"frame": "world", "center": [x, 0.0, 0.8]}
    return {"id": entry_id, "entry": "edit", "op": "set_center", **where, **place}


def _add(entry_id: str, agent_id: str, time_us: int, x: float, track: str | None) -> dict[str, Any]:
    """An added car as tests/disagreement_fixture.py makes them, at ``x`` in the world."""
    return {
        **{"id": entry_id, "entry": "edit", "op": "add", "agent_id": agent_id},
        **{"time_us": time_us, "frame": "world", "track_id": track, "category": "car"},
        **{"center": [x, 0.0, 0.8], "rotation": [1.0, 0.0, 0.0, 0.0], "size_lwh": [4.0, 2.0, 1.6]},
    }


def _delete(entry_id: str, agent_id: str, track_id: str) -> dict[str, Any]:
    where = {"agent_id": agent_id, "time_us": 100_000, "box": {"track_id": track_id}}
    return {"id": entry_id, "entry": "edit", "op": "delete", **where}


def _states(queue: ReviewQueue) -> list[str]:
    return [entry.state for entry in queue.entries]


# --- the order ---------------------------------------------------------------------------


def test_samples_come_by_score_then_time_with_the_analysis_own_order_inside() -> None:
    scene = disagreement_scene()
    queue = _queue(scene)
    rows = [(e.sample_score, e.record.time_us, e.record.kind) for e in queue.entries]
    assert rows == ORDER
    assert queue.score == 4.0 and queue.analysis.gone == ()
    # The records are the analysis' own, each exactly once.
    records = scene_disagreement(scene).records
    assert sorted(records.index(entry.record) for entry in queue.entries) == list(range(5))


def _smaller(scene_id: str) -> Scene:
    """The scene without the boxes of 100000 us: it scores 1 + 1 = 2."""
    scene = disagreement_scene(scene_id)
    kept = tuple(box for box in scene.annotations if box.time_us != 100_000)
    return replace(scene, annotations=kept, objects=shared_objects(kept))


def _store(root: Path, *scenes: Scene) -> None:
    for scene in scenes:
        shutil.rmtree(root / scene.scene_id, ignore_errors=True)
        write_scene(scene, root / scene.scene_id)
        (root / scene.scene_id / "COMPLETE.json").write_text("{}\n", encoding="utf-8")


def _run(capsys: pytest.CaptureFixture[str], *argv: object) -> tuple[int, str, str]:
    code = 0
    try:
        cli.main(["patches", "queue", *(str(item) for item in argv)])
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_scenes_come_by_score_and_then_by_folder_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _store(tmp_path, _smaller("b-scene"), _smaller("a-scene"), disagreement_scene())
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "manifest.json").write_text("{}", encoding="utf-8")
    code, out, err = _run(capsys, "--scenes", tmp_path, "--json")
    assert (code, err) == (0, "")
    result = json.loads(out)
    scenes = [(row["directory"], row["queue"]["score"]) for row in result["scenes"]]
    assert scenes == [(SCENE, 4.0), ("a-scene", 2.0), ("b-scene", 2.0)]
    assert [row["directory"] for row in result["unreadable"]] == ["broken"]
    assert str(tmp_path) not in out
    code, out, _err = _run(capsys, SCENE, "--scenes", tmp_path)
    lines = out.splitlines()
    assert code == 0 and lines[2] == f"{SCENE}: score 4, 0 of 5 reviewed, 0 stale, 0 resolved"
    assert [line.split("\t")[1:3] for line in lines[3:]] == [[f"{t} us", k] for _s, t, k in ORDER]
    assert lines[4].split("\t")[3] == "a, b" and "car 9 (row " in lines[4] and "truck 9" in lines[4]


def test_filters_and_the_cap_leave_the_counts_whole() -> None:
    queue = _queue(disagreement_scene())
    body = queue_document(queue, max_entries=1)
    entries = cast(list[dict[str, Any]], body["entries"])
    assert len(entries) == 1 and entries[0]["record"]["kind"] == "geometry"
    assert body["entries_total"] == 5 and cast(dict[str, int], body["progress"])["entries"] == 5
    only = queue_document(queue, kind="presence")
    assert only["entries_total"] == 1 and cast(dict[str, int], only["progress"])["entries"] == 5
    # The record without a score is the one left out, wherever it stands.
    four = cast(list[dict[str, Any]], queue_document(queue, max_entries=4)["entries"])
    assert "presence" not in [entry["record"]["kind"] for entry in four]


# --- marks -------------------------------------------------------------------------------


def test_a_mark_is_one_step_of_undo_and_can_be_taken_back() -> None:
    scene = disagreement_scene()
    fresh = _queue(scene)
    mark = _mark(fresh, fresh.entries[0], "m1")
    marked = _queue(scene, mark)
    assert _states(marked) == ["reviewed", "open", "open", "open", "open"]
    undo, redo = {"id": "u2", "entry": "undo"}, {"id": "r3", "entry": "redo"}
    undone = load_patch({**new_patch(scene, "p"), "log": [mark, undo]})
    assert undone.reviews == () and next_targets(undone.history) == (None, "m1")
    assert [(row.state, row.target) for row in undone.history] == [("undone", None), (None, "m1")]
    assert _states(_queue(scene, mark, undo))[0] == "open"
    assert _states(_queue(scene, mark, undo, redo))[0] == "reviewed"
    back = _mark(marked, marked.entries[0], "m2", reviewed=False)
    assert _states(_queue(scene, mark, back)) == ["open"] * 5
    assert _states(_queue(scene, mark, back, {"id": "u3", "entry": "undo"}))[0] == "reviewed"
    # A review never counts as an edit: the scene stays as it is stored.
    assert load_patch({**new_patch(scene, "p"), "log": [mark]}).edits == ()
    left = queue_document(marked, unreviewed=True)
    assert left["entries_total"] == 4


def test_a_mark_stops_holding_for_each_thing_that_can_change() -> None:
    scene = disagreement_scene()
    fresh = _queue(scene)
    mark = _mark(fresh, _entry(fresh, 100_000, "geometry"), "m1")

    def state(queue: ReviewQueue, time_us: int, kind: str) -> tuple[str, tuple[str, ...]]:
        entry = _entry(queue, time_us, kind)
        return entry.state, entry.stale_because

    # A box of the entry: car 7 of agent a moves 0.1 m, and is still 1.4 m from b's.
    moved = _queue(scene, mark, _move("e2", "a", "7", 0.1))
    assert state(moved, 100_000, "geometry") == ("stale", ("boxes",))
    # Another box of the sample: the mark holds.
    other = _queue(scene, mark, _move("e2", "a", "9", 10.1))
    assert state(other, 100_000, "geometry") == ("reviewed", ())
    # Other thresholds.
    strict = _queue(scene, mark, limits=DisagreementThresholds(center_m=0.75))
    assert state(strict, 100_000, "geometry") == ("stale", ("thresholds",))
    # The scene prepared again with a pose more: its boxes, and so the patch, are the same.
    timing = _mark(fresh, _entry(fresh, 250_000, "timing"), "m1")
    assert state(_queue(scene, timing), 250_000, "timing") == ("reviewed", ())
    first, second = scene.agents
    posed = replace(first, poses=(*first.poses, StampedPose(250_000, SE3.identity())))
    again = replace(scene, agents=(posed, second))
    assert state(_queue(again, timing), 250_000, "timing") == ("stale", ("record",))
    # Marked again as it is now, it holds again.
    stale = _entry(moved, 100_000, "geometry")
    anew = _queue(scene, mark, _move("e2", "a", "7", 0.1), _mark(moved, stale, "m3"))
    assert state(anew, 100_000, "geometry") == ("reviewed", ())


def test_another_pose_of_the_second_agent_ends_a_mark() -> None:
    """The boxes are stored in the body frame, so with other poses they keep every stored value
    and the patch still fits the scene. Only agent b's pose at 100000 us changes."""
    base = disagreement_scene()
    scene = replace(
        base, annotations=tuple(replace(box, frame=BoxFrame.BODY) for box in base.annotations)
    )
    first, second = scene.agents

    def with_b_at(x: float) -> Scene:
        there = StampedPose(100_000, SE3(1.0, 0.0, 0.0, 0.0, x, 0.0, 0.0))
        poses = tuple(there if pose.time_us == 100_000 else pose for pose in second.poses)
        return replace(scene, agents=(first, replace(second, poses=poses)))

    fresh = _queue(scene)
    # Object 9: b's box goes from 0.5 m to 0.8 m from a's. A class record prints no distance.
    mark = _mark(fresh, _entry(fresh, 100_000, "class"), "m1")
    assert _entry(_queue(scene, mark), 100_000, "class").state == "reviewed"
    moved = _entry(_queue(with_b_at(0.3), mark), 100_000, "class")
    assert (moved.state, moved.stale_because) == ("stale", ("record",))
    # Car 7: b's box goes from 1.5 m on one side of a's to 1.5 m on the other side.
    seen = _entry(fresh, 100_000, "geometry")
    mirrored = _queue(with_b_at(-3.0), _mark(fresh, seen, "m1"))
    entry = _entry(mirrored, 100_000, "geometry")
    assert entry.record.to_json() == seen.record.to_json()
    assert (entry.state, entry.stale_because) == ("stale", ("record",))


def test_a_copy_at_the_next_sample_ends_a_mark_where_the_observer_is_recorded() -> None:
    """What b lists next to a sample is part of what an "only one agent" entry says."""
    scene = disagreement_scene()
    fresh = _queue(scene, adapter="opv2v")
    entry = _entry(fresh, 0, "presence")
    assert entry.record.listed_adjacent == "neither"
    mark = _mark(fresh, entry, "m1")
    after = _queue(scene, mark, _add("e2", "b", 100_000, 30.0, "8"), adapter="opv2v")
    changed = _entry(after, 0, "presence")
    assert changed.record.listed_adjacent == "after"
    assert (changed.state, changed.stale_because) == ("stale", ("record",))


def test_identical_rows_are_one_entry_with_a_count() -> None:
    """No key tells two boxes with the same values apart, so a mark is for both."""
    base = disagreement_scene()
    lone = next(box for box in base.annotations if box.track_id == "8")
    twin = replace(lone, track_id=None)
    boxes = (*(box for box in base.annotations if box is not lone), twin, twin)
    scene = replace(base, annotations=boxes)
    assert len(scene_disagreement(scene).records) == 6
    fresh = _queue(scene)
    entry = _entry(fresh, 0, "presence")
    assert [item.count for item in fresh.entries] == [1, 1, 1, 1, 2]
    assert len({item.key for item in fresh.entries}) == 5
    mark = _mark(fresh, entry, "m1")
    assert _states(_queue(scene, mark)) == ["open"] * 4 + ["reviewed"]
    # A box of b at the same place takes one of the two: one is left, and it was not reviewed.
    left = _entry(_queue(scene, mark, _add("e2", "b", 0, 30.0, None)), 0, "presence")
    assert (left.count, left.state, left.stale_because) == (1, "stale", ("record",))


def test_an_entry_that_changed_since_it_was_shown_is_not_marked() -> None:
    scene = disagreement_scene()
    shown = _entry(_queue(scene), 100_000, "geometry")
    with pytest.raises(PatchConflict, match="not there any more, or not as it was shown"):
        _mark(_queue(scene, _move("e1", "a", "7", 0.1)), shown, "m2")
    with pytest.raises(PatchConflict):
        _mark(_queue(scene, _move("e1", "b", "7", 0.0)), shown, "m2")
    with pytest.raises(PatchError, match="no mark to take back"):
        _mark(_queue(scene), shown, "m1", reviewed=False)


def test_an_edit_that_solves_an_entry_moves_it_to_the_resolved() -> None:
    scene = disagreement_scene()
    mark = _mark(_queue(scene), _entry(_queue(scene), 100_000, "geometry"), "m1")
    queue = _queue(scene, mark, _move("e2", "b", "7", 0.0))
    assert [entry.record.time_us for entry in queue.entries] == [100_000, 200_000, 250_000, 0]
    (gone,) = queue.analysis.gone
    assert (gone.state, gone.record.kind, gone.sample_score) == ("resolved", "geometry", 2.0)
    assert (queue.score, queue.analysis.stored.result.score, queue.unused_marks) == (3.0, 4.0, 1)
    undone = _queue(scene, mark, _move("e2", "b", "7", 0.0), {"id": "u3", "entry": "undo"})
    assert undone.analysis.gone == () and _states(undone)[0] == "reviewed"


def _gone(queue: ReviewQueue) -> list[tuple[str, str, list[tuple[str, int, str]]]]:
    return [
        (
            entry.record.kind,
            entry.state,
            [(key.kind, key.time_us, key.agent_a) for key in entry.replaced_by],
        )
        for entry in queue.analysis.gone
    ]


def test_an_entry_that_only_took_another_form_is_not_resolved() -> None:
    scene = disagreement_scene()
    # b's box 9 goes 10 m away from a's: the pair breaks, and each agent has a box alone.
    apart = _queue(scene, _move("e1", "b", "9", 20.0))
    lone = [("presence", 100_000, "a"), ("presence", 100_000, "b")]
    assert _gone(apart) == [("class", "replaced", lone)]
    progress = cast(dict[str, int], queue_document(apart)["progress"])
    assert (progress["resolved"], progress["replaced"], progress["entries"]) == (0, 1, 6)
    # One box of the pair deleted: the other one is alone now.
    assert _gone(_queue(scene, _delete("e1", "b", "7"))) == [("geometry", "replaced", lone[:1])]
    # Every box of b at that time deleted: b does not label the time any more.
    none = _queue(scene, _delete("e1", "b", "7"), _delete("e2", "b", "9"))
    unlabelled = [("timing", 100_000, "a")]
    assert _gone(none) == [("geometry", "replaced", unlabelled), ("class", "replaced", unlabelled)]
    # a gets a box where only b labelled: the same car at the same place, or a car elsewhere.
    assert _gone(_queue(scene, _add("e1", "a", 250_000, 0.0, "7"))) == [("timing", "resolved", [])]
    ((_kind, state, names),) = _gone(_queue(scene, _add("e1", "a", 250_000, 50.0, None)))
    assert state == "replaced"
    assert sorted(names) == [("presence", 250_000, "a"), ("presence", 250_000, "b")]


def test_an_entry_is_resolved_when_another_one_about_its_boxes_was_there_before() -> None:
    base = disagreement_scene()
    boxes = tuple(
        replace(box, center=(11.5, 0.0, 0.8)) if box.category == "truck" else box
        for box in base.annotations
    )
    scene = replace(base, annotations=boxes)
    where = {"agent_id": "b", "time_us": 100_000, "box": {"track_id": "9"}}
    named = {"id": "e1", "entry": "edit", "op": "set_class", **where, "category": "car"}
    queue = _queue(scene, named)
    assert _gone(queue) == [("class", "resolved", [])]
    assert [e.record.kind for e in queue.entries if e.record.time_us == 100_000] == ["geometry"] * 2


def test_an_untracked_box_and_a_box_that_an_edit_added_are_named() -> None:
    base = disagreement_scene()
    boxes = tuple(
        replace(box, track_id=None) if box.track_id == "8" else box for box in base.annotations
    )
    scene = replace(base, annotations=boxes)
    lone: Annotation = next(box for box in boxes if box.track_id is None)
    key = _entry(_queue(scene), 0, "presence").key.boxes
    assert key[0].row == patch_format.row_digest(lone)
    added = {
        **{"id": "e1", "entry": "edit", "op": "add", "agent_id": "b", "time_us": 0},
        **{"frame": "world", "track_id": None, "category": "cone", "center": [90.0, 0.0, 0.0]},
        **{"rotation": [1.0, 0.0, 0.0, 0.0], "size_lwh": [1.0, 1.0, 1.0]},
    }
    found = [e.key.boxes[0].added_by for e in _queue(scene, added).entries if e.key.boxes]
    assert "e1" in found


# --- the format --------------------------------------------------------------------------


def test_the_names_of_the_format_are_those_of_the_analysis() -> None:
    assert tuple(REVIEW_KINDS) == KINDS == get_args(patch_views.Kind)
    assert tuple(item.name for item in fields(DisagreementThresholds)) == REVIEW_LIMITS


def _review_document() -> dict[str, Any]:
    scene = disagreement_scene()
    queue = _queue(scene)
    marks = [_mark(queue, entry, f"m{n}") for n, entry in enumerate(queue.entries, 1)]
    return {**new_patch(scene, "review-1"), "log": marks}


def test_an_older_reader_refuses_a_patch_with_a_review(monkeypatch: pytest.MonkeyPatch) -> None:
    """A simulation: this version's checker with the three kinds of entry that the version
    before knows. It names every entry of a kind it does not know, and the patch is not read in
    part. The older checker itself is not in the repository."""
    monkeypatch.setattr(patch_format, "ENTRIES", ("edit", "undo", "redo"))
    document = _review_document()
    problems = check_patch(document)
    assert len(problems) == 5
    assert problems[0].startswith("$.log[0]: must be an object whose entry is edit, ")
    with pytest.raises(PatchError, match="not a usable annotation patch"):
        load_patch(document)


Change = Callable[[dict[str, Any]], object]
MALFORMED: dict[str, Change] = {
    "reviewed as text": lambda entry: entry.update(reviewed="yes"),
    "no reviewed": lambda entry: entry.pop("reviewed"),
    "an unknown kind": lambda entry: entry.update(kind="overlap"),
    "a kind that is a list": lambda entry: entry.update(kind=["geometry"]),
    "one box of a pair": lambda entry: entry["boxes"].pop(),
    "a box by track id": lambda entry: entry.update(boxes=[{"track_id": "7"}] * 2),
    "boxes nested in lists": lambda entry: entry.update(boxes=[[[]], [[]]]),
    "boxes that are no list": lambda entry: entry.update(boxes={"row": "0" * 64}),
    "a missing threshold": lambda entry: entry["thresholds"].pop("size_m"),
    "a negative threshold": lambda entry: entry["thresholds"].update(size_m=-1),
    "a yaw limit above 180": lambda entry: entry["thresholds"].update(yaw_deg=180.5),
    "a threshold that is true": lambda entry: entry["thresholds"].update(size_m=True),
    "a short digest": lambda entry: entry.update(record_sha256="0" * 63),
    "an empty agent": lambda entry: entry.update(agent_a=""),
    "a time as text": lambda entry: entry.update(time_us="0"),
    "a group": lambda entry: entry.update(group="m1"),
    "an operation": lambda entry: entry.update(op="delete"),
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_the_checker_and_the_schema_refuse_the_same_malformed_reviews(name: str) -> None:
    document = _review_document()
    assert check_patch(document) == [] and _schema_accepts(document)
    assert document["log"][0]["kind"] == "geometry"
    MALFORMED[name](document["log"][0])
    assert check_patch(document) != []
    assert not _schema_accepts(document)


def test_the_checker_refuses_a_path_in_a_note_and_a_number_that_is_not_finite() -> None:
    document = _review_document()
    noted = copy.deepcopy(document)
    noted["log"][0]["note"] = "see /srv/labels"
    assert "looks like an absolute path" in check_patch(noted)[0]
    document["log"][0]["thresholds"]["size_m"] = math.nan
    assert len(check_patch(document)) == 1


# --- the route and the command -----------------------------------------------------------


def _client(root: Path, *scenes: Scene, token: str | None = None) -> Any:
    # Any on purpose, as in tests/test_annotation_patch_routes.py.
    _store(root, *(scenes or (disagreement_scene(),)))
    create_patch(root, disagreement_scene(), "review-1")
    return TestClient(create_app(root=root, token=token))


BASE = f"/api/scenes/{SCENE}/patches/review-1"


def _read(client: Any, query: str = "") -> dict[str, Any]:
    response = client.get(f"{BASE}/queue{query}")
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _mark_body(entry: dict[str, Any], expected: int, **more: object) -> dict[str, Any]:
    named = {name: entry["record"][name] for name in ("kind", "time_us", "agent_a", "agent_b")}
    seen = {name: entry[name] for name in ("boxes", "boxes_sha256", "record_sha256")}
    return {"expected_entries": expected, "reviewed": True, **named, **seen, **more}


def _review(client: Any, body: dict[str, Any]) -> Any:
    return client.post(f"{BASE}/reviews", json=body, headers=CSRF)


def _hashes(folder: Path) -> dict[str, str]:
    files = (path for path in sorted(folder.rglob("*")) if path.is_file())
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def test_the_route_and_the_command_give_the_same_document(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _client(tmp_path)
    before = _hashes(tmp_path / SCENE)
    first = _read(client)["entries"][0]
    marked = _review(client, _mark_body(first, 0, note="b is late here"))
    assert marked.status_code == 200, marked.text
    assert marked.json()["history"][0]["entry"]["id"] == "m1"
    assert marked.json()["undo_target"] == "m1" and marked.json()["edits_in_effect"] == 0
    copied = {"agent_id": "a", "time_us": 0, "box": {"track_id": "8"}, "agents": ["b"]}
    body = {"expected_entries": 1, **copied, "keep_track_id": True}
    assert client.post(f"{BASE}/copies", json=body, headers=CSRF).status_code == 200

    route = _read(client)
    assert route["progress"] == {
        **{"entries": 4, "reviewed": 1, "stale": 0},
        **{"resolved": 1, "replaced": 0, "unused_marks": 0},
    }
    assert [entry["state"] for entry in route["entries"]] == ["reviewed", "open", "open", "open"]
    assert (route["entries"][0]["mark"], route["entries"][0]["note"]) == ("m1", "b is late here")
    assert [entry["record"]["kind"] for entry in route["gone"]] == ["presence"]
    asked = ("--scenes", tmp_path, "--patch-id", "review-1")
    code, out, err = _run(capsys, *asked, "--json")
    assert (code, err) == (0, "")
    assert json.loads(out)["scenes"] == [{"directory": SCENE, "queue": route}]
    filtered = _read(client, "?kind=geometry&unreviewed=true&max_entries=1")
    code, out, _err = _run(
        capsys, SCENE, *asked, "--json", "--kind", "geometry", "--unreviewed", "--max-entries", 1
    )
    assert code == 0 and json.loads(out)["scenes"][0]["queue"] == filtered
    assert filtered["entries_total"] == 1 and filtered["entries"][0]["record"]["time_us"] == 200_000
    code, out, _err = _run(capsys, *asked, "--center-m", 0.75)
    assert "stale (thresholds changed)" in out and '"b is late here"' in out
    assert "1 scene has a patch review-1." in out.splitlines()
    for expected, (track, x) in enumerate((("7", 0.0), ("9", 20.0)), 2):
        move = _move("", "b", track, x)
        del move["id"], move["entry"]
        done = client.post(
            f"{BASE}/entries", json={"expected_entries": expected, **move}, headers=CSRF
        )
        assert done.status_code == 200, done.text
    code, out, _err = _run(capsys, *asked)
    counts = "0 of 4 reviewed, 0 stale, 2 resolved, 1 replaced, 1 mark for an entry that is gone"
    assert f"{SCENE}: score 2, {counts} (patch review-1)" in out.splitlines()
    assert "\treplaced by presence of a, b; presence of b, a" in out
    assert _hashes(tmp_path / SCENE) == before


def test_marking_again_or_for_an_older_log_or_entry_is_a_conflict(tmp_path: Path) -> None:
    client = _client(tmp_path)
    first = _read(client)["entries"][0]
    assert _review(client, _mark_body(first, 0)).status_code == 200
    late = _review(client, _mark_body(first, 0))
    assert late.status_code == 409 and "changed after it was read" in late.json()["detail"]
    other = _review(client, {**_mark_body(first, 1), "boxes_sha256": "0" * 64})
    assert other.status_code == 409 and "read the queue again" in other.json()["detail"]
    back = _review(client, _mark_body(first, 1, reviewed=False))
    assert back.status_code == 200 and _read(client)["progress"]["reviewed"] == 0


def test_the_boxes_are_compared_once_for_any_number_of_marks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path)
    calls: list[int] = []

    def counted(*args: Any, **more: Any) -> Any:
        calls.append(1)
        return analyse(*args, **more)

    monkeypatch.setattr(patch_views, "analyse", counted)
    for expected, entry in enumerate(_read(client)["entries"]):
        assert _review(client, _mark_body(entry, expected)).status_code == 200
    assert _read(client)["progress"]["reviewed"] == 5 and len(calls) == 1
    move = _move("", "b", "7", 0.0)
    del move["id"], move["entry"]
    done = client.post(f"{BASE}/entries", json={"expected_entries": 5, **move}, headers=CSRF)
    assert done.status_code == 200, done.text
    assert _read(client)["progress"]["resolved"] == 1 and len(calls) == 2


def test_the_routes_refuse_bad_requests_and_a_missing_token(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for query in ("?kind=overlap", "?max_entries=0", "?max_entries=1001", "?unreviewd=true"):
        assert client.get(f"{BASE}/queue{query}").status_code == 422, query
    body = _mark_body(_read(client)["entries"][0], 0)
    wrong: list[dict[str, Any]] = [
        {"boxes": [{"row": "0" * 64}] * 3},
        {"boxes": [{"track_id": "7"}] * 2},
        {"reviewed": "true"},
        {"kind": "overlap"},
        {"thresholds": {}},
    ]
    for change in wrong:
        assert _review(client, {**body, **change}).status_code == 422, change
    row = body["boxes"][0]
    malformed: list[tuple[list[dict[str, Any]], str]] = [
        ([{}, {}], "exactly one of"),
        ([{**row, "added_by": "e1"}, row], "exactly one of"),
        ([row], "a geometry entry is about 2 boxes, not 1"),
        ([row, {"row": "7"}], "64 lower-case hexadecimal digits"),
    ]
    for boxes, reason in malformed:
        refused = _review(client, {**body, "boxes": boxes})
        assert refused.status_code == 400 and reason in refused.json()["detail"], boxes
    path = _review(client, {**body, "note": "see /srv/labels"})
    assert path.status_code == 400 and "absolute path" in path.json()["detail"]
    patch = tmp_path / "annotation-patches" / SCENE / "review-1.json"
    assert cast(dict[str, Any], read_document(patch))["log"] == []
    guarded = _client(tmp_path / "other", token="t0ken")
    assert guarded.get(f"{BASE}/queue").status_code == 401
    assert _review(guarded, body).status_code == 401


def test_a_patch_the_command_cannot_use_is_said_without_a_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _client(tmp_path, disagreement_scene(), _smaller("a-scene"))
    code, out, err = _run(capsys, "--scenes", tmp_path, "--patch-id", "none")
    assert (code, out) == (1, "") and "no scene here has a patch none. Check the id" in err
    # An id no patch can have is refused at once, not once per scene.
    code, out, err = _run(capsys, "--scenes", tmp_path, "--patch-id", "../review-1")
    assert (code, out) == (1, "") and err.startswith("'../review-1' cannot be a patch id: it must")
    # A scene that cannot be read does not hide a mistyped id.
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "manifest.json").write_text("{}", encoding="utf-8")
    code, out, err = _run(capsys, "--scenes", tmp_path, "--patch-id", "none")
    assert (code, out) == (1, "") and "has a patch none (1 scene could not be read)." in err
    # The scene's boxes changed after the patch was started; the other scene is still listed.
    scene = disagreement_scene()
    _store(tmp_path, replace(scene, annotations=scene.annotations[1:]))
    code, out, err = _run(capsys, "--scenes", tmp_path, "--patch-id", "review-1")
    assert (code, err) == (0, "")
    assert f"{SCENE}: not read: patch review-1 was made for another state" in out
    assert "a-scene: score 2" in out and str(tmp_path) not in out
    code, out, err = _run(capsys, SCENE, "--scenes", tmp_path, "--patch-id", "review-1")
    assert (code, out) == (1, "") and "made for another state" in err
    code, _out, err = _run(capsys, "--scenes", tmp_path / SCENE)
    assert code == 1 and "holds no scene directory" in err


def test_the_check_command_counts_and_lists_reviews(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "patch.json"
    document = _review_document()
    document["log"] = [*document["log"][:2], {"id": "u3", "entry": "undo"}]
    path.write_text(json.dumps(document), encoding="utf-8")
    cli.main(["patches", "check", str(path), "--history"])
    assert capsys.readouterr().out.splitlines() == [
        "patch review-1 for scene disagree-000: format ok, 3 log entries, 0 edits in effect, "
        "1 undone, 1 review in effect",
        "  m1  review  applied",
        "  m2  review  undone",
        "  u3  undo  of m2",
    ]
