# SPDX-License-Identifier: Apache-2.0
"""Whole-run failure groups, named lists and the two-run delta of ``eval failures``.

Every number is counted by hand on records or scenes built here. No dataset frame is used.
"""

from __future__ import annotations

import importlib
import json
import statistics
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.assoc import AssociationKind, associate
from coperceive.bundle import BundleExportRequest, export_bundle
from coperceive.cli import main
from coperceive.demo import create
from coperceive.diagnostics import shared_objects
from coperceive.evaluation.evaluate import EvaluationError
from coperceive.evaluation.failure_groups import (
    CAUSES,
    GroupEdges,
    bucket_of,
    frame_id,
    mine_failure_groups,
    scene_measures,
)
from coperceive.evaluation.failures import mine_failures
from coperceive.evaluation.outcomes import OutcomeRecord
from coperceive.evaluation.predictions import read_boxes, read_run_meta, write_run
from coperceive.evaluation.schemautil import SchemaError, validate_schema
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
from coperceive.paper_export import PaperExportError, PaperInputs, PaperOptions, export_paper
from coperceive.query import TimeMode, query_agents
from coperceive.se3 import SE3

from tests.test_eval_compare import SCENE, evaluate_run, prepare_breakdown_scene

ROOT = Path(__file__).parents[1]
SCHEMA = json.loads((ROOT / "docs/spec/failures.schema.json").read_text(encoding="utf-8"))
GOLDEN_V1 = json.loads(
    (ROOT / "tests/fixtures/eval/failures_golden.json").read_text(encoding="utf-8")
)
EDGES = GroupEdges()
# A test-only dependency without type stubs: imported untyped, as a module object.
JSONSCHEMA: Any = importlib.import_module("jsonschema")

_BASE = OutcomeRecord(
    kind="gt",
    key="gt:s:vehicle:0:0",
    scene_id="s",
    run_id="run",
    agent_id="vehicle",
    source="fused",
    time_us=0,
    row=0,
    track_id="t",
    category="car",
    score=None,
    distance_m=10.0,
    visibility=1.0,
    agent_count=1,
    agent_bin="1",
    status="miss",
    status_at=(),
    pair_id=None,
    iou_bev=None,
    centre_error_m=None,
    yaw_error_deg=None,
    status_single=None,
    status_fused=None,
    center=(10.0, 0.0, 0.0),
    size_lwh=(4.0, 2.0, 1.5),
    rotation=(1.0, 0.0, 0.0, 0.0),
)


def _gt(row: int, time_us: int = 0, **changes: Any) -> OutcomeRecord:
    values = {"key": f"gt:s:vehicle:{time_us}:{row}", "row": row, "time_us": time_us, **changes}
    return replace(_BASE, **values)


def _fp(row: int, time_us: int = 0, **changes: Any) -> OutcomeRecord:
    """A false positive 80 m to the side, far from every ground-truth centre."""
    run_id = changes.get("run_id", "run")
    source = changes.get("source", "fused")
    values = {
        "kind": "prediction",
        "key": f"fp:{run_id}:s:vehicle:{source}:{time_us}:{row}",
        "row": row,
        "time_us": time_us,
        "status": "fp",
        "score": 0.9,
        "visibility": None,
        "agent_bin": "unknown",
        "center": (0.0, 80.0, 0.0),
        **changes,
    }
    return replace(_BASE, **values)


def _hand_counted_run() -> list[OutcomeRecord]:
    """Three frames. Terms: 2 + 2 + 0.5 at time 0, 0.5 at 100 ms, 1 at 200 ms."""
    return [
        _gt(0, distance_m=10.0, visibility=1.0, agent_bin="2"),  # car, near: 1 * 2
        _gt(1, category="pedestrian", distance_m=30.0, visibility=0.1),  # 2 * 1, on the 30 m edge
        _fp(2, distance_m=80.0),  # 1 * 0.5
        _gt(3, status="tp"),  # not a failure
        _gt(0, 100_000, distance_m=50.0, visibility=None),  # 1 * 0.5, on the 50 m edge
        _gt(0, 200_000, distance_m=None, visibility=0.6, agent_bin="unknown"),  # 1 * 1
        _gt(1, 200_000, status="ignored"),  # not a failure
        _fp(2, 200_000, status="below_threshold"),  # not a failure
    ]


