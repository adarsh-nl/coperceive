# SPDX-License-Identifier: Apache-2.0
"""The boxes a run predicted as suggestions for an annotation patch: which are offered and why
others are not, what an accepted one records, and the app's routes for both.

Every number is made up for the test. Agent ``a`` is at (10, 0, 0) turned 90 degrees to the
left, ``b`` hovers unturned at (0, 0, 25) with a pose at 0 us only, ``c`` is turned 45 degrees.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from coperceive.app.patch_views import suggestions_view
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.evaluation.config import DEFAULT_CONFIG
from coperceive.evaluation.predictions import (
    BOX_SCHEMA,
    PredictionBox,
    RunMeta,
    read_boxes,
    read_boxes_with_digest,
    write_run,
)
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
from coperceive.patches.apply import apply_patch, apply_patch_with_keys
from coperceive.patches.files import append_entry, append_step, create_patch, read_patch_file
from coperceive.patches.format import Patch, PatchError, PredictionSource, load_patch, new_patch
from coperceive.patches.propagate import propagate_to_agent
from coperceive.patches.suggest import MAX_BOXES, Ask, Suggestions, suggest, suggestion_edits
from coperceive.se3 import SE3
from coperceive.store import read_scene, write_scene
from fastapi.testclient import TestClient

SCENE = "suggest-fixture"
RUN = "det-v1"
MODEL = "made-up detector 1.0"
CSRF = {"X-Coperceive-Request": "1"}
STEP = 100_000
LEVEL = SE3.identity()
SIZE = (4.0, 2.0, 1.5)
Vec3 = tuple[float, float, float]


def _box(agent_id: str, track_id: str, center: Vec3) -> Annotation:
    return Annotation(agent_id, 0, track_id, "car", center, SIZE, LEVEL, None)


def _scene() -> Scene:
    turned = SE3.from_rpy_deg(0.0, 0.0, 90.0).translation(10.0, 0.0, 0.0)
    half = SE3.from_rpy_deg(0.0, 0.0, 45.0)
    hover = LEVEL.translation(0.0, 0.0, 25.0)
    agents = (
        Agent("a", AgentType.VEHICLE, (StampedPose(0, turned), StampedPose(STEP, turned))),
        Agent("b", AgentType.UAV, (StampedPose(0, hover),)),
        Agent("c", AgentType.VEHICLE, (StampedPose(0, half),)),
    )
    boxes = (
        _box("a", "7", (2.0, 1.0, 0.0)),
        _box("b", "9", (40.0, 0.0, -25.0)),
        _box("c", "5", (0.0, 0.0, 0.0)),
    )
    clock = Clock("us", "synthetic, 10 Hz")
    return Scene(SCHEMA_VERSION, SCENE, "ENU", clock, agents, (), boxes, ())


def _row(center: Vec3, score: float, **changes: Any) -> PredictionBox:
    row = PredictionBox(
        scene_id=SCENE,
        agent_id="a",
        source="fused",
        time_us=0,
        category="car",
        score=score,
        track_id="run-track",
        center=center,
        size_lwh=SIZE,
        box_from_rpy=LEVEL,
        frame=BoxFrame.BODY,
    )
    return replace(row, **changes)


ROWS = (
    _row((2.1, 1.0, 0.0), 0.9),  # 0.1 m from car 7: BEV IoU 7.8 / 8.2
    _row((20.0, 0.0, 0.5), 0.6),
    _row((30.0, 0.0, 0.0), 0.95, category="truck"),
    _row((25.0, 0.0, 0.0), 0.99, source="single"),
    _row((20.0, 0.0, 0.0), 0.8, time_us=STEP),
    _row((10.0, -30.0, 0.0), 0.6, frame=BoxFrame.WORLD),
)
META = RunMeta(
    run_id=RUN,
    model=MODEL,
    score_note="made-up confidence, 0 to 1",
    categories=("car", "truck"),
    sources=(("fused", "all agents"), ("single", "one agent")),
    created_utc="2026-01-01T00:00:00Z",
    provenance={"perturbation": None, "eval_noise": "none"},
)
ASK = Ask(run_id=RUN, agent_id="a", source="fused", time_us=0)


def _run(root: Path, rows: tuple[PredictionBox, ...] = ROWS, **meta: Any) -> Path:
    made = replace(META, **meta)
    write_run(root, made.run_id, made, rows)
    return root


def _document(scene: Scene, *log: dict[str, Any]) -> dict[str, Any]:
    document = cast(dict[str, Any], new_patch(scene, "review-1"))
    document["log"] = [{"id": f"e{n}", **entry} for n, entry in enumerate(log, start=1)]
    return document


def _suggest(root: Path, ask: Ask = ASK, *log: dict[str, Any]) -> tuple[Patch, Suggestions]:
    scene = _scene()
    patch = load_patch(_document(scene, *log))
    patched, keys = apply_patch_with_keys(scene, patch)
    return patch, suggest(patched, keys, patch, scene, root, ask)


def _refused(run: Any) -> str:
    with pytest.raises(PatchError) as caught:
        run()
    return str(caught.value)


def _accept(plan: Suggestions, *rows: int, track: str | None = None) -> list[dict[str, Any]]:
    accept = [(row, track) for row in rows]
    return suggestion_edits(plan, accept, boxes_sha256=plan.boxes_sha256)


def test_every_box_of_the_output_is_listed_best_first_with_the_reason_it_is_not_offered(
    tmp_path: Path,
) -> None:
    root = _run(tmp_path)
    _patch, plan = _suggest(root)
    # Rows 3 (another source) and 4 (another sample) do not answer the question.
    assert [(place.row, place.score) for place in plan.places] == [
        (2, 0.95),
        (0, 0.9),
        (1, 0.6),
        (5, 0.6),
    ]
    truck, same, free, world = plan.places
    assert plan.overlap == DEFAULT_CONFIG.display_threshold
    assert same.box is None and same.iou == pytest.approx(7.8 / 8.2)
    assert same.reason == (
        "a already has a box here: car with track id 7, BEV IoU 0.95, at or above the limit "
        "0.5. Raise the limit to be offered it."
    )
    assert (free.reason, free.iou, world.reason) == (None, None, None)
    assert free.world is not None and free.world.center == pytest.approx((10.0, 20.0, 0.5))
    # A class that no box of the scene has is offered as it is, and never renamed.
    assert plan.classes == ("car",) and truck.box is not None and truck.box.category == "truck"
    assert plan.model == MODEL and len(plan.notes) == 2
    assert "does not record which version of the scene" in plan.notes[0]
    assert "a may not see every one of these boxes" in plan.notes[1]
    # A box never takes the run's track id: that number is the model's own.
    assert all(place.box is None or place.box.track_id is None for place in plan.places)


def test_a_minimum_a_class_and_the_overlap_limit_only_move_boxes_to_the_reasons(
    tmp_path: Path,
) -> None:
    root = _run(tmp_path)
    _patch, plan = _suggest(root, replace(ASK, min_score=0.6, category="car", overlap=1.0))
    reasons = {place.row: place.reason for place in plan.places}
    assert reasons == {
        2: "its class is truck, and you asked for car.",
        0: None,
        1: None,  # a score equal to the minimum is kept
        5: None,
    }
    _patch, plan = _suggest(root, replace(ASK, min_score=0.65))
    assert plan.places[2].reason == "its score 0.6 is below your minimum 0.65."
    # A 32-bit 0.7 is a little below 0.7, and the reason has to show that it is.
    single = _run(tmp_path / "single", (_row((20.0, 0.0, 0.0), 0.699999988079071),))
    _patch, below = _suggest(single, replace(ASK, min_score=0.7))
    assert below.places[0].reason == "its score 0.699999988 is below your minimum 0.7."
    exact = cast(float, plan.places[1].iou)
    _patch, plan = _suggest(root, replace(ASK, overlap=exact))
    assert plan.places[1].reason is not None  # equal to the limit counts, as in the evaluation
    _patch, plan = _suggest(root, replace(ASK, overlap=math.nextafter(exact, 1.0)))
    assert plan.places[1].reason is None


def test_an_accepted_box_is_an_add_edit_with_the_rows_numbers_and_its_origin(
    tmp_path: Path,
) -> None:
    root = _run(tmp_path)
    scene = _scene()
    _patch, plan = _suggest(root)
    digest = hashlib.sha256((root / RUN / SCENE / "boxes.parquet").read_bytes()).hexdigest()
    accept = [(5, None), (1, "31")]
    edits = suggestion_edits(plan, accept, boxes_sha256=digest, note="seen in the sweep")
    assert [(edit["op"], edit["track_id"], edit.get("note")) for edit in edits] == [
        ("add", None, "seen in the sweep"),
        ("add", "31", None),
    ]
    assert edits[1]["prediction"] == {
        "run_id": RUN,
        "model": MODEL,
        "agent_id": "a",
        "source": "fused",
        "boxes_sha256": digest,
        "row": 1,
        "score": 0.6,
    }
    patch = load_patch(_document(scene, *edits))
    source = PredictionSource(RUN, MODEL, "a", "fused", digest, 5, 0.6)
    assert patch.edits[0].prediction == patch.history[0].prediction == source
    added = apply_patch(scene, patch).scene.annotations[len(scene.annotations) :]
    for box, row in zip(added, (ROWS[5], ROWS[1]), strict=True):
        assert (box.center, box.size_lwh, box.box_from_rpy) == (row.center, SIZE, LEVEL)
        assert (box.frame, box.category, box.visibility) == (row.frame, "car", None)
    assert [box.track_id for box in added] == [None, "31"]


def test_an_accepted_row_is_not_offered_again_until_its_box_is_gone(tmp_path: Path) -> None:
    root = _run(tmp_path)
    _patch, plan = _suggest(root)
    add = _accept(plan, 1)[0]
    at = {"entry": "edit", "agent_id": "a", "time_us": 0, "box": {"added_by": "e1"}}
    away = {**at, "op": "set_center", "frame": "world", "center": [90.0, 90.0, 0.0]}
    _patch, moved = _suggest(root, ASK, add, away)
    assert moved.places[2].reason == "already accepted, as edit e1."
    # For another agent it is another box, so it can be accepted there too.
    _patch, other = _suggest(root, replace(ASK, for_agent="b"), add)
    assert other.places[2].reason is None
    _patch, gone = _suggest(root, ASK, add, {**at, "op": "delete"})
    assert gone.places[2].reason is None
    _patch, undone = _suggest(root, ASK, add, {"entry": "undo"})
    assert undone.places[2].reason is None


def test_a_box_for_another_agent_is_the_one_propagation_gives(tmp_path: Path) -> None:
    root = _run(tmp_path)
    scene = _scene()
    _patch, plan = _suggest(root, replace(ASK, for_agent="b"))
    assert plan.for_agent == "b" and "carried to b by the two agents' poses" in plan.notes[1]
    for place in plan.places:
        row = ROWS[place.row]
        own = Annotation("a", 0, None, row.category, row.center, SIZE, LEVEL, None, row.frame)
        carried = propagate_to_agent(scene, own, "b")
        assert place.box == (carried.body if row.frame is BoxFrame.BODY else carried.world)
    # The overlap is measured with the boxes of the agent that would get the box.
    back = SE3.from_rpy_deg(0.0, 0.0, -90.0)
    near = _run(tmp_path / "near", (_row((0.0, -30.0, 0.0), 0.5, box_from_rpy=back),))
    _patch, plan = _suggest(near, replace(ASK, for_agent="b"))
    assert "b already has a box here: car with track id 9" in str(plan.places[0].reason)
    _patch, plan = _suggest(root, replace(ASK, for_agent="b", time_us=STEP))
    assert plan.places[0].box is None
    assert plan.places[0].reason == "no pose: agent b has no pose at exactly 100000 us."


def test_an_object_that_only_another_agent_labelled_is_named_beside_the_box(
    tmp_path: Path,
) -> None:
    # Car 9 of b is at (40, 0, 0) in the world, level; a predicted it 0.4 m along its length:
    # BEV IoU 7.2 / 8.8. Agent a has no label there, so the box is offered, and says so.
    back = SE3.from_rpy_deg(0.0, 0.0, -90.0)
    rows = (_row((0.0, -30.4, 0.0), 0.9, box_from_rpy=back), ROWS[1])
    _patch, plan = _suggest(_run(tmp_path, rows))
    found, free = plan.places
    assert (found.reason, found.near) == (None, None)
    assert found.elsewhere == "b has a car with track id 9 at this place (BEV IoU 0.82)"
    assert (free.reason, free.elsewhere) == (None, None)
    # The same limit decides: above 7.2 / 8.8 the two are not the same place.
    _patch, plan = _suggest(tmp_path, replace(ASK, overlap=0.83))
    assert plan.places[0].elsewhere is None
    # For b it is the box b has already.
    _patch, plan = _suggest(tmp_path, replace(ASK, for_agent="b"))
    assert "b already has a box here: car with track id 9" in str(plan.places[0].reason)
    # Any source of a scene with several agents may be cooperative; one agent alone is not.
    single = _run(tmp_path / "single", (_row((20.0, 0.0, 0.0), 0.5, source="single"),))
    _patch, plan = _suggest(single, replace(ASK, source="single"))
    assert "only another agent sees" in plan.notes[1]
    scene = _scene()
    alone = replace(scene, agents=scene.agents[:1], annotations=scene.annotations[:1])
    patch = load_patch(_document(alone))
    patched, keys = apply_patch_with_keys(alone, patch)
    for source, notes in (("single", 1), ("fused", 2)):
        root = _run(tmp_path / f"alone-{source}", (_row((20.0, 0.0, 0.0), 0.5, source=source),))
        plan = suggest(patched, keys, patch, alone, root, replace(ASK, source=source))
        assert len(plan.notes) == notes


def test_of_two_predictions_of_one_object_the_lower_one_names_the_higher(tmp_path: Path) -> None:
    rows = (
        _row((20.5, 0.0, 0.0), 0.7, category="truck"),  # 0.5 m from row 1: BEV IoU 7 / 9
        _row((20.0, 0.0, 0.0), 0.8),
        _row((2.0, 1.0, 0.0), 0.95),  # on car 7: not offered, so it is nobody's twin
        _row((2.0, 1.0, 0.0), 0.1),
        _row((24.0, 0.0, 0.0), 0.6),  # beside them
    )
    root = _run(tmp_path, rows)
    patch, plan = _suggest(root)
    twins = {place.row: place.twin for place in plan.places}
    assert twins == {2: None, 1: None, 0: (1, pytest.approx(7 / 9)), 4: None, 3: None}
    assert {place.row for place in plan.places if place.reason is None} == {0, 1, 4}
    views = cast(list[dict[str, Any]], suggestions_view(SCENE, patch, plan)["suggestions"])
    assert (views[2]["row"], views[2]["overlaps_row"]) == (0, 1)
    assert views[2]["overlaps_row_iou"] == pytest.approx(7 / 9)
    # Above that limit they count as two objects, and a hidden box is not a twin either.
    _patch, plan = _suggest(root, replace(ASK, overlap=0.78))
    assert all(place.twin is None for place in plan.places)
    _patch, plan = _suggest(root, replace(ASK, category="truck"))
    assert all(place.twin is None for place in plan.places)
    # Both can be accepted by hand. When one is, the other has a box already.
    assert len(_accept(plan, 0)) == 1
    _patch, plan = _suggest(root)
    assert len(_accept(plan, 0, 1)) == 2
    _patch, plan = _suggest(root, ASK, _accept(plan, 1)[0])
    reasons = {place.row: str(place.reason) for place in plan.places}
    assert "a already has a box here: car with no track id, added by edit e1" in reasons[0]


def test_a_moving_tilted_agent_places_the_box_with_its_pose_of_that_sample(
    tmp_path: Path,
) -> None:
    # At 100000 us agent a is at (1, 2, 3), pitched 90 degrees and then turned 90 degrees:
    # its x axis points down, its y axis along -x and its z axis along +y of the world. So
    # (10, 4, 2) is at (1 - 4, 2 + 2, 3 - 10). At 0 us it stands somewhere else, level.
    scene = _scene()
    tilted = SE3.from_rpy_deg(0.0, 90.0, 90.0).translation(1.0, 2.0, 3.0)
    first = scene.agents[0]
    moving = replace(first, poses=(first.poses[0], StampedPose(STEP, tilted)))
    level_b = Agent("b", AgentType.UAV, (StampedPose(STEP, LEVEL.translation(0.0, 0.0, 25.0)),))
    scene = replace(scene, agents=(moving, level_b), annotations=scene.annotations[:1])
    rolled = SE3.from_rpy_deg(90.0, 0.0, 0.0)
    row = _row((10.0, 4.0, 2.0), 0.9, time_us=STEP, box_from_rpy=rolled)
    root = _run(tmp_path, (row,))
    patch = load_patch(_document(scene))
    patched, keys = apply_patch_with_keys(scene, patch)
    ask = replace(ASK, time_us=STEP)
    place = suggest(patched, keys, patch, scene, root, ask).places[0]
    assert place.world is not None and place.world.center == pytest.approx((-3.0, 4.0, -7.0))
    # The box's own axes are x, z and -y of the agent: down, along +y and along +x.
    turn = place.world.box_from_rpy
    assert turn.apply((1.0, 0.0, 0.0)) == pytest.approx((0.0, 0.0, -1.0), abs=1e-12)
    assert turn.apply((0.0, 1.0, 0.0)) == pytest.approx((0.0, 1.0, 0.0), abs=1e-12)
    assert turn.apply((0.0, 0.0, 1.0)) == pytest.approx((1.0, 0.0, 0.0), abs=1e-12)
    # What is added is the row, roll included; for b it is the same place seen from b.
    assert place.box is not None and place.box.box_from_rpy == rolled
    carried = suggest(patched, keys, patch, scene, root, replace(ask, for_agent="b")).places[0]
    assert carried.box is not None and carried.box.frame is BoxFrame.BODY
    assert carried.box.center == pytest.approx((-3.0, 4.0, -32.0))
    assert carried.box.box_from_rpy.apply((0.0, 0.0, 1.0)) == pytest.approx(
        (1.0, 0.0, 0.0), abs=1e-12
    )


@pytest.mark.parametrize("name", ["boxes.parquet", "run.json", "perturbation.json"])
def test_a_file_of_a_run_that_is_a_link_out_of_the_folder_is_refused(
    tmp_path: Path, name: str
) -> None:
    root = _run(tmp_path / "runs")
    path = root / RUN / (f"{SCENE}/{name}" if name == "boxes.parquet" else name)
    outside = tmp_path / f"outside-{name}"
    outside.write_bytes(path.read_bytes() if path.exists() else b"{}")
    path.unlink(missing_ok=True)
    path.symlink_to(outside)
    text = _refused(lambda: _suggest(root))
    assert "cannot be read for this scene" in text and "leaves" in text


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"agent_id": "z"}, "has no agent 'z'. Choose from: a, b, c"),
        ({"for_agent": "z"}, "has no agent 'z'"),
        ({"source": "late"}, "has no source 'late'. Its sources: fused, single"),
        ({"min_score": math.nan}, "must be a finite number"),
        ({"min_score": math.inf}, "must be a finite number"),
        ({"overlap": 0.0}, "above 0 and at most 1"),
        ({"overlap": 1.5}, "above 0 and at most 1"),
        ({"overlap": math.nan}, "above 0 and at most 1"),
        ({"run_id": "other"}, "cannot be read for this scene: run 'other' has no run.json"),
        ({"run_id": ".."}, "cannot be read for this scene"),
        ({"run_id": "a/../b"}, "cannot be recorded in a patch"),
        ({"run_id": "someone@example.org"}, "cannot be recorded in a patch"),
        ({"run_id": "x" * 201}, "cannot be recorded in a patch"),
        ({"source": "/data/fused"}, "cannot be recorded in a patch"),
    ],
)
def test_a_question_that_cannot_be_answered_says_why(
    tmp_path: Path, changes: dict[str, Any], words: str
) -> None:
    root = _run(tmp_path)
    assert words in _refused(lambda: _suggest(root, replace(ASK, **changes)))


@pytest.mark.parametrize(
    ("provenance", "beside", "words"),
    [
        ({"perturbation": {"seed": 1, "pose_noise_xy": 0.4}}, None, "injected (pose_noise_xy)"),
        ({"perturbation": {"agents": {"b": {"dropout": 0.5}}}}, None, "injected (agents)"),
        (None, '{"latency_us": 100000}', "injected (latency_us)"),
        ({"perturbation": {"pose_noise_xy": 0.0}}, '{"latency_us": 5}', "injected (latency_us)"),
        ({"perturbation": ["pose"]}, None, "a perturbation that is not an object"),
        (None, "[1]", "a perturbation that is not an object"),
        (None, "{", "cannot be read for this scene"),
        ({"eval_noise": "coperceive-fault-spec"}, None, "noise added to the model's inputs"),
        ({"eval_noise": {"xy": 0.2}}, None, "noise added to the model's inputs"),
    ],
)
def test_a_run_made_with_faults_or_noise_is_refused(
    tmp_path: Path, provenance: dict[str, object] | None, beside: str | None, words: str
) -> None:
    root = _run(tmp_path, provenance=provenance)
    if beside is not None:
        (root / RUN / "perturbation.json").write_text(beside, encoding="utf-8")
    text = _refused(lambda: _suggest(root))
    assert words in text and "Choose" in text


def test_a_run_that_records_no_fault_is_offered_and_one_that_records_nothing_says_so(
    tmp_path: Path,
) -> None:
    off = {"perturbation": {"seed": 3, "pose_noise_xy": 0.0, "latency_us": 0}}
    _patch, plan = _suggest(_run(tmp_path / "off", provenance=off))
    assert not any("faults" in note for note in plan.notes)
    _patch, plan = _suggest(_run(tmp_path / "silent", provenance=None))
    assert "does not say whether its inputs had faults" in plan.notes[1]


@pytest.mark.parametrize(
    ("row", "words"),
    [
        (_row((1.0, 0.0, 0.0), 0.5, agent_id="lorry"), "row 1: agent 'lorry' is not an agent"),
        (_row((1.0, 0.0, 0.0), 0.5, time_us=50_000), "row 1: time_us 50000 is not a pose time"),
    ],
)
def test_a_run_of_another_version_of_the_scene_is_refused(
    tmp_path: Path, row: PredictionBox, words: str
) -> None:
    root = _run(tmp_path, (ROWS[0], row))
    text = _refused(lambda: _suggest(root))
    assert "does not fit this scene as it is prepared now" in text and words in text
    assert "It may have been made on another version of the scene" in text
    assert "or its files are damaged. Run the model on this scene again" in text


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("score", math.nan),
        ("score", "0.9"),
        ("cx", math.inf),
        ("length", -4.0),
        ("qw", 0.5),
        ("qw", 1e200),  # finite, and its square is not
        ("qz", -1.7e308),
        ("frame", "ego"),
        ("category", 7),
        ("category", ""),
        ("time_us", 0.5),
        ("source", "late"),
    ],
)
def test_a_boxes_file_with_values_that_are_not_a_box_is_refused(
    tmp_path: Path, column: str, value: object
) -> None:
    root = _run(tmp_path, (ROWS[1],))
    path = root / RUN / SCENE / "boxes.parquet"
    row = {**pq.read_table(path).to_pylist()[0], column: value}
    pq.write_table(pa.Table.from_pylist([row]), path)
    assert "row 0: " in _refused(lambda: _suggest(root))


def test_absurdly_large_numbers_get_a_reason_and_never_reach_the_answer_as_not_a_number(
    tmp_path: Path,
) -> None:
    rows = (
        _row((1.7e308, 1.7e308, 0.0), 1e300, agent_id="c"),
        _row((1e200, 0.0, 0.0), -1e300, agent_id="c", size_lwh=(1e300, 1e300, 1.0)),
    )
    root = _run(tmp_path, rows)
    patch, plan = _suggest(root, replace(ASK, agent_id="c"))
    assert plan.places[0].reason == "its numbers are too large to place it in the scene."
    assert plan.places[0].world is None and plan.places[1].world is not None
    json.dumps(suggestions_view(SCENE, patch, plan), allow_nan=False)


def test_more_boxes_at_one_sample_than_can_be_compared_are_refused(tmp_path: Path) -> None:
    many = tuple(_row((10.0 * n, 50.0, 0.0), 0.5) for n in range(MAX_BOXES))
    later = _row((0.0, 0.0, 0.0), 0.5, time_us=STEP)  # another sample does not count
    _patch, plan = _suggest(_run(tmp_path / "most", (*many, later)))
    assert len(plan.places) == MAX_BOXES
    root = _run(tmp_path / "more", (*many, replace(later, time_us=0)))
    text = _refused(lambda: _suggest(root))
    assert "has 1001 boxes of this output at this sample, and at most 1000 can" in text
    assert "Choose a run that keeps fewer" in text


def test_a_run_file_that_is_no_run_is_refused_and_a_model_that_leaks_is_left_out(
    tmp_path: Path,
) -> None:
    root = _run(tmp_path, model="/data/checkpoints/best.pth")
    _patch, plan = _suggest(root)
    assert plan.model is None and "without a model" in plan.notes[-1]
    assert cast(dict[str, Any], _accept(plan, 1)[0]["prediction"])["model"] is None
    path = root / RUN / "run.json"
    whole = path.read_text(encoding="utf-8")
    deep = whole.replace('"none"', "[" * 100_000 + "]" * 100_000)
    for text in ("", "[]", whole.replace(RUN, "det-v2"), deep):
        path.write_text(text, encoding="utf-8")
        assert "Choose another run" in _refused(lambda: _suggest(root))
    path.write_text(whole.replace('"none"', "NaN"), encoding="utf-8")
    assert "noise added to the model's inputs ('nan')" in _refused(lambda: _suggest(root))


def test_only_listed_and_offered_rows_of_the_same_file_are_accepted(tmp_path: Path) -> None:
    root = _run(tmp_path)
    _patch, plan = _suggest(root)
    assert "no suggestion was accepted" in _refused(lambda: _accept(plan))
    assert "row 4 is not one of these suggestions" in _refused(lambda: _accept(plan, 1, 4))
    assert "row 1 is accepted twice" in _refused(lambda: _accept(plan, 1, 1))
    refused = _refused(lambda: _accept(plan, 1, 0))
    assert "row 0 cannot be added: a already has a box here" in refused
    assert "Nothing was written" in refused
    stale = _refused(lambda: suggestion_edits(plan, [(1, None)], boxes_sha256="0" * 64))
    assert "changed after the suggestions were read" in stale


def test_the_digest_is_the_one_of_the_rows_read(tmp_path: Path) -> None:
    root = _run(tmp_path)
    rows, digest = read_boxes_with_digest(root, RUN, SCENE)
    assert rows == read_boxes(root, RUN, SCENE) == ROWS
    path = root / RUN / SCENE / "boxes.parquet"
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert pq.read_schema(path).names == BOX_SCHEMA.names


def test_check_history_names_the_run_of_an_accepted_box(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _run(tmp_path / "runs")
    scenes = tmp_path / "scenes"
    write_scene(_scene(), scenes / SCENE)
    path = create_patch(scenes, _scene(), "review-1")
    _patch, plan = _suggest(root)
    append_step(scenes, _scene(), "review-1", _accept(plan, 1, 5), expected_entries=0)
    append_entry(scenes, _scene(), "review-1", {"entry": "undo"}, expected_entries=2)
    main(["patches", "check", str(path), "--history"])
    assert capsys.readouterr().out.splitlines()[1:] == [
        f"  e1  edit  add undone (step e1) (from run {RUN}, row 1, score 0.6)",
        f"  e2  edit  add undone (step e1) (from run {RUN}, row 5, score 0.6)",
        "  u3  undo  of e1",
    ]


# --- the routes -----------------------------------------------------------------------------

BASE = f"/api/scenes/{SCENE}/patches/review-1"
QUERY = {"run_id": RUN, "agent_id": "a", "source": "fused", "time_us": 0}


def _client(scenes: Path, *, runs: bool = True, token: str | None = None) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, text and JSON.
    write_scene(_scene(), scenes / SCENE)
    (scenes / SCENE / "COMPLETE.json").write_text("{}", encoding="utf-8")
    create_patch(scenes, _scene(), "review-1")
    if runs:
        _run(scenes / "predictions")
    return TestClient(create_app(root=scenes, token=token))


def _files(scenes: Path) -> dict[str, bytes]:
    found = [path for path in (scenes / SCENE).rglob("*") if path.is_file()]
    found += [path for path in (scenes / "predictions").rglob("*") if path.is_file()]
    return {str(path): path.read_bytes() for path in found}


def _post(client: Any, body: dict[str, Any], expected: int = 0) -> Any:
    payload = {**QUERY, "expected_entries": expected, **body}
    return client.post(f"{BASE}/suggestions", json=payload, headers=CSRF)


def test_the_routes_show_the_suggestions_add_the_accepted_ones_and_undo_them_at_once(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    before = _files(tmp_path)
    asked = client.get(f"{BASE}/suggestions", params=QUERY)
    assert asked.status_code == 200, asked.text
    plan = asked.json()
    patch, found = _suggest(tmp_path / "predictions")
    assert plan == suggestions_view(SCENE, patch, found)
    assert (plan["entries"], plan["for_agent"], plan["overlap"]) == (0, "a", 0.5)
    first = plan["suggestions"][0]
    assert (first["row"], first["scene_class"], first["yaw_deg"]) == (2, False, pytest.approx(90))
    assert read_patch_file(tmp_path, SCENE, "review-1")[2].history == ()

    accept = [{"row": 1, "track_id": "31"}, {"row": 2}]
    body = {"boxes_sha256": plan["boxes_sha256"], "accept": accept, "note": "both are real"}
    done = _post(client, body)
    assert done.status_code == 200, done.text
    history = done.json()
    assert (history["entries"], history["undo_target"]) == (2, "e1")
    entries = [row["entry"] for row in history["history"]]
    assert [(entry["track_id"], entry["prediction"]["row"]) for entry in entries] == [
        ("31", 1),
        (None, 2),
    ]
    frame = client.get(f"{BASE}/frame", params={"time_us": 0}).json()
    drawn = [box for box in frame["boxes"] if box.get("added_by")]
    assert [box["category"] for box in drawn] == ["car", "truck"]
    assert drawn[0]["center"] == pytest.approx([10.0, 20.0, 0.5])
    undone = client.post(f"{BASE}/undo", json={"expected_entries": 2}, headers=CSRF)
    assert undone.status_code == 200 and undone.json()["edits_in_effect"] == 0
    stored = read_scene(tmp_path / SCENE, points=False)
    assert apply_patch(stored, read_patch_file(tmp_path, SCENE, "review-1")[2]).scene == stored
    assert _files(tmp_path) == before


def test_a_refused_request_writes_nothing(tmp_path: Path) -> None:
    client = _client(tmp_path)
    path = tmp_path / "annotation-patches" / SCENE / "review-1.json"
    digest = client.get(f"{BASE}/suggestions", params=QUERY).json()["boxes_sha256"]
    good = {"boxes_sha256": digest, "accept": [{"row": 1}]}
    before = path.read_bytes()
    for wrong, status, words in (
        ({**good, "accept": [{"row": True}]}, 422, ""),
        ({**good, "accept": [{"row": 1, "score": 1.0}]}, 422, ""),
        ({**good, "min_score": "0.5"}, 422, ""),
        ({**good, "min_score": 10**400}, 400, "must be a finite number"),
        ({**good, "overlap": 10**400}, 400, "above 0 and at most 1"),
        ({**good, "path": "x"}, 422, ""),
        ({**good, "accept": []}, 400, "Choose at least one"),
        ({**good, "accept": [{"row": 0}]}, 400, "already has a box here"),
        ({**good, "accept": [{"row": 1, "track_id": "7"}]}, 400, "track id '7'"),
        ({**good, "accept": [{"row": 1, "track_id": ""}]}, 400, "track_id: must be a non-empty"),
        ({**good, "note": "from /data/labels"}, 400, "absolute path"),
        ({**good, "boxes_sha256": "0" * 64}, 400, "Ask for the suggestions again"),
        ({**good, "min_score": 0.9}, 400, "below your minimum"),
    ):
        answer = _post(client, wrong)
        assert (answer.status_code, words in answer.text) == (status, True), (wrong, answer.text)
    unusable = client.get(f"{BASE}/suggestions", params={**QUERY, "min_score": "nan"})
    assert unusable.status_code == 400 and "finite number" in unusable.json()["detail"]
    stale = _post(client, good, expected=3)
    assert stale.status_code == 409 and "its log has 0 entries" in stale.json()["detail"]
    assert path.read_bytes() == before
    # An ordinary edit cannot claim that a run predicted it.
    claimed = {"expected_entries": 0, "op": "delete", "agent_id": "a", "time_us": 0}
    claimed = {**claimed, "box": {"track_id": "7"}, "prediction": {}}
    assert client.post(f"{BASE}/entries", json=claimed, headers=CSRF).status_code == 422


def test_a_run_that_changed_after_the_list_was_read_adds_nothing(tmp_path: Path) -> None:
    client = _client(tmp_path)
    runs = tmp_path / "predictions"
    path = tmp_path / "annotation-patches" / SCENE / "review-1.json"
    before = path.read_bytes()
    digest = client.get(f"{BASE}/suggestions", params=QUERY).json()["boxes_sha256"]
    accept = {"boxes_sha256": digest, "accept": [{"row": 1}]}
    # Written again under its id, with another box in the row the person chose.
    write_run(runs, RUN, META, (ROWS[0], replace(ROWS[1], center=(21.0, 0.0, 0.5))), force=True)
    answer = _post(client, accept)
    assert answer.status_code == 400 and "changed after the suggestions" in answer.json()["detail"]
    # The same boxes again, but the run now records a fault, in either place.
    write_run(runs, RUN, META, ROWS, force=True)
    (runs / RUN / "perturbation.json").write_text('{"latency_us": 100000}', encoding="utf-8")
    answer = _post(client, accept)
    assert answer.status_code == 400 and "injected (latency_us)" in answer.json()["detail"]
    (runs / RUN / "perturbation.json").unlink()
    faulty = replace(META, provenance={"perturbation": {"pose_noise_xy": 0.4}})
    write_run(runs, RUN, faulty, ROWS, force=True)
    answer = _post(client, accept)
    assert answer.status_code == 400 and "injected (pose_noise_xy)" in answer.json()["detail"]
    assert path.read_bytes() == before
    write_run(runs, RUN, META, ROWS, force=True)
    assert _post(client, accept).status_code == 200


def test_an_app_without_runs_says_so_and_the_routes_need_the_token(tmp_path: Path) -> None:
    client = _client(tmp_path / "plain", runs=False)
    answer = client.get(f"{BASE}/suggestions", params=QUERY)
    assert answer.status_code == 400 and "without a folder of runs" in answer.json()["detail"]
    client = _client(tmp_path / "locked", token="made-up-token")
    assert client.get(f"{BASE}/suggestions", params=QUERY).status_code == 401
    assert client.post(f"{BASE}/suggestions", json={}, headers=CSRF).status_code == 401
