# SPDX-License-Identifier: Apache-2.0
"""Agent disagreement: every record kind against its definition, on synthetic scenes."""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive import cli
from coperceive.assoc import AssociationKind, associate
from coperceive.diagnostics import shared_objects
from coperceive.disagreement import (
    COUNT_KEYS,
    DisagreementError,
    DisagreementThresholds,
    SceneDisagreement,
    check_report,
    disagreement_report,
    render_summary,
    scene_disagreement,
    scene_json,
    write_report,
)
from coperceive.evaluation.failures import FailureWeights
from coperceive.evaluation.union import PAIR_MIN_GATE_M, PAIR_SIZE_FRACTION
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
from coperceive.se3 import SE3
from coperceive.store import write_scene
from coperceive.validate import Thresholds

from tests.cooperative import cooperative_scene

ROOT = Path(__file__).parents[1]
SCHEMA = json.loads((ROOT / "docs/spec/disagreement.schema.json").read_text(encoding="utf-8"))
SIZE = (4.0, 2.0, 1.5)
ORIGIN = (0.0, 0.0, 0.0)
HALF_TURN = SE3(0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)  # yaw exactly 180 degrees


def _agent(agent_id: str, times: Sequence[int], *, x: float = 0.0, yaw: float = 0.0) -> Agent:
    pose = SE3.from_rpy_deg(0.0, 0.0, yaw).translation(x, 0.0, 0.0)
    return Agent(agent_id, AgentType.VEHICLE, tuple(StampedPose(t, pose) for t in times))


def _box(
    agent_id: str,
    time_us: int,
    track_id: str | None,
    center: tuple[float, float, float],
    *,
    size: tuple[float, float, float] = SIZE,
    category: str = "car",
    rotation: SE3 | None = None,
    frame: BoxFrame = BoxFrame.WORLD,
) -> Annotation:
    turn = SE3.identity() if rotation is None else rotation
    return Annotation(agent_id, time_us, track_id, category, center, size, turn, None, frame)


def _scene(agents: Sequence[Agent], annotations: Sequence[Annotation]) -> Scene:
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id="synthetic",
        world_frame="test-world",
        clock=Clock("us", "synthetic disagreement fixture"),
        agents=tuple(agents),
        sensors=(),
        annotations=tuple(annotations),
        objects=shared_objects(tuple(annotations)),
    )


def _two(*annotations: Annotation, times: Sequence[int] = (0,)) -> Scene:
    return _scene((_agent("a", times), _agent("b", times)), annotations)


def _pair(theirs: Annotation, time_us: int = 0) -> Scene:
    """Agent a's box of object 7 at the origin, and agent b's box of it."""
    return _two(_box("a", time_us, "7", ORIGIN), theirs)


def _kinds(result: SceneDisagreement) -> list[str]:
    return [record.kind for record in result.records]


def _counts(**values: int) -> dict[str, int]:
    """Every count key, zero unless named."""
    return {**dict.fromkeys(COUNT_KEYS, 0), **values}


def _listed(result: SceneDisagreement) -> list[tuple[object, ...]]:
    return [
        (record.time_us, record.listed_adjacent, record.adjacent_time_us, record.score)
        for record in result.records
    ]


def test_defaults_are_values_the_repository_already_uses() -> None:
    limits = DisagreementThresholds()
    assert limits.center_m == FailureWeights().loc_centre_m == 1.0
    assert limits.yaw_deg == FailureWeights().loc_yaw_deg == 15.0
    assert limits.timing_ms * 1000 == Thresholds().sync_tolerance_us == 0
    assert limits.match_center_m == PAIR_MIN_GATE_M == Thresholds().computed_max_center_m
    assert limits.match_size_fraction == PAIR_SIZE_FRACTION == Thresholds().computed_size_fraction
    assert limits.size_m == 0.5  # new: half the centre limit
    for bad in (-1.0, math.nan, math.inf):
        with pytest.raises(DisagreementError, match="Give a value of 0 or more"):
            DisagreementThresholds(center_m=bad)
    with pytest.raises(DisagreementError, match="from 0 to 180"):
        DisagreementThresholds(yaw_deg=181.0)


def test_a_known_offset_in_a_rotated_agent_frame() -> None:
    # Agent b sits at (10, 0, 0) turned 90 degrees, so its body point (5.8, -10.6, 0.5) is
    # the world point (10 + 10.6, 0 + 5.8, 0.5) = (20.6, 5.8, 0.5): 0.6 m and 0.8 m from a's box.
    agents = (_agent("a", (0,)), _agent("b", (0,), x=10.0, yaw=90.0))
    in_body = _box(
        "b",
        0,
        "7",
        (5.8, -10.6, 0.5),
        rotation=SE3.from_rpy_deg(0.0, 0.0, -90.0),
        frame=BoxFrame.BODY,
    )
    in_world = _box("b", 0, "7", (20.6, 5.8, 0.5))
    tight = DisagreementThresholds(center_m=0.5)
    for theirs in (in_body, in_world):
        scene = _scene(agents, (_box("a", 0, "7", (20.0, 5.0, 0.5)), theirs))
        result = scene_disagreement(scene, thresholds=tight)
        assert _kinds(result) == ["geometry"]
        record = result.records[0]
        assert record.center_m == pytest.approx(1.0, abs=1e-9)
        assert record.yaw_deg == pytest.approx(0.0, abs=1e-9)
        assert record.size_m == (0.0, 0.0, 0.0)
        assert record.exceeded == ("center",)
        assert (record.agent_a, record.agent_b, record.time_us) == ("a", "b", 0)
        assert (record.track_id_a, record.track_id_b, record.match) == ("7", "7", "shared_track")
        assert (record.row_a, record.row_b) == (0, 1)
        assert record.center_a == (20.0, 5.0, 0.5)
        assert result.score == 1.0
        assert result.shared_center_m == pytest.approx((1.0,), abs=1e-9)
        assert _kinds(scene_disagreement(scene, thresholds=DisagreementThresholds(2.0))) == []