def _doc(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return cast(dict[str, Any], value)


def _buckets(document: dict[str, object], cause: str) -> dict[str, tuple[int, int, float, int]]:
    block = _doc(_doc(_doc(document["groups"])["causes"])[cause])
    return {
        item["bucket"]: (item["misses"], item["false_positives"], item["badness"], item["frames"])
        for item in block["buckets"]
    }


def test_group_counts_equal_the_hand_count_and_add_up_to_the_run_totals() -> None:
    document = mine_failure_groups(
        _hand_counted_run(), run_id="run", group_by=("distance", "occlusion", "agents", "class")
    )
    totals = _doc(document["totals"])
    assert totals == {
        "frames": 3,
        "failing_frames": 3,
        "misses": 4,
        "false_positives": 1,
        "badness": 6.0,
    }
    assert _buckets(document, "distance") == {
        "0-30m": (1, 0, 2.0, 1),
        "30-50m": (1, 0, 2.0, 1),
        "50m+": (1, 1, 1.0, 2),
        "unknown": (1, 0, 1.0, 1),
    }
    assert _buckets(document, "occlusion") == {
        "clear": (2, 0, 3.0, 2),
        "heavy": (1, 0, 2.0, 1),
        "unknown": (1, 0, 0.5, 1),
        "no_object": (0, 1, 0.5, 1),
    }
    assert _buckets(document, "agents") == {
        "1": (2, 0, 2.5, 2),
        "2": (1, 0, 2.0, 1),
        "unknown": (1, 0, 1.0, 1),
        "no_object": (0, 1, 0.5, 1),
    }
    assert _buckets(document, "class") == {"car": (3, 1, 4.0, 3), "pedestrian": (1, 0, 2.0, 1)}
    for cause in ("distance", "occlusion", "agents", "class"):
        found = _buckets(document, cause).values()
        assert sum(item[0] for item in found) == totals["misses"], cause
        assert sum(item[1] for item in found) == totals["false_positives"], cause
        assert sum(item[2] for item in found) == pytest.approx(totals["badness"]), cause
    # Worst bucket first; equal badness in name order.
    distance = _doc(_doc(_doc(document["groups"])["causes"])["distance"])
    assert [item["bucket"] for item in distance["buckets"]] == [
        "0-30m",
        "30-50m",
        "50m+",
        "unknown",
    ]
    assert distance["needs"] == "stored scores" and distance["edges"] == [0.0, 30.0, 50.0]
    # The sum of every ranked frame's badness is the same total.
    whole = mine_failures(_hand_counted_run(), run_id="run")
    assert sum(frame["badness"] for frame in cast(list[Any], whole["frames"])) == 6.0


def test_a_frame_outside_the_top_still_counts_in_its_group() -> None:
    document = mine_failure_groups(_hand_counted_run(), run_id="run", top=1, group_by=("distance",))
    plain = mine_failures(_hand_counted_run(), run_id="run", top=1)
    assert document["frames"] == plain["frames"]  # what top means has not changed
    assert [frame["time_us"] for frame in cast(list[Any], document["frames"])] == [0]
    groups = _doc(document["groups"])
    failing = groups["failing_frames"]
    assert [(item["time_us"], item["rank"], item["badness"]) for item in failing] == [
        (0, 1, 4.5),
        (200_000, 2, 1.0),
        (100_000, 3, 0.5),
    ]
    far = next(item for item in groups["causes"]["distance"]["buckets"] if item["bucket"] == "50m+")
    # The 100 ms frame is rank 3 of 3, outside the top 1, and is counted and reachable by id.
    assert far["frame_ids"] == [
        frame_id("s", "vehicle", "fused", 0),
        frame_id("s", "vehicle", "fused", 100_000),
    ]
    assert far["frame_ids"][1] == "frame:s:vehicle:fused:100000"
    assert {item["frame_id"] for item in failing} >= set(far["frame_ids"])


def test_each_bucket_has_a_member_and_a_non_member_at_its_edges() -> None:
    none = (None, None)

    def at(cause: str, record: OutcomeRecord, measure: tuple[float | None, float | None]) -> str:
        return bucket_of(cause, record, measure, EDGES)

    assert at("distance", _gt(0, distance_m=29.999), none) == "0-30m"
    assert at("distance", _gt(0, distance_m=30.0), none) == "30-50m"
    assert at("distance", _gt(0, distance_m=49.999), none) == "30-50m"
    assert at("distance", _gt(0, distance_m=50.0), none) == "50m+"
    assert at("distance", _gt(0, distance_m=None), none) == "unknown"
    assert at("occlusion", _gt(0, visibility=0.199), none) == "heavy"
    assert at("occlusion", _gt(0, visibility=0.2), none) == "partial"
    assert at("occlusion", _gt(0, visibility=0.6), none) == "clear"
    assert at("occlusion", _gt(0, visibility=1.0), none) == "clear"
    # A dataset that records no visibility is unknown, never a named bucket.
    assert at("occlusion", _gt(0, visibility=None), none) == "unknown"
    assert at("occlusion", _fp(0), none) == "no_object"
    assert at("agents", _gt(0, agent_bin="1"), none) == "1"
    assert at("agents", _gt(0, agent_bin="3"), none) == "3"
    assert at("agents", _gt(0, agent_bin="2+"), none) == "2+"
    assert at("agents", _fp(0), none) == "no_object"
    assert at("class", _gt(0, category="pedestrian"), none) == "pedestrian"
    assert at("class", _fp(0, category="car"), none) == "car"
    assert at("pose_disagreement", _gt(0), (0.0999, None)) == "0-0.1m"
    assert at("pose_disagreement", _gt(0), (0.1, None)) == "0.1-1m"
    assert at("pose_disagreement", _gt(0), (0.999, None)) == "0.1-1m"
    assert at("pose_disagreement", _fp(0), (1.0, None)) == "1m+"
    assert at("pose_disagreement", _gt(0), none) == "unknown"
    assert at("timing_gap", _gt(0), (None, 0.0)) == "0-1ms"
    assert at("timing_gap", _gt(0), (None, 1.0)) == "1-50ms"
    assert at("timing_gap", _fp(0), (None, 49.999)) == "1-50ms"
    assert at("timing_gap", _gt(0), (None, 50.0)) == "50ms+"
    assert at("timing_gap", _gt(0), none) == "unknown"
    wide = GroupEdges(distance_m=(0.0, 100.0))
    assert bucket_of("distance", _gt(0, distance_m=50.0), none, wide) == "0-100m"
    # A measure is binned as the document shows it (six decimals): a median printed as
    # 0.1 m is in the bucket that starts at 0.1 m, not in the one below.
    assert at("pose_disagreement", _gt(0), (0.09999996, None)) == "0.1-1m"
    assert at("timing_gap", _gt(0), (None, 0.9999996)) == "1-50ms"
    with pytest.raises(EvaluationError, match="unknown cause 'weather'; choose from distance"):
        at("weather", _gt(0), none)


def _measure_scene() -> Scene:
    """Two agents. At time 0 they share three objects whose centres differ by 0.5, 0.5 and 5 m.

    ``b`` stands 0.3 m and 0.4 m off ``a`` (a 0.5 m pose offset) and labels in its body frame.
    ``b`` has no box at 100 ms and its second pose is 30 ms after ``a``'s.
    """
    identity = SE3.identity()
    car = (4.0, 2.0, 1.5)
    agents = (
        Agent("a", AgentType.VEHICLE, (StampedPose(0, identity), StampedPose(100_000, identity))),
        Agent(
            "b",
            AgentType.UAV,
            (StampedPose(0, identity.translation(0.0, 0.3, 0.4)), StampedPose(130_000, identity)),
        ),
    )

    def box(agent: str, time_us: int, track: str, center: tuple[float, float, float]) -> Annotation:
        return Annotation(agent, time_us, track, "car", center, car, identity, None, BoxFrame.BODY)

    annotations = (
        box("a", 0, "t1", (10.0, 0.0, 0.0)),
        box("b", 0, "t1", (10.0, 0.0, 0.0)),  # world (10, 0.3, 0.4): 0.5 m from a's
        box("a", 0, "t2", (20.0, 0.0, 0.0)),
        box("b", 0, "t2", (20.0, 0.0, 0.0)),  # 0.5 m
        box("a", 0, "t3", (30.0, 0.0, 0.0)),
        box("b", 0, "t3", (30.0, 2.7, 3.6)),  # world (30, 3, 4): 5 m
        box("a", 0, "solo", (40.0, 0.0, 0.0)),  # only a: no pair
        box("a", 100_000, "t1", (10.0, 0.0, 0.0)),  # b has no box at this time: no pair
    )
    clock = Clock("us", "synthetic pose and timing scene")
    return Scene(
        SCHEMA_VERSION, "m", "world", clock, agents, (), annotations, shared_objects(annotations)
    )


def test_pose_disagreement_and_timing_gap_on_a_scene_built_for_them() -> None:
    scene = _measure_scene()
    measures = scene_measures(scene)
    assert set(measures) == {("m", "a", 0), ("m", "a", 100_000), ("m", "b", 0), ("m", "b", 130_000)}
    # The median of 0.5, 0.5 and 5 m, not the mean (2 m) or the largest (5 m).
    assert measures[("m", "a", 0)] == (pytest.approx(0.5), 0.0)
    assert measures[("m", "b", 0)] == (pytest.approx(0.5), 0.0)
    # No shared pair at 100 ms; b's nearest pose is 30 ms away.
    assert measures[("m", "a", 100_000)] == (None, 30.0)
    assert measures[("m", "b", 130_000)] == (None, 30.0)
    # The same numbers from the public helpers the definitions are written with.
    pairs = associate(scene, "a", "b", time_us=0, max_gap_us=0, max_center_m=2.0)
    shared = [p.center_distance_m for p in pairs if p.kind is AssociationKind.SHARED_TRACK]
    assert measures[("m", "a", 0)][0] == pytest.approx(statistics.median(shared))
    for (_scene_id, agent_id, time_us), (_pose, gap_ms) in measures.items():
        hits = query_agents(scene, time_us, TimeMode.NEAREST, tolerance_us=10**9)
        others = [abs(hit.dt_us or 0) for hit in hits if hit.agent_id != agent_id]
        assert gap_ms == max(others) / 1000.0
    # One agent alone has no timing gap and no pose disagreement.
    alone = replace(scene, agents=scene.agents[:1], annotations=scene.annotations[::2], objects=())
    assert set(scene_measures(alone).values()) == {(None, None)}

    records = [
        replace(_BASE, scene_id="m", agent_id="a", key="gt:m:a:0:0"),
        replace(_BASE, scene_id="m", agent_id="a", key="gt:m:a:100000:7", time_us=100_000, row=7),
    ]
    document = mine_failure_groups(
        records, run_id="run", group_by=("pose_disagreement", "timing_gap"), measures=measures
    )
    assert _buckets(document, "pose_disagreement") == {
        "0.1-1m": (1, 0, 2.0, 1),
        "unknown": (1, 0, 2.0, 1),
    }
    assert _buckets(document, "timing_gap") == {"0-1ms": (1, 0, 2.0, 1), "1-50ms": (1, 0, 2.0, 1)}
    groups = _doc(document["groups"])
    assert groups["causes"]["timing_gap"]["needs"] == "scene tables"
    assert groups["causes"]["timing_gap"]["edges"] == [0.0, 1.0, 50.0]
    values = [(f["pose_disagreement_m"], f["timing_gap_ms"]) for f in groups["failing_frames"]]
    assert values == [(0.5, 0.0), (None, 30.0)]
    with pytest.raises(EvaluationError, match="scene tables"):
        mine_failure_groups(records, run_id="run", group_by=("timing_gap",))
    with pytest.raises(EvaluationError, match="unknown cause 'weather'; choose from distance"):
        mine_failure_groups(records, run_id="run", group_by=("weather",))


def test_two_run_delta_is_exactly_the_frame_where_run_b_adds_a_miss() -> None:
    run_a = [
        _gt(0, run_id="a", status="tp"),
        _gt(0, 100_000, run_id="a", status="tp"),
        _gt(1, 100_000, run_id="a"),  # both runs miss this one
        _fp(5, 200_000, run_id="a", distance_m=80.0),  # only run a: run b is better here
    ]
    run_b = [
        _gt(0, run_id="b", status="tp"),
        _gt(0, 100_000, run_id="b"),  # the one added miss: car at 10 m, term 2
        _gt(1, 100_000, run_id="b"),
        _gt(0, 200_000, run_id="b", status="tp"),
        _gt(0, 0, run_id="b", agent_id="uav", key="gt:s:uav:0:0"),  # an output run a lacks
    ]
    document = mine_failure_groups(run_b, run_id="b", against=("a", run_a))
    chosen = _doc(document["list"])
    assert chosen["name"] == "run-delta" and chosen["against"] == "a" and chosen["total"] == 1
    assert chosen["rows"] == [
        {
            "rank": 1,
            "frame_id": "frame:s:vehicle:fused:100000",
            "scene_id": "s",
            "time_us": 100_000,
            "agent_id": "vehicle",
            "source": "fused",
            "value": 2.0,
            "badness": 4.0,
            "reference": 2.0,
            "tags": [],
            "object_ids": ["gt:s:vehicle:100000:0"],
        }
    ]
    assert chosen["summary"] == {
        "compared_frames": 3,
        "worse": 1,
        "better": 1,
        "unchanged": 1,
        "outputs_only_here": 1,
        "outputs_only_in_reference": 0,
    }
    # The other way round lists the frame where run a is worse, and only that one.
    back = _doc(mine_failure_groups(run_a, run_id="a", against=("b", run_b))["list"])
    assert [(row["time_us"], row["value"], row["object_ids"]) for row in back["rows"]] == [
        (200_000, 0.5, [])
    ]
    assert back["summary"] == {
        "compared_frames": 3,
        "worse": 1,
        "better": 1,
        "unchanged": 1,
        "outputs_only_here": 0,
        "outputs_only_in_reference": 1,
    }
    # Records read without their stored distances weigh one box differently in the two runs.
    with pytest.raises(EvaluationError, match="without its stored distances"):
        mine_failure_groups(run_b, run_id="b", against=("a", run_a), distance_source="unavailable")
    with pytest.raises(EvaluationError, match="distance_source must be one of scene, outcomes"):
        mine_failure_groups(run_b, run_id="b", distance_source="guessed")
    with pytest.raises(EvaluationError, match="no output in common"):
        mine_failure_groups(run_b[-1:], run_id="b", against=("a", run_a))
    with pytest.raises(EvaluationError, match="not both"):
        mine_failure_groups(run_b, run_id="b", against=("a", run_a), named_list="fusion-worse")


def test_fusion_worse_compares_only_the_boxes_both_outputs_scored() -> None:
    def fused(row: int, single: str | None, status: str, **changes: Any) -> OutcomeRecord:
        return _gt(row, status=status, status_single=single, status_fused=status, **changes)

    records = [
        fused(0, "tp", "miss"),  # lost by fusion: car at 10 m, term 2
        fused(1, "miss", "tp", distance_m=40.0),  # found by fusion: the single side gets 1
        # Only another agent annotates this one: the fused output alone is scored on it.
        fused(2, None, "miss", category="pedestrian"),
        fused(3, "ignored", "miss"),  # not scored under the single output
        _fp(8, distance_m=60.0),  # fused false positive: 0.5
        _fp(9, distance_m=60.0, source="single"),  # single false positive: 0.5
        _gt(0, source="single", status="tp"),
        fused(0, "miss", "tp", time_us=100_000),  # fusion is better at 100 ms
        _gt(0, 100_000, source="single"),
        # At 200 ms fusion loses one of the agent's own boxes (2). Both outputs detect an
        # object only another agent annotates: a true positive for the fused output, which
        # is scored against that box, and a false positive (0.5) for the single output.
        fused(0, "tp", "miss", time_us=200_000),
        fused(1, None, "tp", time_us=200_000, distance_m=60.0),
        _fp(9, 200_000, distance_m=60.0, source="single"),
        _gt(0, 200_000, source="single", status="tp"),
    ]
    document = mine_failure_groups(records, run_id="run", named_list="fusion-worse")
    chosen = _doc(document["list"])
    assert "own ground-truth boxes" in chosen["description"]
    assert "connected_union" in chosen["description"]
    assert "False positives are counted as each output was scored" in chosen["description"]
    assert chosen["total"] == 2
    scoped, row = chosen["rows"]
    # False positives count as each output was scored: 2 against 0.5, not 2 against 0.
    values = (scoped["time_us"], scoped["value"], scoped["badness"], scoped["reference"])
    assert values == (200_000, 1.5, 2.0, 0.5)
    assert scoped["object_ids"] == ["gt:s:vehicle:200000:0"]
    validate_schema(document, SCHEMA)
    assert _problems(document) == []
    # fused 2 + 0.5 against single 1 + 0.5. A plain difference of frame badness would say
    # 8.5 - 0.5: the 4 of the pedestrian and the 2 of the ignored box are not compared.
    assert (row["value"], row["badness"], row["reference"]) == (1.0, 2.5, 1.5)
    assert (row["time_us"], row["source"]) == (0, "fused")
    assert row["object_ids"] == ["gt:s:vehicle:0:0"]
    assert "fusion_disagreement" in row["tags"]
    with pytest.raises(EvaluationError, match="both a single and a fused output"):
        mine_failure_groups(records[:5], run_id="run", named_list="fusion-worse")


def test_tag_and_bucket_lists_and_their_errors() -> None:
    records = _hand_counted_run()
    tagged = _doc(mine_failure_groups(records, run_id="run", named_list="tag:ghost_box")["list"])
    assert (tagged["name"], tagged["selector"], tagged["total"]) == ("tag", "ghost_box", 1)
    assert tagged["rows"][0]["object_ids"] == ["fp:run:s:vehicle:fused:0:2"]
    assert tagged["rows"][0]["value"] == 4.5
    listed = mine_failure_groups(
        records, run_id="run", top=1, group_by=("distance",), named_list="bucket:distance=50m+"
    )
    chosen = _doc(listed["list"])
    # Ranked by the badness inside the bucket (0.5 each), then by time; cut to top 1 of 2.
    assert (chosen["total"], len(chosen["rows"])) == (2, 1)
    assert (chosen["rows"][0]["value"], chosen["rows"][0]["badness"]) == (0.5, 4.5)
    for spec, message in (
        ("bucket:distance=50m+", "needs --group-by distance"),
        ("tag:nope", "unknown list 'tag:nope'; use tag:<tag>"),
        ("fusion-better", "unknown list"),
    ):
        with pytest.raises(EvaluationError, match=message):
            mine_failure_groups(records, run_id="run", named_list=spec)
    with pytest.raises(EvaluationError, match="buckets with failures: 0-30m, 30-50m, 50m\\+"):
        mine_failure_groups(
            records, run_id="run", group_by=("distance",), named_list="bucket:distance=90m+"
        )


def _problems(document: object) -> list[str]:
    validator = JSONSCHEMA.Draft202012Validator
    validator.check_schema(SCHEMA)
    return [str(error.message) for error in validator(SCHEMA).iter_errors(document)]


def test_old_and_new_documents_validate() -> None:
    validate_schema(GOLDEN_V1, SCHEMA)
    assert _problems(GOLDEN_V1) == []
    new = mine_failure_groups(
        _hand_counted_run(),
        run_id="run",
        group_by=CAUSES,
        measures={("s", "vehicle", 0): (0.25, 0.0)},
        named_list="bucket:class=car",
        run_perturbation={"pose_noise_xy": 0.2, "seed": 7},
        distance_source="outcomes",
    )
    assert (new["format_version"], new["distance_source"]) == (2, "outcomes")
    validate_schema(new, SCHEMA)
    assert _problems(new) == []
    reference = [replace(record, run_id="other") for record in _hand_counted_run()]
    delta = mine_failure_groups(_hand_counted_run(), run_id="run", against=("other", reference))
    assert _doc(delta["list"])["rows"] == [] and delta["distance_source"] is None
    validate_schema(delta, SCHEMA)
    assert _problems(delta) == []
    # A delta with a row: the reference run lacks the near car miss (2 of the frame's 4.5).
    worse = mine_failure_groups(_hand_counted_run(), run_id="run", against=("other", reference[1:]))
    rows = _doc(worse["list"])["rows"]
    assert [(row["value"], row["badness"], row["reference"]) for row in rows] == [(2.0, 4.5, 2.5)]
    validate_schema(worse, SCHEMA)
    assert _problems(worse) == []
    # A version 1 document stays closed, and a version 2 document must carry its totals:
    # the repository's checker and the full validator agree on both.
    for broken in (
        {**GOLDEN_V1, "groups": new["groups"]},
        {**GOLDEN_V1, "distance_source": "scene"},
        {key: value for key, value in new.items() if key != "totals"},
        {**new, "distance_source": "guessed"},
        {**new, "surprise": 1},
    ):
        assert _problems(broken) != []
        with pytest.raises(SchemaError):
            validate_schema(broken, SCHEMA)


def _metrics_totals(root: Path, run_id: str) -> tuple[int, int]:
    metrics = json.loads(
        (root / "predictions" / run_id / SCENE / "metrics.json").read_text(encoding="utf-8")
    )
    outputs = metrics["outputs"]
    return (
        sum(output["totals"]["miss"] for output in outputs),
        sum(output["totals"]["fp"] for output in outputs),
    )


def test_cli_groups_the_breakdown_scene(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = prepare_breakdown_scene(tmp_path)
    evaluate_run(root, "det-a")
    capsys.readouterr()

    def no_points(path: Path) -> object:
        raise AssertionError(f"point data was read: {path}")

    # From here on no command may open a point sweep, with or without --from-scores.
    monkeypatch.setattr("coperceive.store._read_points", no_points)
    destination = tmp_path / "groups.json"
    command = ["eval", "failures", "det-a", "--root", str(root), "--group-by", ",".join(CAUSES)]
    main([*command, "--json", str(destination)])
    captured = capsys.readouterr()
    out = captured.out
    # Counts that agree with metrics.json and distances read from the scene: nothing to report.
    assert "warning:" not in captured.err and "note:" not in captured.err
    assert "1\tbins\t0\tvehicle/fused\tbadness 3.000\t" in out  # the ranking is still printed
    assert "totals\tframes 1\tmisses 2\tfalse positives 1\tbadness 3.000\n" in out
    assert "group\tdistance\t30-50m\tmisses 1\tfalse positives 0\tbadness 2.000\tframes 1" in out
    assert "group\tocclusion\tno_object\tmisses 0\tfalse positives 1\tbadness 0.500" in out
    document = json.loads(destination.read_text(encoding="utf-8"))
    validate_schema(document, SCHEMA)
    assert (document["format_version"], document["distance_source"]) == (2, "scene")
    assert document["frames"] == GOLDEN_V1["frames"]
    # The pedestrian miss at 40 m (2), the car miss at 60 m (0.5), the false positive (0.5).
    totals = document["totals"]
    assert (totals["misses"], totals["false_positives"]) == _metrics_totals(root, "det-a") == (2, 1)
    assert _buckets(document, "distance") == {"30-50m": (1, 0, 2.0, 1), "50m+": (1, 1, 1.0, 1)}
    assert _buckets(document, "occlusion") == {
        "heavy": (1, 0, 2.0, 1),
        "unknown": (1, 0, 0.5, 1),
        "no_object": (0, 1, 0.5, 1),
    }
    assert _buckets(document, "agents") == {"1": (2, 0, 2.5, 1), "no_object": (0, 1, 0.5, 1)}
    assert _buckets(document, "class") == {"pedestrian": (1, 0, 2.0, 1), "car": (1, 1, 1.0, 1)}
    # Both agents label the near car at one world position and share the one timestamp.
    assert _buckets(document, "pose_disagreement") == {"0-0.1m": (2, 1, 3.0, 1)}
    assert _buckets(document, "timing_gap") == {"0-1ms": (2, 1, 3.0, 1)}
    assert document["groups"]["run_perturbation"] is None

    # The stored scores give the same groups without reopening the scene for the records.
    main([*command, "--from-scores", "--json", "-"])
    stored = json.loads(capsys.readouterr().out)
    assert stored["groups"] == document["groups"] and stored["distance_source"] == "outcomes"
    # A perturbation recorded only in the run's perturbation.json is echoed too.
    recorded = {"pose_noise_xy": 0.2, "seed": 7}
    perturbation = root / "predictions" / "det-a" / "perturbation.json"
    perturbation.write_text(json.dumps(recorded), encoding="utf-8")
    main([*command, "--from-scores", "--json", "-"])
    assert json.loads(capsys.readouterr().out)["groups"]["run_perturbation"] == recorded
    perturbation.unlink()

    main([*command[:5], "--list", "tag:occluded_miss"])
    out = capsys.readouterr().out
    assert "list\ttag\tWorst frames of run det-a that carry the tag occluded_miss" in out
    assert "rows\t1 of 1\n1\tbins\t0\tvehicle/fused\tvalue 3.000\tbadness 3.000\n" in out
    assert "summary\t" not in out
    with pytest.raises(SystemExit) as caught:
        main([*command[:5], "--list", "fusion-worse"])
    assert caught.value.code == 1
    assert "both a single and a fused output" in capsys.readouterr().err

    # Stored scores that no longer match metrics.json are named, not silently grouped.
    stored_path = root / "predictions" / "det-a" / SCENE / "outcomes.json"
    outcomes = json.loads(stored_path.read_text(encoding="utf-8"))
    outcomes["records"] = [item for item in outcomes["records"] if item["status"] != "fp"]
    stored_path.write_text(json.dumps(outcomes), encoding="utf-8")
    main([*command, "--from-scores", "--json", "-"])
    captured = capsys.readouterr()
    assert json.loads(captured.out)["totals"]["false_positives"] == 0
    assert (
        "warning: run 'det-a' counts 2 misses and 0 false positives here but 2 and 1 in "
        "metrics.json; run `coperceive eval run det-a` again"
    ) in captured.err

    # Without outcomes.json the match table has no distances: named, and in the document.
    stored_path.unlink()
    main([*command, "--from-scores", "--json", "-"])
    captured = capsys.readouterr()
    bare = json.loads(captured.out)
    assert bare["distance_source"] == "unavailable"
    assert _buckets(bare, "distance") == {"unknown": (2, 1, 4.0, 1)}
    assert "note: run 'det-a' has no stored outcomes.json for every evaluated scene" in captured.err
    assert "run `coperceive eval run det-a` again or drop --from-scores" in captured.err


def test_cli_refuses_a_bad_request_before_it_reads_any_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = prepare_breakdown_scene(tmp_path)
    for run_id in ("det-b", "det-c"):
        evaluate_run(root, run_id)
    capsys.readouterr()
    config = tmp_path / "eval.yaml"
    config.write_text("criterion: centre\nthresholds: [2.0, 1.0]\ndisplay_threshold: 2.0\n")
    main(["eval", "run", "det-b", "--root", str(root), "--config", str(config)])
    capsys.readouterr()

    def no_records(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("the records were read before the request was checked")

    monkeypatch.setattr("coperceive.evaluation.commands.load_run_records", no_records)
    command = ["eval", "failures", "det-c", "--root", str(root)]
    for flags, message in (
        (["--group-by", "distance,weather"], "unknown cause 'weather'; choose from distance"),
        (["--list", "tag:nope"], "unknown list 'tag:nope'; use tag:<tag>"),
        (["--list", "bucket:distance=50m+"], "--list bucket:distance=50m+ needs --group-by"),
        (["--list", "fusion-worse", "--against", "det-b"], "use --list or --against, not both"),
        (["--against", "det-b"], "differ from 'det-c' [0.5, 0.7]; run `coperceive eval run`"),
        (["--against", "det-z"], "det-z"),
    ):
        with pytest.raises(SystemExit) as caught:
            main([*command, *flags])
        assert caught.value.code == 1
        assert message in capsys.readouterr().err


def test_cli_delta_against_a_second_run_and_the_protocol_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = prepare_breakdown_scene(tmp_path)
    for run_id in ("det-b", "det-c"):
        evaluate_run(root, run_id)
    capsys.readouterr()
    # det-b finds the pedestrian, det-c does not: one added miss on the one frame.
    main(["eval", "failures", "det-c", "--root", str(root), "--against", "det-b", "--json", "-"])
    chosen = json.loads(capsys.readouterr().out)["list"]
    assert chosen["against"] == "det-b"
    assert [(row["frame_id"], row["value"], row["object_ids"]) for row in chosen["rows"]] == [
        ("frame:bins:vehicle:fused:0", 2.0, ["gt:bins:vehicle:0:1"])
    ]
    assert chosen["summary"]["worse"] == 1 and chosen["summary"]["compared_frames"] == 1
    main(["eval", "failures", "det-b", "--root", str(root), "--against", "det-c"])
    out = capsys.readouterr().out
    assert "list\trun-delta\tFrames where run det-b is worse than run det-c" in out
    assert "vehicle/fused" not in out  # det-b is worse nowhere
    # The summary tells "nothing worse" from "nothing compared", and the rows line shows the cut.
    assert (
        "summary\tcompared 1\tworse 0\tbetter 1\tunchanged 0\toutputs only here 0\t"
        "only in reference 0\nrows\t0 of 0\n"
    ) in out
    main(["eval", "failures", "det-c", "--root", str(root), "--against", "det-b"])
    out = capsys.readouterr().out
    assert "summary\tcompared 1\tworse 1\tbetter 0\tunchanged 0\t" in out
    assert "rows\t1 of 1\n1\tbins\t0\tvehicle/fused\tvalue 2.000\tbadness 2.500\t" in out

    # The same boxes under a second run id: no frame differs, from the scenes and from the
    # stored scores. With one run's outcomes.json gone, --from-scores would weigh the far
    # miss both runs share 1 here and 0.5 there: refused instead of listed as worse.
    predictions = root / "predictions"
    meta = replace(read_run_meta(predictions, "det-c"), run_id="det-d")
    write_run(predictions, "det-d", meta, read_boxes(predictions, "det-c", SCENE))
    evaluate_run(root, "det-d")
    capsys.readouterr()
    same = ["eval", "failures", "det-c", "--root", str(root), "--against", "det-d"]
    variants: list[list[str]] = [[], ["--from-scores"]]
    for extra in variants:
        main([*same, *extra, "--json", "-"])
        chosen = json.loads(capsys.readouterr().out)["list"]
        assert (chosen["total"], chosen["summary"]["unchanged"]) == (0, 1)
    (predictions / "det-c" / SCENE / "outcomes.json").unlink()
    for command in (same, [*same[:2], "det-d", *same[3:5], "--against", "det-c"]):
        with pytest.raises(SystemExit) as caught:
            main([*command, "--from-scores"])
        assert caught.value.code == 1
        error = capsys.readouterr().err
        assert "run 'det-c' has no stored outcomes.json for every evaluated scene" in error
        assert "run `coperceive eval run det-c` again or drop --from-scores" in error
    main([*same, "--json", "-"])  # reading the scenes still compares them
    assert json.loads(capsys.readouterr().out)["list"]["total"] == 0
    evaluate_run(root, "det-c")
    capsys.readouterr()

    # Another config under the same protocol is allowed and named on stderr, as in eval compare.
    config = tmp_path / "eval.yaml"
    config.write_text("score_threshold: 0.35\n", encoding="utf-8")
    main(["eval", "run", "det-b", "--root", str(root), "--config", str(config)])
    capsys.readouterr()
    main(["eval", "failures", "det-c", "--root", str(root), "--against", "det-b", "--json", "-"])
    captured = capsys.readouterr()
    assert json.loads(captured.out)["list"]["total"] == 1
    assert "note: runs 'det-c' and 'det-b' were evaluated with different configs" in captured.err
    assert "score_threshold: 0.3 vs 0.35" in captured.err

    def refused() -> str:
        with pytest.raises(SystemExit) as caught:
            main(["eval", "failures", "det-c", "--root", str(root), "--against", "det-b"])
        assert caught.value.code == 1
        return capsys.readouterr().err

    config.write_text("criterion: centre\nthresholds: [2.0, 1.0]\ndisplay_threshold: 2.0\n")
    main(["eval", "run", "det-b", "--root", str(root), "--config", str(config)])
    capsys.readouterr()
    error = refused()
    assert "run 'det-b' thresholds" in error and "differ from 'det-c' [0.5, 0.7]" in error
    assert "run `coperceive eval run` again with one config" in error
    main(["eval", "run", "det-b", "--root", str(root), "--protocol", "legacy"])
    capsys.readouterr()
    error = refused()
    assert "runs 'det-c' and 'det-b' were evaluated under different protocols" in error
    assert "legacy (pooled, ego-only)" in error and "cannot be compared" in error


def test_cli_delta_warns_when_the_runs_name_different_evaluation_presets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = prepare_breakdown_scene(tmp_path)
    preset = "coperceive-default-v1"  # locks the rules eval run applies when no config is given
    evaluate_run(root, "det-b")
    main(["eval", "run", "det-c", "--root", str(root), "--preset", preset])
    capsys.readouterr()
    command = ["eval", "failures", "det-c", "--root", str(root), "--against", "det-b"]
    main([*command, "--json", "-"])
    captured = capsys.readouterr()
    # The same rules under another name: compared, with a warning and no config note.
    assert json.loads(captured.out)["list"]["total"] == 1
    # It is the warning of `eval compare`, word for word (one helper writes both).
    assert (
        "warning: runs 'det-c' and 'det-b' do not both record an evaluation preset "
        f"(det-c: {preset} sha256 "
    ) in captured.err
    remedy = "; det-b: no evaluation preset); the differences below include the effect of that."
    assert remedy in captured.err
    assert "run `coperceive eval run --preset <id>` again on both runs" in captured.err
    assert "note:" not in captured.err
    main(["eval", "failures", "det-b", "--root", str(root), "--against", "det-c"])
    assert f"(det-b: no evaluation preset; det-c: {preset} sha256 " in capsys.readouterr().err
    # Both runs under the one preset, and neither under any: nothing to warn about.
    main(["eval", "run", "det-b", "--root", str(root), "--preset", preset])
    capsys.readouterr()
    main(command)
    assert "warning:" not in capsys.readouterr().err
    for run_id in ("det-b", "det-c"):
        evaluate_run(root, run_id)
    capsys.readouterr()
    main(command)
    assert "warning:" not in capsys.readouterr().err


def _failures_table(tmp_path: Path, document: dict[str, object], name: str) -> str:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    dest = tmp_path / f"{name}.zip"
    inputs = PaperInputs(failures_path=path, explicit_failures=True)
    export_paper(dest, PaperOptions(), inputs, created_utc="2026-11-02T00:00:00Z")
    with zipfile.ZipFile(dest) as archive:
        return archive.read("tables/failures.tex").decode("utf-8")


def test_paper_export_reads_version_1_and_version_2(tmp_path: Path) -> None:
    records = _hand_counted_run()
    old = mine_failures(records, run_id="run")
    new = mine_failure_groups(records, run_id="run", group_by=("class",))
    assert (old["format_version"], new["format_version"]) == (1, 2)
    table = _failures_table(tmp_path, old, "v1")
    assert "Worst frames" in table and "ghost" in table
    assert _failures_table(tmp_path, new, "v2") == table
    with pytest.raises(PaperExportError, match="format_version must be 1 or 2"):
        _failures_table(tmp_path, {**new, "format_version": 3}, "v3")


def test_bundle_worst_frames_read_version_1_and_version_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "demo"
    target.mkdir()
    root = create(target, seed=0).root
    ranking = root / "predictions" / "demo" / "failures.json"

    def chosen(name: str) -> set[tuple[str, int]]:
        request = BundleExportRequest(
            run_id="demo",
            scenes_root=root / "scenes",
            predictions_root=root / "predictions",
            out=tmp_path / f"{name}.cpbundle",
            created_utc="2026-01-01T00:00:00Z",
            dataset_id="demo",
            frames="worst:2",
        )
        with zipfile.ZipFile(export_bundle(request)) as archive:
            manifest = json.loads(archive.read("bundle.json"))
        rows = manifest["sensor_data"]["scenes"]
        return {(row["scene_id"], time_us) for row in rows for time_us in row["frames_included"]}

    without = chosen("none")
    assert len(without) == 2
    command = ["eval", "failures", "demo", "--root", str(root / "scenes"), "--top", "1"]
    command += ["--predictions", str(root / "predictions")]
    main([*command, "--json", str(ranking)])
    old = json.loads(ranking.read_text(encoding="utf-8"))
    # The file's one frame is all worst:2 gets: the exporter read the file, not the scenes.
    worst = {(old["frames"][0]["scene_id"], old["frames"][0]["time_us"])}
    assert old["format_version"] == 1 and chosen("v1") == worst
    main([*command, "--group-by", "class", "--json", str(ranking)])
    new = json.loads(ranking.read_text(encoding="utf-8"))
    assert new["format_version"] == 2 and new["frames"] == old["frames"]
    assert chosen("v2") == worst
    capsys.readouterr()