def test_a_body_box_of_a_rolled_agent_is_placed_with_the_pose_rotation_first() -> None:
    # Agent b sits at (10, 0, 0) rolled by half a turn. Its body point (5, 2, 1) is the world
    # point (10 + 5, -2, -1), and a body yaw of +30 degrees is a world yaw of -30 degrees:
    # the world rotation is R_pose @ R_box. The other order would give +30 degrees.
    rolled = SE3.from_rpy_deg(180.0, 0.0, 0.0).translation(10.0, 0.0, 0.0)
    agents = (_agent("a", (0,)), Agent("b", AgentType.VEHICLE, (StampedPose(0, rolled),)))
    turned = SE3.from_rpy_deg(0.0, 0.0, 30.0)
    theirs = _box("b", 0, "7", (5.0, 2.0, 1.0), rotation=turned, frame=BoxFrame.BODY)
    for world_yaw, difference in ((-30.0, 0.0), (30.0, 60.0)):
        rotation = SE3.from_rpy_deg(0.0, 0.0, world_yaw)
        ours = _box("a", 0, "7", (15.0, -2.0, -1.0), rotation=rotation)
        result = scene_disagreement(_scene(agents, (ours, theirs)))
        assert result.shared_center_m == pytest.approx((0.0,), abs=1e-9)
        assert result.shared_yaw_deg == pytest.approx((difference,), abs=1e-9)
        assert _kinds(result) == (["geometry"] if difference > 0.0 else [])


def test_a_yaw_difference_across_the_wrap_is_small_and_a_half_turn_is_not_folded() -> None:
    def pair(yaw_a: SE3, yaw_b: SE3) -> Scene:
        at = (10.0, 0.0, 0.0)
        return _two(_box("a", 0, "7", at, rotation=yaw_a), _box("b", 0, "7", at, rotation=yaw_b))

    wrap = pair(SE3.from_rpy_deg(0.0, 0.0, 179.0), SE3.from_rpy_deg(0.0, 0.0, -179.0))
    assert _kinds(scene_disagreement(wrap)) == []  # 2 degrees, under the default 15
    record = scene_disagreement(wrap, thresholds=DisagreementThresholds(yaw_deg=1.0)).records[0]
    assert record.yaw_deg == pytest.approx(2.0, abs=1e-9)
    assert record.exceeded == ("yaw",)

    flipped = scene_disagreement(pair(SE3.identity(), HALF_TURN)).records[0]
    assert flipped.yaw_deg == 180.0  # as the evaluator: a box is not its own mirror image
    assert flipped.exceeded == ("yaw",)


def test_a_size_difference_on_one_axis() -> None:
    at = (10.0, 0.0, 0.0)
    scene = _two(_box("a", 0, "7", at), _box("b", 0, "7", at, size=(4.75, 2.0, 1.5)))
    result = scene_disagreement(scene)
    assert _kinds(result) == ["geometry"]
    assert result.records[0].size_m == (0.75, 0.0, 0.0)
    assert result.records[0].exceeded == ("length",)
    assert result.records[0].center_m == 0.0
    taller = _two(_box("a", 0, "7", at), _box("b", 0, "7", at, size=(4.0, 2.0, 2.25)))
    assert scene_disagreement(taller).records[0].exceeded == ("height",)


@pytest.mark.parametrize(
    ("name", "value", "scene"),
    [
        # 0.75 and 1.0 apart on two axes: exactly 1.25 m (a 3-4-5 triangle).
        ("center_m", 1.25, _pair(_box("b", 0, "7", (0.75, 1.0, 0.0)))),
        ("yaw_deg", 180.0, _pair(_box("b", 0, "7", ORIGIN, rotation=HALF_TURN))),
        ("size_m", 0.75, _pair(_box("b", 0, "7", ORIGIN, size=(4.0, 2.75, 1.5)))),
        ("timing_ms", 10.0, _pair(_box("b", 160_000, "7", ORIGIN), 150_000)),
    ],
)
def test_a_value_equal_to_its_threshold_is_not_reported(
    name: str, value: float, scene: Scene
) -> None:
    loose = {"center_m": 100.0, "yaw_deg": 180.0, "size_m": 100.0, "timing_ms": 1000.0}
    at_edge = DisagreementThresholds(**{**loose, name: value})
    assert scene_disagreement(scene, thresholds=at_edge).records == ()
    below = DisagreementThresholds(**{**loose, name: math.nextafter(value, 0.0)})
    found = scene_disagreement(scene, thresholds=below).records
    assert len(found) == 1
    assert found[0].kind == ("timing" if name == "timing_ms" else "geometry")
    measured = {
        "center_m": found[0].center_m,
        "yaw_deg": found[0].yaw_deg,
        "size_m": None if found[0].size_m is None else max(found[0].size_m),
        "timing_ms": found[0].gap_ms,
    }
    assert measured[name] == value


def _presence_scene() -> Scene:
    times = (0, 100_000, 200_000)
    boxes: list[Annotation] = []
    for time_us in times:
        boxes.append(_box("a", time_us, "7", (10.0, 0.0, 0.0)))
        boxes.append(_box("a", time_us, "8", (30.0, 0.0, 0.0)))
        boxes.append(_box("b", time_us, "9", (60.0, 0.0, 0.0)))
        if time_us != 100_000:
            boxes.append(_box("b", time_us, "7", (10.0, 0.0, 0.0)))
    boxes.append(_box("a", 200_000, None, (90.0, 0.0, 0.0)))
    return _two(*boxes, times=times)


def test_presence_is_split_by_what_the_scene_records() -> None:
    scene = _presence_scene()
    recorded = scene_disagreement(scene, adapter="opv2v")
    assert recorded.seen_by["available"] is True
    assert set(_kinds(recorded)) == {"presence"}
    # Object 7 is in b's own list one label time before and one after. Objects 8 and 9 are
    # never in the other agent's list. The box without a track id cannot be followed.
    assert recorded.counts == _counts(presence_both=1, presence_neither=6, presence_unknown=1)
    gap = [record for record in recorded.records if record.listed_adjacent == "both"]
    assert len(gap) == 1
    assert (gap[0].time_us, gap[0].agent_a, gap[0].agent_b) == (100_000, "a", "b")
    assert (gap[0].track_id_a, gap[0].row_a, gap[0].score) == ("7", 4, 1.0)
    assert gap[0].adjacent_time_us == (0, 200_000)
    assert gap[0].center_a == (10.0, 0.0, 0.0)
    assert [(sample.time_us, sample.score) for sample in recorded.samples] == [
        (0, 0.0),
        (100_000, 1.0),
        (200_000, 0.0),
    ]
    assert recorded.score == 1.0
    untracked = [record for record in recorded.records if record.track_id_a is None]
    assert [record.listed_adjacent for record in untracked] == ["unknown"]
    assert untracked[0].adjacent_time_us == (100_000, None)

    # The same boxes in a dataset that records no observer: every record is unknown.
    for adapter in ("v2xset", "v2v4real", "dair-v2x-c", "generic", None):
        unknown = scene_disagreement(scene, adapter=adapter)
        assert unknown.seen_by["available"] is False
        assert unknown.counts == _counts(presence_unknown=8)
        assert unknown.score == 0.0


def _followed(*times_b_lists_7: int) -> SceneDisagreement:
    """a lists car 7 at four label times and b at the given ones; both list car 9 at all four."""
    times = (0, 100_000, 200_000, 300_000)
    boxes: list[Annotation] = []
    for time_us in times:
        boxes.append(_box("a", time_us, "9", (60.0, 0.0, 0.0)))
        boxes.append(_box("b", time_us, "9", (60.0, 0.0, 0.0)))
        boxes.append(_box("a", time_us, "7", (10.0, 0.0, 0.0)))
    boxes += [_box("b", time_us, "7", (10.0, 0.0, 0.0)) for time_us in times_b_lists_7]
    return scene_disagreement(_two(*boxes, times=times), adapter="opv2v")


def test_listed_adjacent_states_what_the_other_list_holds_and_only_a_gap_scores() -> None:
    # A gap: listed one label time before and one after.
    gap = _followed(0, 100_000, 300_000)
    assert _listed(gap) == [(200_000, "both", (100_000, 300_000), 1.0)]
    assert gap.score == 1.0
    # The object leaves b's list: listed before only, then at neither neighbour.
    leaves = _followed(0, 100_000)
    assert _listed(leaves) == [
        (200_000, "before", (100_000, 300_000), 0.0),
        (300_000, "neither", (200_000, None), 0.0),
    ]
    # The object enters b's list.
    enters = _followed(200_000, 300_000)
    assert _listed(enters) == [
        (0, "neither", (None, 100_000), 0.0),
        (100_000, "after", (0, 200_000), 0.0),
    ]
    # The first and the last label time have one neighbour: never both, never scored.
    ends = _followed(100_000, 200_000)
    assert _listed(ends) == [
        (0, "after", (None, 100_000), 0.0),
        (300_000, "before", (200_000, None), 0.0),
    ]
    never = _followed()
    assert [row[1] for row in _listed(never)] == ["neither", "neither", "neither", "neither"]
    assert leaves.score == enters.score == ends.score == never.score == 0.0
    assert leaves.counts == _counts(presence_before=1, presence_neither=1)
    assert enters.counts == _counts(presence_after=1, presence_neither=1)

    # One label time: the other agent has no neighbouring list to look at.
    alone = _two(
        _box("a", 0, "7", (10.0, 0.0, 0.0)),
        _box("a", 0, "9", (60.0, 0.0, 0.0)),
        _box("b", 0, "9", (60.0, 0.0, 0.0)),
    )
    assert _listed(scene_disagreement(alone, adapter="opv2v")) == [
        (0, "unknown", (None, None), 0.0)
    ]


def test_an_object_one_of_three_agents_lists_gives_a_record_per_other_agent() -> None:
    agents = tuple(_agent(name, (0, 100_000)) for name in ("a", "b", "c"))
    boxes = [
        _box(name, time_us, "9", (60.0, 0.0, 0.0)) for name in "abc" for time_us in (0, 100_000)
    ]
    boxes.append(_box("a", 0, "7", (10.0, 0.0, 0.0)))
    result = scene_disagreement(_scene(agents, boxes), adapter="opv2v")
    assert [(pair.agent_a, pair.agent_b) for pair in result.pairs] == [
        ("a", "b"),
        ("a", "c"),
        ("b", "c"),
    ]
    found = [(r.kind, r.agent_a, r.agent_b, r.track_id_a, r.row_a) for r in result.records]
    assert found == [("presence", "a", "b", "7", 6), ("presence", "a", "c", "7", 6)]
    assert _listed(result) == [(0, "neither", (None, 100_000), 0.0)] * 2
    assert [pair.counts for pair in result.pairs] == [
        _counts(presence_neither=1),
        _counts(presence_neither=1),
        _counts(),
    ]


def test_the_worked_example_of_the_guide() -> None:
    times = (0, 100_000, 200_000)
    boxes: list[Annotation] = []
    for time_us in times:
        boxes.append(_box("a", time_us, "9", (60.0, 0.0, 0.0)))
        boxes.append(_box("b", time_us, "9", (60.0, 0.0, 0.0)))
        boxes.append(_box("a", time_us, "8", (30.0, 0.0, 0.0)))
        boxes.append(_box("a", time_us, "7", (10.0, 0.0, 0.0)))
    boxes.append(_box("b", 0, "7", (10.0, 0.0, 0.0)))
    turned = SE3.from_rpy_deg(0.0, 0.0, 3.0)
    boxes.append(_box("b", 200_000, "7", (11.4, 0.0, 0.0), rotation=turned))
    result = scene_disagreement(_two(*boxes, times=times), adapter="opv2v")
    assert result.counts == _counts(presence_both=1, presence_neither=3, geometry=1)
    assert [sample.score for sample in result.samples] == [0.0, 1.0, 1.0]
    assert result.score == 2.0
    geometry = result.records[-1]
    assert (geometry.kind, geometry.exceeded) == ("geometry", ("center",))
    assert geometry.center_m == pytest.approx(1.4)
    assert geometry.yaw_deg == pytest.approx(3.0)


def test_class_disagreement_by_id_and_by_position() -> None:
    by_id = _two(
        _box("a", 0, "5", (10.0, 0.0, 0.0)),
        _box("b", 0, "5", (10.0, 0.0, 0.0), category="truck"),
    )
    assert by_id.objects == ()  # the scene does not promote an id with two categories
    result = scene_disagreement(by_id)
    assert _kinds(result) == ["class"]
    record = result.records[0]
    assert (record.match, record.category_a, record.category_b) == ("same_id", "car", "truck")
    assert record.center_m is None and record.exceeded == ()
    assert result.pairs[0].matched == {"shared_track": 0, "same_id": 1, "computed": 0}

    by_position = _two(
        _box("a", 0, None, (10.0, 0.0, 0.0)),
        _box("b", 0, None, (10.5, 0.0, 0.0), category="van"),
    )
    result = scene_disagreement(by_position)
    assert _kinds(result) == ["class"]
    assert result.records[0].match == "computed"
    assert result.pairs[0].matched == {"shared_track": 0, "same_id": 0, "computed": 1}


def test_an_id_the_scene_did_not_promote_pairs_only_inside_the_gate() -> None:
    def pair(dx: float, dy: float) -> Scene:
        theirs = _box("b", 0, "5", (10.0 + dx, dy, 0.0), size=(6.0, 2.5, 2.0), category="truck")
        return _two(_box("a", 0, "5", (10.0, 0.0, 0.0)), theirs)

    # The gate is max(2 m, 0.5 x the longer length of 6 m) = 3 m.
    inside = scene_disagreement(pair(1.5, 2.0))  # 2.5 m apart (a 3-4-5 triangle)
    assert _kinds(inside) == ["geometry", "class"]
    geometry = inside.records[0]
    assert (geometry.match, geometry.center_m) == ("same_id", 2.5)
    assert geometry.size_m == (2.0, 0.5, 0.5)
    assert geometry.exceeded == ("center", "length")  # 0.5 m is equal to the size limit
    assert inside.score == 2.0
    at_gate = scene_disagreement(pair(3.0, 0.0))
    assert at_gate.pairs[0].matched == {"shared_track": 0, "same_id": 1, "computed": 0}
    assert _kinds(at_gate) == ["geometry", "class"]

    # Further apart the id alone is no evidence: two objects, and no class record.
    outside = scene_disagreement(pair(3.5, 0.0))
    assert outside.pairs[0].matched == {"shared_track": 0, "same_id": 0, "computed": 0}
    found = [(r.kind, r.agent_a, r.agent_b, r.track_id_a, r.row_a) for r in outside.records]
    assert found == [("presence", "a", "b", "5", 0), ("presence", "b", "a", "5", 1)]
    assert outside.counts == _counts(presence_unknown=2)
    assert outside.score == 0.0


def test_boxes_with_different_ids_the_two_agents_share_are_two_objects() -> None:
    here, there = (10.0, 0.0, 0.0), (11.5, 0.0, 0.0)
    boxes = [
        _box("a", 0, "7", here),
        _box("b", 0, "7", here),
        _box("a", 0, "8", there),
        _box("b", 0, "8", there),
        _box("a", 100_000, "7", here),  # row 4
        _box("b", 100_000, "8", there),  # row 5: 1.5 m away, inside the 2 m gate
        _box("a", 200_000, "7", here),
        _box("b", 200_000, None, (10.5, 0.0, 0.0)),
    ]
    scene = _two(*boxes, times=(0, 100_000, 200_000))
    assert [obj.track_id for obj in scene.objects] == ["7", "8"]
    result = scene_disagreement(scene, adapter="opv2v")
    # At 100 ms the two agents name different objects of the ids they share: no pair, no
    # geometry record. At 200 ms a box without an id is still paired by position.
    found = [(r.time_us, r.kind, r.agent_a, r.agent_b, r.track_id_a) for r in result.records]
    assert found == [
        (100_000, "presence", "a", "b", "7"),
        (100_000, "presence", "b", "a", "8"),
    ]
    assert [record.row_a for record in result.records] == [4, 5]
    assert _listed(result) == [(100_000, "before", (0, 200_000), 0.0)] * 2
    assert result.pairs[0].matched == {"shared_track": 2, "same_id": 0, "computed": 1}
    assert result.counts == _counts(presence_before=2)

    # Ids the two agents never share say nothing: the same two boxes are paired by position.
    apart = scene_disagreement(_two(_box("a", 0, "7", here), _box("b", 0, "8", there)))
    assert _kinds(apart) == ["geometry"]
    assert (apart.records[0].match, apart.records[0].center_m) == ("computed", 1.5)


def test_two_boxes_of_one_agent_with_one_id_pair_in_row_order() -> None:
    near, far = (10.0, 0.0, 0.0), (20.0, 0.0, 0.0)
    one = _two(_box("a", 0, "7", near), _box("a", 0, "7", far), _box("b", 0, "7", far))
    result = scene_disagreement(one)
    # a's first row takes b's only box of that id, although a's second row is in its place.
    found = [(r.kind, r.match, r.row_a, r.row_b, r.center_m) for r in result.records]
    assert found == [("presence", None, 1, None, None), ("geometry", "shared_track", 0, 2, 10.0)]

    two = _two(
        _box("a", 0, "7", near),
        _box("a", 0, "7", far),
        _box("b", 0, "7", far),
        _box("b", 0, "7", near),
    )
    result = scene_disagreement(two)
    found = [(r.kind, r.match, r.row_a, r.row_b, r.center_m) for r in result.records]
    assert found == [
        ("geometry", "shared_track", 0, 2, 10.0),
        ("geometry", "shared_track", 1, 3, 10.0),
    ]


def test_agents_without_shared_ids_are_matched_by_position() -> None:
    scene = _two(
        _box("a", 0, "a1", (10.0, 0.0, 0.0)),
        _box("a", 0, "a2", (30.0, 0.0, 0.0)),
        _box("a", 0, "a3", (50.0, 0.0, 0.0)),
        _box("b", 0, "b1", (10.5, 0.0, 0.0)),
        _box("b", 0, "b2", (40.0, 0.0, 0.0)),
        _box("b", 0, "b3", (52.0, 0.0, 0.0)),
    )
    assert scene.objects == ()
    result = scene_disagreement(scene)
    assert result.pairs[0].matched == {"shared_track": 0, "same_id": 0, "computed": 2}
    # a1-b1 are 0.5 m apart: one object, inside every threshold. a3-b3 are exactly at the
    # gate max(2 m, 0.5 x 4 m) = 2 m: still one object, and 2 m is above the 1 m centre limit.
    # a2 and b2 are 10 m apart: two objects, each missing from the other list.
    assert [(r.kind, r.track_id_a, r.track_id_b) for r in result.records] == [
        ("presence", "a2", None),
        ("geometry", "a3", "b3"),
        ("presence", "b2", None),
    ]
    geometry = result.records[1]
    assert (geometry.match, geometry.center_m, geometry.exceeded) == ("computed", 2.0, ("center",))
    assert [row[1] for row in _listed(result)] == ["unknown", None, "unknown"]
    assert (result.records[2].agent_a, result.records[2].agent_b) == ("b", "a")
    apart = scene_disagreement(scene, thresholds=DisagreementThresholds(match_center_m=0.25))
    assert apart.pairs[0].matched["computed"] == 2  # the size part of the gate still holds
    strict = DisagreementThresholds(match_center_m=0.25, match_size_fraction=0.0)
    assert scene_disagreement(scene, thresholds=strict).counts["presence_unknown"] == 6


def test_timing_mismatch_in_milliseconds() -> None:
    times = (0, 100_000, 200_000, 300_000)
    boxes = [_box("a", time_us, "7", (10.0, 0.0, 0.0)) for time_us in times]
    boxes += [_box("b", time_us, "7", (10.0, 0.0, 0.0)) for time_us in times if time_us != 200_000]
    # b was not recorded at 200 ms: it has no pose sample there.
    dropped = _scene((_agent("a", times), _agent("b", (0, 100_000, 300_000))), boxes)
    result = scene_disagreement(dropped)
    assert _kinds(result) == ["timing"]
    record = result.records[0]
    # b's label times 100 ms before and after are equally near: the earlier one is named.
    assert (record.time_us, record.agent_a, record.agent_b) == (200_000, "a", "b")
    assert (record.other_time_us, record.gap_ms, record.agent_b_has_pose) == (100_000, 100.0, False)
    pair = result.pairs[0]
    assert (pair.samples_compared, pair.samples_offset, pair.samples_skipped) == (3, 1, 0)
    assert pair.samples_offset_with_pose == 0
    assert [sample.score for sample in result.samples] == [0.0, 0.0, 1.0, 0.0]
    assert result.counts == _counts(timing=1)
    at_edge = DisagreementThresholds(timing_ms=100.0)
    assert scene_disagreement(dropped, thresholds=at_edge).records == ()

    # The same lists when b has a pose sample at 200 ms: its list may simply be empty there.
    # The record is kept and counted apart, and it adds nothing to the score.
    result = scene_disagreement(_two(*boxes, times=times))
    record = result.records[0]
    assert (record.kind, record.time_us, record.gap_ms) == ("timing", 200_000, 100.0)
    assert (record.agent_b_has_pose, record.score) == (True, 0.0)
    assert result.counts == _counts(timing_with_pose=1)
    assert result.pairs[0].samples_offset_with_pose == result.pairs[0].samples_offset == 1
    assert result.score == 0.0

    # Two label times that are each other's nearest give one record, at the earlier time.
    late = _scene(
        (_agent("a", (150_000,)), _agent("b", (160_000,))),
        (_box("a", 150_000, "7", (10.0, 0.0, 0.0)), _box("b", 160_000, "7", (10.0, 0.0, 0.0))),
    )
    result = scene_disagreement(late)
    assert [(r.kind, r.time_us, r.other_time_us, r.gap_ms) for r in result.records] == [
        ("timing", 150_000, 160_000, 10.0),
    ]
    assert (result.records[0].agent_b_has_pose, result.records[0].score) == (False, 1.0)
    assert (result.pairs[0].samples_compared, result.pairs[0].samples_offset) == (0, 2)
    assert result.pairs[0].samples_offset_with_pose == 0


def test_one_labelling_agent_has_no_pairs() -> None:
    alone = _scene((_agent("a", (0,)),), (_box("a", 0, "7", (10.0, 0.0, 0.0)),))
    result = scene_disagreement(alone)
    assert (result.agents, result.pairs, result.records, result.score) == (("a",), (), (), 0.0)
    assert [(sample.time_us, sample.score) for sample in result.samples] == [(0, 0.0)]

    silent = _two(_box("a", 0, "7", (10.0, 0.0, 0.0)))
    result = scene_disagreement(silent)
    assert (result.agents, result.unlabelled_agents) == (("a",), ("b",))
    assert result.pairs == () and result.records == ()


def test_a_body_box_without_a_pose_sample_is_counted_and_not_compared() -> None:
    agents = (_agent("a", (0,)), _agent("b", (0, 100_000)))
    scene = _scene(
        agents,
        (
            _box("a", 100_000, "7", (10.0, 0.0, 0.0), frame=BoxFrame.BODY),
            _box("b", 100_000, "7", (10.0, 0.0, 0.0)),
        ),
    )
    result = scene_disagreement(scene)
    assert result.boxes_unplaced == 1
    assert result.records == ()
    assert (result.pairs[0].samples_compared, result.pairs[0].samples_skipped) == (0, 1)


def test_the_cooperative_fixture_gives_these_records_and_scores() -> None:
    scene = cooperative_scene()
    before = copy.deepcopy(scene)
    result = scene_disagreement(scene)
    assert scene == before  # the scene is not changed
    assert result == scene_disagreement(cooperative_scene())  # the same input, the same output
    assert result.agents == ("vehicle", "uav", "mast")
    assert [(pair.agent_a, pair.agent_b) for pair in result.pairs] == [
        ("vehicle", "uav"),
        ("vehicle", "mast"),
        ("uav", "mast"),
    ]
    assert [(r.time_us, r.kind, r.agent_a, r.agent_b, r.track_id_a) for r in result.records] == [
        (0, "timing", "mast", "vehicle", None),
        (0, "timing", "mast", "uav", None),
        (100_000, "presence", "vehicle", "uav", "5"),
        (100_000, "presence", "vehicle", "uav", "99"),
        (100_000, "presence", "uav", "vehicle", "5"),
        (100_000, "presence", "uav", "vehicle", None),
        (200_000, "timing", "vehicle", "uav", None),
        (200_000, "timing", "vehicle", "mast", None),
    ]
    # Id 5 is a car on the vehicle and a truck on the uav, so the scene did not promote it,
    # and the two boxes are sqrt(650) m apart, (10, 0, 0) to (10, 5, 25): outside the gate
    # of max(2 m, 0.5 x 6 m). They are two objects, each missing from the other list.
    assert [(r.row_a, r.adjacent_time_us) for r in result.records[2:6]] == [
        (5, (None, None)),
        (3, (None, None)),
        (6, (None, 200_000)),
        (4, (None, 200_000)),
    ]
    assert [r.listed_adjacent for r in result.records[2:6]] == ["unknown"] * 4
    # A timing record scores when the other agent has no pose sample at that time.
    timing = [r for r in result.records if r.kind == "timing"]
    assert [(r.other_time_us, r.gap_ms, r.agent_b_has_pose, r.score) for r in timing] == [
        (100_000, 100.0, True, 0.0),
        (100_000, 100.0, False, 1.0),
        (100_000, 100.0, True, 0.0),
        (0, 200.0, False, 1.0),
    ]
    assert [(sample.time_us, sample.score) for sample in result.samples] == [
        (0, 1.0),
        (100_000, 0.0),
        (200_000, 1.0),
    ]
    assert result.score == 2.0
    assert result.counts == _counts(presence_unknown=4, timing=2, timing_with_pose=2)
    offsets = [(pair.samples_offset, pair.samples_offset_with_pose) for pair in result.pairs]
    assert offsets == [(1, 1), (3, 1), (2, 0)]
    # Shared-track pairs are the ones `associate` makes, with the same distance.
    shared = [
        pair.center_distance_m
        for pair in associate(
            scene,
            "vehicle",
            "uav",
            time_us=100_000,
            max_gap_us=0,
            max_center_m=PAIR_MIN_GATE_M,
            size_fraction=PAIR_SIZE_FRACTION,
        )
        if pair.kind is AssociationKind.SHARED_TRACK
    ]
    assert result.shared_center_m == pytest.approx(tuple(shared), abs=1e-12)
    assert result.pairs[0].matched == {"shared_track": 1, "same_id": 0, "computed": 0}


def test_records_do_not_depend_on_the_row_order_of_the_annotations() -> None:
    def without_rows(result: SceneDisagreement) -> list[object]:
        return [replace(record, row_a=None, row_b=None) for record in result.records]

    cases: list[tuple[Scene, str | None]] = [
        (_presence_scene(), "opv2v"),
        (cooperative_scene(), None),
    ]
    for scene, adapter in cases:
        first = scene_disagreement(scene, adapter=adapter)
        turned = replace(scene, annotations=tuple(reversed(scene.annotations)))
        second = scene_disagreement(turned, adapter=adapter)
        assert [record.row_a for record in second.records] != [r.row_a for r in first.records]
        assert without_rows(second) == without_rows(first)  # the same records in the same order
        assert (second.samples, second.pairs) == (first.samples, first.pairs)


def _schema_accepts(document: object) -> bool:
    validator = cast(Any, importlib.import_module("jsonschema")).Draft202012Validator(SCHEMA)
    return bool(validator.is_valid(document))


def _class_pair_scene() -> Scene:
    """One id under two classes, 2.5 m apart: a geometry and a class record."""
    theirs = _box("b", 0, "5", (11.5, 2.0, 0.0), size=(6.0, 2.5, 2.0), category="truck")
    return _two(_box("a", 0, "5", (10.0, 0.0, 0.0)), theirs)


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    write_scene(cooperative_scene(), root / "coop")
    write_scene(_presence_scene(), root / "lists")
    (root / "lists" / "COMPLETE.json").write_text('{"adapter": "opv2v"}\n', encoding="utf-8")
    write_scene(_class_pair_scene(), root / "pairs")
    (root / "broken").mkdir()
    (root / "broken" / "manifest.json").write_text("{", encoding="utf-8")
    return root


def _listing(root: Path) -> list[tuple[str, int, str]]:
    """Name, size and sha256 of every file under ``root``."""
    return sorted(
        (
            path.relative_to(root).as_posix(),
            path.stat().st_size,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in root.rglob("*")
        if path.is_file()
    )


def test_the_report_checks_out_and_holds_no_path_of_this_machine(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "coop" / "points.bin").unlink()  # point data is not read
    report = disagreement_report(root)
    assert check_report(report) == []
    assert _schema_accepts(report)
    text = json.dumps(report)
    assert str(tmp_path) not in text
    assert report == json.loads(json.dumps(disagreement_report(root)))  # stable, and plain JSON
    scenes = cast(list[dict[str, object]], report["scenes"])
    assert [(scene["directory"], scene["score"]) for scene in scenes] == [
        ("coop", 2.0),
        ("lists", 1.0),
        ("pairs", 2.0),
    ]
    assert cast(dict[str, object], scenes[1]["seen_by"])["dataset"] == "opv2v"
    summary = cast(dict[str, object], report["summary"])
    assert (summary["scenes"], summary["unreadable"], summary["score"]) == (3, 1, 5.0)
    assert summary["counts"] == _counts(
        presence_both=1,
        presence_neither=6,
        presence_unknown=5,
        geometry=1,
        timing=2,
        timing_with_pose=2,
        **{"class": 1},
    )
    unreadable = cast(list[dict[str, str]], report["unreadable"])
    assert unreadable[0]["directory"] == "broken"
    assert unreadable[0]["error"].startswith("JSONDecodeError")
    assert report["thresholds"] == DisagreementThresholds().to_json()
    shared = cast(dict[str, dict[str, object]], scenes[0]["shared_track"])
    assert shared["center_m"]["count"] == 1 and shared["yaw_deg"]["max"] == 0.0
    summary_text = render_summary(report)
    header = (
        "scene\tscore\tgeometry\tclass\ttiming\ttiming with pose\t"
        "presence both/before/after/neither/unknown\tpairs\tsamples\tobserver\n"
    )
    assert header in summary_text
    assert "coop\t2\t0\t0\t2\t2\t0/0/0/0/4\t3\t3\tnot recorded\n" in summary_text
    assert "lists\t1\t0\t0\t0\t0\t1/0/0/6/1\t1\t3\trecorded\n" in summary_text
    assert "pairs\t2\t1\t1\t0\t0\t0/0/0/0/0\t1\t1\tnot recorded\n" in summary_text
    assert "broken\tnot read: JSONDecodeError" in summary_text
    ranked = "pairs\t0\t2\ncoop\t0\t1\ncoop\t200000\t1\nlists\t100000\t1\n"
    assert summary_text.endswith(f"(scene, time_us, score), at most 5:\n{ranked}")


def test_an_unreadable_scene_keeps_its_error_text_and_loses_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The folder is named "a": a relative root must not be cut out of words that hold an "a".
    root = tmp_path / "a"
    write_scene(cooperative_scene(), root / "nopose")
    (root / "nopose" / "poses.parquet").unlink()
    (root / "broken").mkdir()
    (root / "broken" / "manifest.json").write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError) as raised:
        json.loads("{")
    assert "a" in str(raised.value)
    monkeypatch.chdir(tmp_path)
    reports = [disagreement_report(spelling) for spelling in (root, Path("a"))]
    assert reports[0] == reports[1]
    assert check_report(reports[0]) == [] and _schema_accepts(reports[0])
    rows = cast(list[dict[str, str]], reports[0]["unreadable"])
    assert [row["directory"] for row in rows] == ["broken", "nopose"]
    assert rows[0]["error"] == f"JSONDecodeError: {raised.value}"
    # The reader names the missing file by its full path: the folder goes, the name stays.
    assert "poses.parquet" in rows[1]["error"]
    for text in (rows[1]["error"], json.dumps(reports[0]), render_summary(reports[0])):
        assert str(tmp_path) not in text and str(tmp_path.resolve()) not in text


def test_a_manifest_without_a_schema_version_is_an_unreadable_scene(tmp_path: Path) -> None:
    root = tmp_path / "scenes"
    write_scene(cooperative_scene(), root / "coop")
    (root / "empty").mkdir()
    (root / "empty" / "manifest.json").write_text("{}", encoding="utf-8")
    report = disagreement_report(root)  # the reader's KeyError does not stop the run
    assert check_report(report) == [] and _schema_accepts(report)
    row = {"directory": "empty", "error": "KeyError: 'schema_version'"}
    assert report["unreadable"] == [row]
    assert cast(dict[str, object], report["summary"])["scenes"] == 1


def _records(document: dict[str, Any], kind: str) -> dict[str, Any]:
    rows = (row for scene in document["scenes"] for row in scene["records"])
    return next(row for row in rows if row["kind"] == kind)


def _first(document: dict[str, Any], name: str) -> dict[str, Any]:
    return document["scenes"][0][name][0]


def _drop(document: dict[str, Any], key: str) -> None:
    del document[key]


MUTATIONS: list[tuple[str, Callable[[dict[str, Any]], None]]] = [
    ("$: missing thresholds", lambda d: _drop(d, "thresholds")),
    ("$: unexpected note", lambda d: d.update(note="x")),
    ("$.format", lambda d: d.update(format="coperceive-failures")),
    ("$.max_records", lambda d: d.update(max_records=-1)),
    ("$.max_records", lambda d: d.update(max_records=1.5)),
    ("$.format_version", lambda d: d.update(format_version=True)),
    ("$.score.unit", lambda d: d["score"].update(unit="metres")),
    ("$.thresholds.center_m", lambda d: d["thresholds"].update(center_m="1")),
    ("$.summary.counts: missing timing", lambda d: _drop(d["summary"]["counts"], "timing")),
    ("$.scenes[0].seen_by.available", lambda d: d["scenes"][0]["seen_by"].update(available="no")),
    ("$.scenes[0].samples[0].time_us", lambda d: _first(d, "samples").update(time_us="0")),
    ("$.scenes[0].pairs[0].matched", lambda d: _drop(_first(d, "pairs")["matched"], "same_id")),
    (
        "$.scenes[0].pairs[0]: missing samples_offset_with_pose",
        lambda d: _drop(_first(d, "pairs"), "samples_offset_with_pose"),
    ),
    ("kind: expected one of", lambda d: _first(d, "records").update(kind="other")),
    (": missing exceeded", lambda d: _drop(_records(d, "geometry"), "exceeded")),
    (".exceeded", lambda d: _records(d, "geometry").update(exceeded=[])),
    (".yaw_deg", lambda d: _records(d, "geometry").update(yaw_deg=181.0)),
    (".center_a", lambda d: _records(d, "geometry").update(center_a=[1.0, 2.0])),
    (".listed_adjacent", lambda d: _records(d, "presence").update(listed_adjacent="yes")),
    (".adjacent_time_us", lambda d: _records(d, "presence").update(adjacent_time_us=[0])),
    (".adjacent_time_us[1]", lambda d: _records(d, "presence").update(adjacent_time_us=[0, 0.5])),
    (": unexpected gap_ms", lambda d: _records(d, "class").update(gap_ms=1.0)),
    (".gap_ms", lambda d: _records(d, "timing").update(gap_ms=-1.0)),
    (".agent_b_has_pose", lambda d: _records(d, "timing").update(agent_b_has_pose=None)),
    ("$.unreadable[0].error", lambda d: d["unreadable"][0].update(error="")),
]


@pytest.mark.parametrize(("expected", "mutate"), MUTATIONS, ids=[name for name, _ in MUTATIONS])
def test_the_checker_and_the_schema_refuse_the_same_documents(
    tmp_path: Path, expected: str, mutate: Callable[[dict[str, Any]], None]
) -> None:
    document = cast(dict[str, Any], disagreement_report(_root(tmp_path)))
    mutate(document)
    problems = check_report(document)
    assert problems and any(expected in problem for problem in problems), problems
    assert not _schema_accepts(document)
    target = tmp_path / "out" / "report.json"
    with pytest.raises(DisagreementError, match="Nothing was written"):
        write_report(target, document)
    assert not target.exists()


def test_the_checker_reads_whole_numbers_as_the_schema_does(tmp_path: Path) -> None:
    # JSON has one number type: 5.0 is an integer to a JSON Schema validator, true is not.
    document = cast(dict[str, Any], disagreement_report(_root(tmp_path)))
    document["format_version"] = 1.0
    document["max_records"] = 1000.0
    document["summary"]["scenes"] = 3.0
    document["scenes"][0]["samples"][0]["time_us"] = 0.0
    document["scenes"][0]["boxes_unplaced"] = 0.0
    _records(document, "presence")["adjacent_time_us"] = [None, 200000.0]
    _records(document, "geometry")["row_b"] = 1.0
    assert check_report(document) == []
    assert _schema_accepts(document)
    document["summary"]["scenes"] = True
    assert check_report(document) == ["$.summary.scenes: expected an integer of at least 0"]
    assert not _schema_accepts(document)


def test_a_newer_report_says_so() -> None:
    message = (
        "$.format_version: this report is version 2 and this build reads version 1. "
        "Update Coperceive to read it."
    )
    for version in (2, 2.0):
        newer: dict[str, object] = {"format": "coperceive-disagreement", "format_version": version}
        assert check_report(newer) == [message]
        assert not _schema_accepts(newer)
    assert check_report([]) == ["$: expected an object"]


def test_max_records_lists_scored_records_first_and_keeps_the_counts() -> None:
    result = scene_disagreement(cooperative_scene())
    full = scene_json(result, directory="coop", max_records=0)
    assert (full["records_total"], full["records_omitted"]) == (8, 0)
    capped = scene_json(result, directory="coop", max_records=3)
    rows = cast(list[dict[str, object]], capped["records"])
    # The two scored records and the first unscored one, still in time order.
    assert [(row["time_us"], row["kind"], row["agent_b"], row["score"]) for row in rows] == [
        (0, "timing", "vehicle", 0.0),
        (0, "timing", "uav", 1.0),
        (200_000, "timing", "mast", 1.0),
    ]
    assert (capped["records_total"], capped["records_omitted"]) == (8, 5)
    assert capped["counts"] == full["counts"] and capped["samples"] == full["samples"]
    assert capped["score"] == 2.0


def test_cli_prints_a_summary_and_writes_the_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root(tmp_path)
    cli.main(["disagreement", str(root)])
    out = capsys.readouterr().out
    assert out.startswith("Agent disagreement. Scenes read: 3, not read: 1.\n")
    assert "Thresholds: centre 1 m, yaw 15 deg, size 0.5 m per axis, timing 0 ms." in out
    assert "\ncoop\t2\t" in out

    target = tmp_path / "reports" / "disagreement.json"
    cli.main(["disagreement", str(root), "--json", str(target), "--max-records", "2"])
    captured = capsys.readouterr()
    assert captured.err == f"wrote {target}\n"
    assert captured.out == out
    written = json.loads(target.read_text(encoding="utf-8"))
    assert check_report(written) == [] and _schema_accepts(written)
    assert written["max_records"] == 2
    assert [len(scene["records"]) for scene in written["scenes"]] == [2, 2, 2]
    assert [scene["records_omitted"] for scene in written["scenes"]] == [6, 6, 0]

    cli.main(["disagreement", str(root / "pairs"), "--json", "--center-m", "100", "--size-m", "3"])
    printed = json.loads(capsys.readouterr().out)
    assert check_report(printed) == [] and _schema_accepts(printed)
    assert printed["thresholds"]["center_m"] == 100.0
    assert printed["scenes"][0]["counts"] == _counts(**{"class": 1})
    assert printed["scenes"][0]["score"] == 1.0

    cli.main(["disagreement", str(root / "coop"), "--json", "--timing-ms", "150"])
    counts = json.loads(capsys.readouterr().out)["scenes"][0]["counts"]
    assert (counts["timing"], counts["timing_with_pose"]) == (1, 0)


def test_cli_names_the_scene_when_the_root_is_the_current_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    scene_dir = _root(tmp_path) / "coop"
    monkeypatch.chdir(scene_dir)
    cli.main(["disagreement", ".", "--json"])
    printed = json.loads(capsys.readouterr().out)
    assert check_report(printed) == [] and _schema_accepts(printed)
    assert [scene["directory"] for scene in printed["scenes"]] == ["coop"]

    target = tmp_path / "report.json"
    cli.main(["disagreement", ".", "--json", str(target)])
    captured = capsys.readouterr()
    assert "\ncoop\t2\t0\t0\t2\t2\t" in captured.out
    written = json.loads(target.read_text(encoding="utf-8"))
    assert check_report(written) == [] and _schema_accepts(written)
    assert written == printed


def test_cli_leaves_the_scene_folders_as_they_are(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root(tmp_path)
    before = _listing(root)
    assert len(before) > 10
    cli.main(["disagreement", str(root)])
    cli.main(["disagreement", str(root), "--json"])
    cli.main(["disagreement", str(root), "--json", str(tmp_path / "out" / "report.json")])
    capsys.readouterr()
    assert _listing(root) == before


def test_cli_tells_a_report_that_does_not_check_from_a_folder_it_cannot_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root(tmp_path)
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    target = blocker / "report.json"
    with pytest.raises(SystemExit) as stopped:
        cli.main(["disagreement", str(root), "--json", str(target)])
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert error.startswith(f"cannot write {target}: ")
    assert error.endswith(". Give a path in a folder you can write to.\n")
    assert "bug" not in error

    def broken(
        folder: Path, thresholds: DisagreementThresholds | None = None, *, max_records: int = 1000
    ) -> dict[str, object]:
        report = disagreement_report(folder, thresholds, max_records=max_records)
        cast(list[dict[str, object]], report["scenes"])[0]["directory"] = ""
        return report

    monkeypatch.setattr("coperceive.disagreement.disagreement_report", broken)
    never = tmp_path / "never.json"
    for form in (["--json"], ["--json", str(never)]):
        with pytest.raises(SystemExit) as stopped:
            cli.main(["disagreement", str(root), *form])
        assert stopped.value.code == 1
        captured = capsys.readouterr()
        assert captured.out == ""  # an invalid document is never printed
        assert "$.scenes[0].directory: expected a non-empty string" in captured.err
        assert captured.err.endswith("please report this as a bug.\n")
        assert "Give a path" not in captured.err
    assert not never.exists()


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--center-m", "-1"], "center_m is -1.0, which is not a finite number of at least 0"),
        (["--yaw-deg", "200"], "Give a value from 0 to 180"),
        (["--max-records", "-1"], "Give 0 to list every record"),
    ],
)
def test_cli_refuses_a_bad_option_and_says_what_to_give(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], message: str
) -> None:
    root = _root(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["disagreement", str(root), *arguments])
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err


def test_cli_refuses_a_root_without_scenes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for root, message in (
        (tmp_path / "missing", "not a directory"),
        (tmp_path, "no scene directory under"),
    ):
        with pytest.raises(SystemExit) as stopped:
            cli.main(["disagreement", str(root)])
        assert stopped.value.code == 2
        assert message in capsys.readouterr().err


def test_cli_says_what_to_check_when_the_root_cannot_be_listed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(root: Path) -> list[Path]:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("coperceive.disagreement.scene_directories", refuse)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["disagreement", str(tmp_path)])
    assert stopped.value.code == 2
    assert capsys.readouterr().err == (
        f"cannot list {tmp_path}: [Errno 13] Permission denied. "
        "Check that the folder exists and that you may read it.\n"
    )
