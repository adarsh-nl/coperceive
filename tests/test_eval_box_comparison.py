# SPDX-License-Identifier: Apache-2.0
"""The box comparison of two runs on one scene, on a hand-built scene.

One vehicle at the origin with two samples and six ground-truth cars, all on the x axis
so a box's distance is its x. Run ``det-a`` and run ``det-b`` are written so that every
status and every difference class appears, and every expected value below was counted by
hand before the code ran. Both runs are scored within 70 m, so the car at 80 m is ignored.

    sample 0        x    visibility   det-a          det-b          class
    row 0          10    1.0          tp (0.9)       tp (0.95)      both
    row 1          20    0.5          tp (0.8)       miss           only_a
    row 2          40    0.1          miss           tp (0.85)      only_b
    row 3          60    none         miss           miss           neither
    row 4          80    none         ignored        ignored        excluded
    det-a also predicts a car at (0, -35), a false positive, and one at 90 m, ignored.

    sample 100000
    row 5          10    1.0          miss           tp (0.9)       only_b
    det-a predicts a car at (0, 25), a false positive, and the right box at score 0.1,
    which is under the score threshold of 0.3.

``det-a`` has a second output, ``single``, that ``det-b`` lacks. No dataset frame is used.

Two smaller hand-built scenes follow, each with its table in its test: ``edge`` puts a box
on every threshold the document inherits, and ``union`` has two agents, so a ``fused``
output is scored against boxes that another agent adds.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import shutil
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from coperceive import evalview
from coperceive.app.box_comparison_models import BoxComparison
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.evaluation.box_comparison import (
    DIFFERENCES,
    build_box_comparison,
    difference,
    render_box_comparison,
)
from coperceive.evaluation.evaluate import EvaluationError
from coperceive.evaluation.predictions import PredictionBox, PredictionError, RunMeta, write_run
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
from coperceive.se3 import SE3
from coperceive.store import write_scene
from fastapi.testclient import TestClient

SCENE = "pair"
LATER = 100000
ROOT = Path(__file__).parents[1]
SCHEMA: dict[str, Any] = json.loads(
    (ROOT / "docs/spec/box-comparison.schema.json").read_text(encoding="utf-8")
)
URL = f"/api/scenes/{SCENE}/predictions/det-a/box-comparison"
ZERO = {"tp": 0, "fp": 0, "miss": 0, "ignored_gt": 0, "ignored_predictions": 0}


def _scene() -> Scene:
    identity = SE3.identity()
    agent = Agent(
        "vehicle",
        AgentType.VEHICLE,
        (StampedPose(0, identity), StampedPose(LATER, identity)),
        (("name", "car"),),
    )

    def car(time_us: int, track: str, x: float, visibility: float | None) -> Annotation:
        return Annotation(
            "vehicle",
            time_us,
            track,
            "car",
            (x, 0.0, 0.0),
            (4.0, 2.0, 1.5),
            identity,
            visibility,
            BoxFrame.WORLD,
        )

    annotations = (
        car(0, "both", 10.0, 1.0),
        car(0, "only-a", 20.0, 0.5),
        car(0, "only-b", 40.0, 0.1),
        car(0, "neither", 60.0, None),
        car(0, "beyond", 80.0, None),
        car(LATER, "later", 10.0, 1.0),
    )
    clock = Clock("us", "synthetic box comparison scene")
    return Scene(SCHEMA_VERSION, SCENE, "world", clock, (agent,), (), annotations, ())


def _box(
    source: str,
    time_us: int,
    score: float,
    x: float,
    y: float = 0.0,
    *,
    scene: str = SCENE,
    agent: str = "vehicle",
) -> PredictionBox:
    return PredictionBox(
        scene,
        agent,
        source,
        time_us,
        "car",
        score,
        None,
        (x, y, 0.0),
        (4.0, 2.0, 1.5),
        SE3.identity(),
        BoxFrame.WORLD,
    )


def _meta(run_id: str, *sources: str) -> RunMeta:
    notes = tuple((source, "synthetic") for source in sources)
    return RunMeta(run_id, "fixture", "constant", ("car",), notes, "2026-12-22T00:00:00Z")


def _prepare(tmp_path: Path) -> Path:
    """The scene and the two runs of the table above, not yet evaluated."""
    root = tmp_path / "scenes"
    write_scene(_scene(), root / SCENE)
    (root / SCENE / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    write_run(
        root / "predictions",
        "det-a",
        _meta("det-a", "fused", "single"),
        (
            _box("fused", 0, 0.9, 10.0),  # row 0: tp on ground-truth row 0
            _box("fused", 0, 0.8, 20.0),  # row 1: tp on ground-truth row 1
            _box("fused", 0, 0.6, 0.0, -35.0),  # row 2: fp
            _box("fused", 0, 0.7, 90.0),  # row 3: ignored, beyond 70 m
            _box("fused", LATER, 0.8, 0.0, 25.0),  # row 4: fp
            _box("fused", LATER, 0.1, 10.0),  # row 5: below the score threshold
            _box("single", 0, 0.9, 10.0),  # row 6: the output det-b lacks
        ),
    )
    write_run(
        root / "predictions",
        "det-b",
        _meta("det-b", "fused"),
        (
            _box("fused", 0, 0.95, 10.0),  # row 0: tp on ground-truth row 0
            _box("fused", 0, 0.85, 40.0),  # row 1: tp on ground-truth row 2
            _box("fused", LATER, 0.9, 10.0),  # row 2: tp on ground-truth row 5
        ),
    )
    return root


def _evaluate(root: Path, run_id: str, config: str | None = "max_range_m: 70\n") -> None:
    arguments = ["eval", "run", run_id, "--root", str(root)]
    if config is not None:
        path = root.parent / f"{run_id}-eval.yaml"
        path.write_text(config, encoding="utf-8")
        arguments += ["--config", str(path)]
    main(arguments)


@pytest.fixture
def root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    """Both runs evaluated within 70 m."""
    prepared = _prepare(tmp_path)
    _evaluate(prepared, "det-a")
    _evaluate(prepared, "det-b")
    capsys.readouterr()
    return prepared


def _agent(agent_id: str, x: float, *times_us: int) -> Agent:
    """A vehicle that stands at ``(x, 0, 0)`` at every one of ``times_us``."""
    pose = SE3.identity().translation(x, 0.0, 0.0)
    poses = tuple(StampedPose(time_us, pose) for time_us in times_us)
    return Agent(agent_id, AgentType.VEHICLE, poses, (("name", "car"),))


def _car(
    agent_id: str, time_us: int, track: str | None, x: float, y: float, visibility: float | None
) -> Annotation:
    """A car one agent annotates, placed in the world frame."""
    size = (4.0, 2.0, 1.5)
    centre = (x, y, 0.0)
    return Annotation(
        agent_id, time_us, track, "car", centre, size, SE3.identity(), visibility, BoxFrame.WORLD
    )


def _scored(
    tmp_path: Path,
    agents: tuple[Agent, ...],
    annotations: tuple[Annotation, ...],
    scene_id: str,
    config: str | None,
    runs: Mapping[str, tuple[PredictionBox, ...]],
) -> Path:
    """One more hand-built scene under its own root, with its runs evaluated under ``config``."""
    root = tmp_path / "scenes"
    clock = Clock("us", "synthetic box comparison scene")
    scene = Scene(SCHEMA_VERSION, scene_id, "world", clock, agents, (), annotations, ())
    write_scene(scene, root / scene_id)
    (root / scene_id / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    for run_id, boxes in runs.items():
        sources = dict.fromkeys(box.source for box in boxes)
        write_run(root / "predictions", run_id, _meta(run_id, *sources), boxes)
        _evaluate(root, run_id, config)
    return root


def _build(root: Path, a: str = "det-a", b: str = "det-b", scene_id: str = SCENE) -> Any:
    """The document as a reader of the file sees it (after one trip through JSON)."""
    document = build_box_comparison(root / "predictions", scene_id, a, b)
    return json.loads(render_box_comparison(document))


def _text(predictions: Path, a: str = "det-a", b: str = "det-b") -> str:
    return render_box_comparison(build_box_comparison(predictions, SCENE, a, b))


def _fused(document: Any) -> Any:
    (output,) = document["outputs"]
    assert (output["agent_id"], output["source"]) == ("vehicle", "fused")
    return output


def _differences(**counts: int) -> dict[str, int]:
    return {**dict.fromkeys(DIFFERENCES, 0), **counts}


def _run_counts(**counts: int) -> dict[str, int]:
    return {**ZERO, "below_threshold": 0, **counts}


def _held_to_metrics(root: Path, scene_id: str, output: Any, **runs: str) -> None:
    """Per sample and in total, one output's counts equal what ``eval run`` wrote for the
    run on each side (``a="<run id>", b="<run id>"``)."""
    for side, run_id in runs.items():
        path = root / "predictions" / run_id / scene_id / "metrics.json"
        metrics = json.loads(path.read_text(encoding="utf-8"))
        (stored,) = [
            item
            for item in metrics["outputs"]
            if (item["agent_id"], item["source"]) == (output["agent_id"], output["source"])
        ]
        samples = {sample["time_us"]: sample for sample in stored["samples"]}
        for frame in output["frames"]:
            for key in ("tp", "fp", "miss", "ignored_gt"):
                assert frame["counts"][side][key] == samples[frame["time_us"]][key], (side, key)
        for key in ("tp", "fp", "miss"):
            assert output["totals"][side][key] == stored["totals"][key], (side, key)


def _bins(output: Any, name: str) -> dict[str, tuple[int, int, dict[str, int]]]:
    """Per bin of one breakdown: objects in run a, objects in run b, boxes per class."""
    return {
        item["bin"]: (
            item["runs"]["a"]["n_objects"],
            item["runs"]["b"]["n_objects"],
            item["differences"],
        )
        for item in output["breakdowns"][name]
    }


def _compare(root: Path, *extra: str) -> list[str]:
    return ["eval", "compare", "det-a", "det-b", "--root", str(root), *extra]


def _schema_problems(document: Any) -> list[str]:
    """What ``jsonschema`` (a test-only dependency) says about ``document``."""
    # Any on purpose: the library's validator methods are only partly typed.
    validator: Any = importlib.import_module("jsonschema").Draft202012Validator
    validator.check_schema(SCHEMA)
    errors: Any = validator(SCHEMA).iter_errors(document)
    return [f"{error.json_path}: {error.message}" for error in errors]


def _client(root: Path) -> Any:
    # Any on purpose: where the HTTP client's types are not installed its methods are
    # unknown to the type checker, and these tests read only status and JSON.
    return TestClient(create_app(root=root, token=None), raise_server_exceptions=False)


def _served(root: Path, raw_path: str) -> tuple[int, str]:
    """Status and detail of one GET with ``compare=det-b``, handed to the app as an HTTP
    server hands it over: the request path unquoted once (the test client does it twice)."""
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope: dict[str, Any] = {"type": "http", "http_version": "1.1", "method": "GET", "headers": []}
    scope |= {"scheme": "http", "root_path": "", "query_string": b"compare=det-b"}
    scope |= {"path": unquote(raw_path), "raw_path": raw_path.encode("ascii")}
    app: Any = create_app(root=root, token=None)
    asyncio.run(app(scope, receive, send))
    return sent[0]["status"], json.loads(sent[1]["body"])["detail"]


# ---- statuses, difference classes and counts ------------------------------------------


def test_every_status_and_difference_class_matches_the_hand_count(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = tmp_path / "out" / "boxes.json"
    main(_compare(root, "--box-comparison", SCENE, str(destination)))
    assert f"wrote {destination}" in capsys.readouterr().err
    document = json.loads(destination.read_text(encoding="utf-8"))

    assert document["format"] == "coperceive-box-comparison"
    assert document["format_version"] == 1
    assert document["scene_id"] == SCENE
    assert document["thresholds"] == [0.5, 0.7]
    assert document["protocol"]["label"] == "ranking per_frame, ground truth connected_union (70 m)"
    assert document["notes"] == []
    assert document["distance_source"] == "outcomes"
    assert document["runs"]["a"] == {
        "run_id": "det-a",
        "preset": None,
        "display_threshold": 0.5,
        "score_threshold": 0.3,
        "records": "outcomes",
    }
    assert document["runs"]["b"]["run_id"] == "det-b"
    assert document["outputs_only_in"] == {
        "a": [{"agent_id": "vehicle", "source": "single"}],
        "b": [],
    }

    output = _fused(document)
    first, second = output["frames"]
    assert (first["time_us"], second["time_us"]) == (0, LATER)
    boxes = [
        (box["row"], box["a"], box["b"], box["difference"], box["distance_bin"], box["occlusion"])
        for box in first["ground_truth"]
    ]
    assert boxes == [
        (0, "tp", "tp", "both", "0-30m", "clear"),
        (1, "tp", "miss", "only_a", "0-30m", "partial"),
        (2, "miss", "tp", "only_b", "30-50m", "heavy"),
        (3, "miss", "miss", "neither", "50m+", "unknown"),
        (4, "ignored", "ignored", "excluded", "50m+", "unknown"),
    ]
    assert first["ground_truth"][2] == {
        "key": f"gt:{SCENE}:vehicle:0:2",
        "row": 2,
        "track_id": "only-b",
        "category": "car",
        "distance_m": 40.0,
        "distance_bin": "30-50m",
        "visibility": 0.1,
        "occlusion": "heavy",
        "a": "miss",
        "b": "tp",
        "difference": "only_b",
    }
    assert first["ground_truth"][3]["visibility"] is None
    # True and false positives are listed; the ignored box at 90 m (row 3) is only counted.
    assert first["predictions"]["a"] == [
        {"row": 0, "category": "car", "score": 0.9, "status": "tp", "gt_row": 0},
        {"row": 1, "category": "car", "score": 0.8, "status": "tp", "gt_row": 1},
        {"row": 2, "category": "car", "score": 0.6, "status": "fp", "gt_row": None},
    ]
    assert first["predictions"]["b"] == [
        {"row": 0, "category": "car", "score": 0.95, "status": "tp", "gt_row": 0},
        {"row": 1, "category": "car", "score": 0.85, "status": "tp", "gt_row": 2},
    ]
    assert first["counts"] == {
        "differences": _differences(both=1, only_a=1, only_b=1, neither=1, excluded=1),
        "a": _run_counts(tp=2, fp=1, miss=2, ignored_gt=1, ignored_predictions=1),
        "b": _run_counts(tp=2, miss=2, ignored_gt=1),
    }

    (later,) = second["ground_truth"]
    assert (later["row"], later["a"], later["b"]) == (5, "miss", "tp")
    assert later["difference"] == "only_b"
    # The box under the score threshold (row 5) took nothing and is only counted.
    assert second["predictions"]["a"] == [
        {"row": 4, "category": "car", "score": 0.8, "status": "fp", "gt_row": None}
    ]
    assert second["predictions"]["b"] == [
        {"row": 2, "category": "car", "score": 0.9, "status": "tp", "gt_row": 5}
    ]
    assert second["counts"] == {
        "differences": _differences(only_b=1),
        "a": _run_counts(fp=1, miss=1, below_threshold=1),
        "b": _run_counts(tp=1),
    }
    assert output["totals"] == {
        "differences": _differences(both=1, only_a=1, only_b=2, neither=1, excluded=1),
        "a": _run_counts(
            tp=2, fp=2, miss=3, ignored_gt=1, ignored_predictions=1, below_threshold=1
        ),
        "b": _run_counts(tp=3, miss=2, ignored_gt=1),
    }


def test_the_counts_are_the_evaluators_own(root: Path) -> None:
    """Per sample and in total, tp, fp, miss and ignored_gt equal what ``eval run`` wrote."""
    _held_to_metrics(root, SCENE, _fused(_build(root)), a="det-a", b="det-b")


def test_the_difference_class_of_every_pair_of_statuses() -> None:
    found = {
        ("tp", "tp"): "both",
        ("tp", "miss"): "only_a",
        ("miss", "tp"): "only_b",
        ("miss", "miss"): "neither",
    }
    for status_a in ("tp", "miss", "ignored", "absent"):
        for status_b in ("tp", "miss", "ignored", "absent"):
            expected = found.get((status_a, status_b), "excluded")
            assert difference(status_a, status_b) == expected, (status_a, status_b)


def test_a_box_one_evaluation_does_not_hold_is_absent_and_excluded(root: Path) -> None:
    """A scene prepared again between two evaluations can leave a row only one run has."""
    path = root / "predictions" / "det-b" / SCENE / "outcomes.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    kept = [item for item in stored["records"] if (item["kind"], item["row"]) != ("gt", 3)]
    assert len(kept) == len(stored["records"]) - 1
    path.write_text(json.dumps({**stored, "records": kept}), encoding="utf-8")

    output = _fused(_build(root))
    box = output["frames"][0]["ground_truth"][3]
    assert (box["row"], box["a"], box["b"], box["difference"]) == (3, "miss", "absent", "excluded")
    assert box["distance_m"] == 60.0
    assert output["totals"]["differences"] == _differences(both=1, only_a=1, only_b=2, excluded=2)
    assert output["totals"]["b"]["miss"] == 1
    validate_schema(_build(root), SCHEMA)


def test_boxes_on_a_bin_edge_the_score_threshold_and_the_range_limit(tmp_path: Path) -> None:
    """Every number sits exactly on an edge the document inherits: 30, 50, 70, 0.5 and 0.25
    are exact in binary, and 0.2 and 0.6 are stored as the same doubles as the edges.

        row    x    visibility   edge-a        edge-b         class     bins
        0     10    1.0          tp (0.5)      miss (0.25)    only_a    0-30m, clear
        1     30    0.2          tp (0.9)      tp (0.9)       both      30-50m, partial
        2     50    0.6          miss          tp (0.9)       only_b    50m+, clear
        3     70    none         tp (0.9)      miss           only_a    50m+, unknown

    A bin holds its lower edge and not its upper one: 30 m is in ``30-50m`` and 50 m in
    ``50m+``; visibility 0.2 is ``partial`` and 0.6 is ``clear``. Under ``score_threshold:
    0.5`` a score of exactly 0.5 is kept and 0.25 is not, so row 0 is found by ``edge-a``
    only. Under ``max_range_m: 70`` a box at exactly 70 m is kept, as ground truth (a miss
    in ``edge-b``, not ignored) and as a prediction (a true positive in ``edge-a``).
    """
    annotations = (
        _car("vehicle", 0, "on-the-score", 10.0, 0.0, 1.0),
        _car("vehicle", 0, "on-30-m", 30.0, 0.0, 0.2),
        _car("vehicle", 0, "on-50-m", 50.0, 0.0, 0.6),
        _car("vehicle", 0, "on-the-range", 70.0, 0.0, None),
    )

    def at(score: float, x: float) -> PredictionBox:
        return _box("fused", 0, score, x, scene="edge")

    runs = {
        "edge-a": (at(0.5, 10.0), at(0.9, 30.0), at(0.9, 70.0)),
        "edge-b": (at(0.25, 10.0), at(0.9, 30.0), at(0.9, 50.0)),
    }
    config = "max_range_m: 70\nscore_threshold: 0.5\n"
    root = _scored(tmp_path, (_agent("vehicle", 0.0, 0),), annotations, "edge", config, runs)
    document = _build(root, "edge-a", "edge-b", "edge")
    assert document["notes"] == []
    assert [document["runs"][side]["score_threshold"] for side in ("a", "b")] == [0.5, 0.5]
    (output,) = document["outputs"]
    (frame,) = output["frames"]
    boxes = [
        (box["row"], box["distance_m"], box["visibility"], box["a"], box["b"], box["difference"])
        for box in frame["ground_truth"]
    ]
    assert boxes == [
        (0, 10.0, 1.0, "tp", "miss", "only_a"),
        (1, 30.0, 0.2, "tp", "tp", "both"),
        (2, 50.0, 0.6, "miss", "tp", "only_b"),
        (3, 70.0, None, "tp", "miss", "only_a"),
    ]
    assert [(box["distance_bin"], box["occlusion"]) for box in frame["ground_truth"]] == [
        ("0-30m", "clear"),
        ("30-50m", "partial"),
        ("50m+", "clear"),
        ("50m+", "unknown"),
    ]
    assert frame["predictions"]["a"] == [
        {"row": 0, "category": "car", "score": 0.5, "status": "tp", "gt_row": 0},
        {"row": 1, "category": "car", "score": 0.9, "status": "tp", "gt_row": 1},
        {"row": 2, "category": "car", "score": 0.9, "status": "tp", "gt_row": 3},
    ]
    # edge-b's row 0, at 0.25, is under the threshold: counted, not listed.
    assert frame["predictions"]["b"] == [
        {"row": 1, "category": "car", "score": 0.9, "status": "tp", "gt_row": 1},
        {"row": 2, "category": "car", "score": 0.9, "status": "tp", "gt_row": 2},
    ]
    assert frame["counts"] == output["totals"]
    assert output["totals"] == {
        "differences": _differences(both=1, only_a=2, only_b=1),
        "a": _run_counts(tp=3, miss=1),
        "b": _run_counts(tp=2, miss=2, below_threshold=1),
    }
    _held_to_metrics(root, "edge", output, a="edge-a", b="edge-b")
    assert _bins(output, "distance") == {
        "0-30m": (1, 1, _differences(only_a=1)),
        "30-50m": (1, 1, _differences(both=1)),
        "50m+": (2, 2, _differences(only_a=1, only_b=1)),
    }
    assert _bins(output, "occlusion") == {
        "heavy": (0, 0, _differences()),
        "partial": (1, 1, _differences(both=1)),
        "clear": (2, 2, _differences(only_a=1, only_b=1)),
        "unknown": (1, 1, _differences(only_a=1)),
    }
    validate_schema(document, SCHEMA)


def test_a_fused_output_with_boxes_another_agent_adds_keeps_one_entry_per_box(
    tmp_path: Path,
) -> None:
    """Two agents 20 m apart, in range of each other, and no LiDAR sweep in the scene, so
    the ``fused`` output of ``ego`` is scored against its own box and every box ``helper``
    annotates that is not the same object (rows 2 to 5; row 1 is row 0 seen again).

        (ego, fused)       at     union-a    union-b    class
        row 0  ego's       0      tp         tp         both
        row 2  helper's    0      tp         miss       only_a
        row 3  helper's    0      tp         miss       only_a     (no track id)
        row 4  helper's    0      miss       tp         only_b     (no track id)
        row 5  helper's    later  tp         miss       only_a     (no track id)

        (helper, single): its own rows 1 to 5
        row 1              0      tp         miss       only_a
        row 2              0      miss       tp         only_b
        rows 3 and 4       0      miss       miss       neither
        row 5              later  miss       tp         only_b
        union-a also predicts a car at (0, -35): a false positive.
    """
    agents = (_agent("ego", 0.0, 0, LATER), _agent("helper", 20.0, 0, LATER))
    annotations = (
        _car("ego", 0, "ego-view", 10.0, 0.0, 1.0),
        _car("helper", 0, "helper-view", 10.0, 0.0, 1.0),
        _car("helper", 0, "helper-only", 30.0, 0.0, 1.0),
        _car("helper", 0, None, 30.0, 10.0, None),
        _car("helper", 0, None, 40.0, 10.0, None),
        _car("helper", LATER, None, 30.0, 10.0, None),
    )

    def fused(time_us: int, score: float, x: float, y: float = 0.0) -> PredictionBox:
        return _box("fused", time_us, score, x, y, scene="union", agent="ego")

    def single(time_us: int, score: float, x: float, y: float = 0.0) -> PredictionBox:
        return _box("single", time_us, score, x, y, scene="union", agent="helper")

    runs = {
        "union-a": (
            fused(0, 0.9, 10.0),
            fused(0, 0.8, 30.0),
            fused(0, 0.7, 30.0, 10.0),
            fused(LATER, 0.9, 30.0, 10.0),
            single(0, 0.9, 10.0),
            single(0, 0.6, 0.0, -35.0),
        ),
        "union-b": (
            fused(0, 0.9, 10.0),
            fused(0, 0.8, 40.0, 10.0),
            single(0, 0.9, 30.0),
            single(LATER, 0.9, 30.0, 10.0),
        ),
    }
    root = _scored(tmp_path, agents, annotations, "union", None, runs)

    def rows(output: Any) -> list[tuple[int, int, str, str, str]]:
        return [
            (frame["time_us"], box["row"], box["a"], box["b"], box["difference"])
            for frame in output["frames"]
            for box in frame["ground_truth"]
        ]

    document = _build(root, "union-a", "union-b", "union")
    assert document["protocol"]["gt_scope"] == "connected_union"
    assert document["outputs_only_in"] == {"a": [], "b": []}
    ego, helper = document["outputs"]
    assert (ego["agent_id"], ego["source"]) == ("ego", "fused")
    assert (helper["agent_id"], helper["source"]) == ("helper", "single")
    assert rows(ego) == [
        (0, 0, "tp", "tp", "both"),
        (0, 2, "tp", "miss", "only_a"),
        (0, 3, "tp", "miss", "only_a"),
        (0, 4, "miss", "tp", "only_b"),
        (LATER, 5, "tp", "miss", "only_a"),
    ]
    assert rows(helper) == [
        (0, 1, "tp", "miss", "only_a"),
        (0, 2, "miss", "tp", "only_b"),
        (0, 3, "miss", "miss", "neither"),
        (0, 4, "miss", "miss", "neither"),
        (LATER, 5, "miss", "tp", "only_b"),
    ]
    # The key names the output's agent and the scene-wide annotation row: the box helper
    # adds is one entry under ego's fused output and another under helper's own.
    assert ego["frames"][0]["ground_truth"][1]["key"] == "gt:union:ego:0:2"
    assert helper["frames"][0]["ground_truth"][1]["key"] == "gt:union:helper:0:2"
    assert ego["totals"]["differences"] == _differences(both=1, only_a=3, only_b=1)
    assert helper["totals"]["differences"] == _differences(only_a=1, only_b=2, neither=2)
    assert helper["totals"]["a"] == _run_counts(tp=1, fp=1, miss=4)

    # Against the second run and against itself: one entry per box, every box in exactly
    # one class, and the evaluator's own counts.
    for first, second in (("union-a", "union-b"), ("union-a", "union-a")):
        compared = _build(root, first, second, "union")
        assert len(compared["outputs"]) == 2
        for output in compared["outputs"]:
            keys = [box["key"] for frame in output["frames"] for box in frame["ground_truth"]]
            assert len(keys) == len(set(keys)) == 5
            for frame in output["frames"]:
                classes = frame["counts"]["differences"]
                assert sum(classes.values()) == len(frame["ground_truth"])
            _held_to_metrics(root, "union", output, a=first, b=second)
        validate_schema(compared, SCHEMA)


# ---- accuracy by range and occlusion --------------------------------------------------


def test_the_bins_are_those_of_eval_compare_with_the_box_classes_in_each(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compared = tmp_path / "compare.json"
    main(_compare(root, "--from-scores", "--by", "distance,occlusion", "--json", str(compared)))
    capsys.readouterr()
    reference = json.loads(compared.read_text(encoding="utf-8"))
    (expected,) = [item for item in reference["outputs"] if item["source"] == "fused"]
    document = _build(root)
    assert document["distance_edges_m"] == reference["distance_edges_m"] == [0.0, 30.0, 50.0]
    assert document["visibility_edges"] == reference["visibility_edges"] == [0.2, 0.6]
    breakdowns = _fused(document)["breakdowns"]
    for name in ("distance", "occlusion"):
        theirs = expected["breakdowns"][name]
        assert [item["bin"] for item in breakdowns[name]] == [item["bin"] for item in theirs]
        for mine, other in zip(breakdowns[name], theirs, strict=True):
            assert mine["runs"] == {"a": other["runs"]["det-a"], "b": other["runs"]["det-b"]}
            assert mine["delta_b_minus_a"] == other["delta_b_minus_a"]

    distance = {item["bin"]: item for item in breakdowns["distance"]}
    assert list(distance) == ["0-30m", "30-50m", "50m+"]
    assert distance["0-30m"]["differences"] == _differences(both=1, only_a=1, only_b=1)
    assert distance["30-50m"]["differences"] == _differences(only_b=1)
    assert distance["50m+"]["differences"] == _differences(neither=1, excluded=1)
    # 30 to 50 m holds row 2 alone: det-a has only its false positive at 35 m there (AP 0),
    # det-b finds the box (AP 1). Beyond 50 m row 3 counts and the ignored row 4 does not.
    middle = distance["30-50m"]["runs"]
    assert (middle["a"]["n_objects"], middle["a"]["ap"]["0.5"]["mean"]) == (1, 0.0)
    assert (middle["b"]["n_objects"], middle["b"]["ap"]["0.5"]["mean"]) == (1, 1.0)
    assert distance["30-50m"]["delta_b_minus_a"]["0.5"]["mean"] == 1.0
    assert distance["0-30m"]["runs"]["a"]["n_objects"] == 3
    assert distance["50m+"]["runs"]["b"]["n_objects"] == 1

    occlusion = {item["bin"]: item for item in breakdowns["occlusion"]}
    assert list(occlusion) == ["heavy", "partial", "clear", "unknown"]
    assert occlusion["heavy"]["differences"] == _differences(only_b=1)
    assert occlusion["partial"]["differences"] == _differences(only_a=1)
    assert occlusion["clear"]["differences"] == _differences(both=1, only_b=1)
    assert occlusion["unknown"]["differences"] == _differences(neither=1, excluded=1)
    for name in ("distance", "occlusion"):
        summed = dict.fromkeys(DIFFERENCES, 0)
        for item in breakdowns[name]:
            for key, value in item["differences"].items():
                summed[key] += value
        assert summed == _fused(document)["totals"]["differences"], name


def test_other_bin_edges_are_used_and_an_empty_bin_says_no_objects(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = tmp_path / "boxes.json"
    edges = ("--distance-bins", "0,5,45", "--visibility-bins", "0.3")
    main(_compare(root, *edges, "--box-comparison", SCENE, str(destination)))
    capsys.readouterr()
    document = json.loads(destination.read_text(encoding="utf-8"))
    assert document["distance_edges_m"] == [0.0, 5.0, 45.0]
    assert document["visibility_edges"] == [0.3]
    output = _fused(document)
    empty = output["breakdowns"]["distance"][0]
    assert empty["bin"] == "0-5m"
    assert empty["runs"]["a"]["ap"]["0.5"] == {
        "mean": None,
        "n_objects": 0,
        "note": "no objects",
        "by_class": {},
    }
    assert empty["differences"] == _differences()
    assert [box["distance_bin"] for box in output["frames"][0]["ground_truth"]] == [
        "5-45m",
        "5-45m",
        "5-45m",
        "45m+",
        "45m+",
    ]
    assert output["frames"][0]["ground_truth"][2]["occlusion"] == "0.000-0.300"
    validate_schema(document, SCHEMA)


# ---- refusals, notes and warnings: the rules of eval compare --------------------------


def _refused_by_compare(root: Path, capsys: pytest.CaptureFixture[str]) -> str:
    """The one line ``eval compare`` prints on stderr when it refuses the two runs."""
    with pytest.raises(SystemExit) as caught:
        main(_compare(root))
    assert caught.value.code == 1
    (line,) = capsys.readouterr().err.splitlines()
    return line


@pytest.mark.parametrize(
    ("config", "words"),
    [
        ("max_range_m: 70\nthresholds: [0.3, 0.5, 0.7]\n", "thresholds [0.3, 0.5, 0.7] differ"),
        ("max_range_m: 70\nranking_scope: pooled\n", "different protocols"),
        ("max_range_m: 70\ncomm_range_m: 50\n", "different protocols"),
    ],
)
def test_runs_eval_compare_refuses_are_refused_with_its_sentence(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], config: str, words: str
) -> None:
    _evaluate(root, "det-b", config)
    capsys.readouterr()
    sentence = _refused_by_compare(root, capsys)
    assert words in sentence

    with pytest.raises(PredictionError) as refused:
        build_box_comparison(root / "predictions", SCENE, "det-a", "det-b")
    assert str(refused.value) == sentence

    destination = tmp_path / "boxes.json"
    with pytest.raises(SystemExit) as caught:
        main(_compare(root, "--box-comparison", SCENE, str(destination)))
    assert caught.value.code == 1
    assert capsys.readouterr().err.splitlines() == [sentence]
    assert not destination.exists()

    response = _client(root).get(URL, params={"compare": "det-b"})
    assert response.status_code == 400
    assert response.json() == {"detail": sentence}


def test_a_config_difference_is_the_note_of_eval_compare_and_an_ignored_box_is_excluded(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """det-b scored again without the 70 m limit: the car at 80 m is a miss there."""
    _evaluate(root, "det-b", None)
    capsys.readouterr()
    main(_compare(root))
    (note,) = [line for line in capsys.readouterr().out.splitlines() if line.startswith("note:")]
    assert "max_range_m: 70.0 vs null" in note

    document = _build(root)
    assert document["notes"] == [note]
    box = _fused(document)["frames"][0]["ground_truth"][4]
    assert (box["a"], box["b"], box["difference"]) == ("ignored", "miss", "excluded")
    far = _fused(document)["breakdowns"]["distance"][2]
    assert (far["runs"]["a"]["n_objects"], far["runs"]["b"]["n_objects"]) == (1, 2)


def test_a_run_that_stopped_early_has_the_partial_line_of_eval_compare_in_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """det-b says it stopped early, and a second scene of the root has no boxes from it."""
    prepared = _prepare(tmp_path)
    write_scene(replace(_scene(), scene_id="unfinished"), prepared / "unfinished")
    (prepared / "unfinished" / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    path = prepared / "predictions" / "det-b" / "run.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**stored, "provenance": {"status": "partial"}}), encoding="utf-8")
    _evaluate(prepared, "det-a")
    _evaluate(prepared, "det-b")
    capsys.readouterr()

    main(_compare(prepared))
    (line,) = [text for text in capsys.readouterr().out.splitlines() if "partial" in text]
    assert line == "det-b: partial: 1 of 2 scenes"
    assert _build(prepared)["notes"] == [line]
    assert _build(prepared, "det-b", "det-a")["notes"] == [line]
    validate_schema(_build(prepared), SCHEMA)


def test_different_evaluation_presets_are_a_warning_in_the_document(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prepared = _prepare(tmp_path)
    main(["eval", "run", "det-a", "--root", str(prepared), "--preset", "coperceive-default-v1"])
    _evaluate(prepared, "det-b", None)
    capsys.readouterr()
    document = _build(prepared)
    preset = document["runs"]["a"]["preset"]
    assert preset["id"] == "coperceive-default-v1"
    assert document["runs"]["b"]["preset"] is None
    # The configs are equal (the preset is the defaults), so the warning stands alone, and
    # it is the line `eval compare` prints for the same two runs, word for word.
    warning = (
        "warning: runs 'det-a' and 'det-b' do not both record an evaluation preset "
        f"(det-a: coperceive-default-v1 sha256 {preset['sha256'][:12]}; det-b: no evaluation "
        "preset); the differences below include the effect of that. To compare like with "
        "like, run `coperceive eval run --preset <id>` again on both runs with one "
        "evaluation preset"
    )
    assert document["notes"] == [warning]
    main(["eval", "compare", "det-a", "det-b", "--root", str(prepared)])
    assert warning in capsys.readouterr().out
    validate_schema(document, SCHEMA)

    main(["eval", "run", "det-b", "--root", str(prepared), "--preset", "coperceive-default-v1"])
    capsys.readouterr()
    assert _build(prepared)["notes"] == []


# ---- where the statuses are read -------------------------------------------------------


def test_without_outcomes_json_the_match_table_is_read_as_from_scores_does(root: Path) -> None:
    full = _build(root)

    def statuses(document: Any) -> list[tuple[int, str, str, str]]:
        return [
            (box["row"], box["a"], box["b"], box["difference"])
            for frame in _fused(document)["frames"]
            for box in frame["ground_truth"]
        ]

    (root / "predictions" / "det-b" / SCENE / "outcomes.json").unlink()
    mixed = _build(root)
    assert mixed["runs"]["a"]["records"] == "outcomes"
    assert mixed["runs"]["b"]["records"] == "matches"
    assert mixed["distance_source"] == "unavailable"
    # Only det-b has no distances: its objects and AP are all under `unknown`, the boxes
    # stay in det-a's bins, and a note names the run to evaluate again.
    assert full["notes"] == []
    assert mixed["notes"] == [
        "note: run 'det-b' has no outcomes.json for scene 'pair', so its objects and AP are "
        "all in the `unknown` distance bin while the difference classes are counted in the "
        "other run's bins; run `coperceive eval run det-b` again before reading the distance "
        "split"
    ]
    assert _bins(_fused(mixed), "distance") == {
        "0-30m": (3, 0, _differences(both=1, only_a=1, only_b=1)),
        "30-50m": (1, 0, _differences(only_b=1)),
        "50m+": (1, 0, _differences(neither=1, excluded=1)),
        "unknown": (0, 5, _differences()),
    }
    assert _bins(_fused(mixed), "occlusion") == _bins(_fused(full), "occlusion")
    validate_schema(mixed, SCHEMA)
    assert statuses(mixed) == statuses(full)
    assert _fused(mixed)["totals"] == _fused(full)["totals"]
    for old, new in zip(_fused(full)["frames"], _fused(mixed)["frames"], strict=True):
        assert new["predictions"] == old["predictions"]
    # The distance of a box comes from the run that has one.
    assert _fused(mixed)["frames"][0]["ground_truth"][2]["distance_m"] == 40.0

    (root / "predictions" / "det-a" / SCENE / "outcomes.json").unlink()
    bare = _build(root)
    assert bare["notes"] == []  # neither run has distances: nothing is lopsided
    assert statuses(bare) == statuses(full)
    box = _fused(bare)["frames"][0]["ground_truth"][2]
    assert (box["distance_m"], box["distance_bin"], box["occlusion"]) == (None, "unknown", "heavy")
    distance = _fused(bare)["breakdowns"]["distance"]
    assert [item["bin"] for item in distance] == ["0-30m", "30-50m", "50m+", "unknown"]
    assert distance[3]["differences"] == _fused(full)["totals"]["differences"]
    validate_schema(bare, SCHEMA)


def test_the_scene_is_not_needed_and_the_bytes_do_not_depend_on_the_folder(
    root: Path, tmp_path: Path
) -> None:
    """Only the predictions root is read: no scene table and no point data."""
    first = _text(root / "predictions")
    moved = tmp_path / "elsewhere" / "results"
    shutil.copytree(root / "predictions", moved)
    shutil.rmtree(root)
    assert _text(moved) == first
    assert first.endswith("}\n")
    assert first == json.dumps(json.loads(first), indent=2, sort_keys=True) + "\n"
    assert str(tmp_path) not in first and "created" not in first


def test_a_run_compared_with_itself_differs_nowhere(root: Path) -> None:
    document = _build(root, "det-b", "det-b")
    assert document["outputs_only_in"] == {"a": [], "b": []}
    output = _fused(document)
    assert output["totals"]["differences"] == _differences(both=3, neither=2, excluded=1)
    assert output["totals"]["a"] == output["totals"]["b"]
    for item in output["breakdowns"]["distance"]:
        assert item["runs"]["a"] == item["runs"]["b"]
        assert item["delta_b_minus_a"]["0.5"]["mean"] in (0.0, None)
    validate_schema(document, SCHEMA)


# ---- the command line -------------------------------------------------------------------


def test_existing_compare_output_is_the_same_bytes_with_and_without_the_flag(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    options = ("--by", "distance,occlusion,agents,class,scene", "--json")
    plain, flagged = tmp_path / "plain.json", tmp_path / "flagged.json"
    main(_compare(root, *options, str(plain)))
    before = capsys.readouterr()
    boxes = tmp_path / "boxes.json"
    main(_compare(root, *options, str(flagged), "--box-comparison", SCENE, str(boxes)))
    after = capsys.readouterr()
    assert after.out == before.out
    assert flagged.read_bytes() == plain.read_bytes()
    assert before.err.splitlines() == [f"wrote {plain}"]
    assert after.err.splitlines() == [f"wrote {flagged}", f"wrote {boxes}"]

    again = tmp_path / "again.json"
    main(_compare(root, "--box-comparison", SCENE, str(again)))
    capsys.readouterr()
    assert again.read_bytes() == boxes.read_bytes()
    assert boxes.read_text(encoding="utf-8") == _text(root / "predictions")


def test_the_two_documents_cannot_share_one_path(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Written second, the box comparison would replace compare.json: refused up front."""
    destination = tmp_path / "out.json"
    same = f"{tmp_path}/./out.json"
    with pytest.raises(SystemExit) as caught:
        main(_compare(root, "--json", str(destination), "--box-comparison", SCENE, same))
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""  # refused before the comparison table is printed
    assert captured.err.splitlines() == [
        "--box-comparison PATH and --json name the same file, so one document would replace "
        "the other; give two different paths"
    ]
    assert not destination.exists()


@pytest.mark.parametrize(
    ("arguments", "words"),
    [
        (("det-a", "det-b", "det-b"), "--box-comparison compares exactly two runs"),
        (("det-a", "det-b"), "has no evaluation of scene 'other'"),
    ],
)
def test_the_flag_needs_two_runs_and_a_scene_both_have_evaluated(
    root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: tuple[str, ...],
    words: str,
) -> None:
    destination = tmp_path / "boxes.json"
    scene = SCENE if len(arguments) == 3 else "other"
    command = ["eval", "compare", *arguments, "--root", str(root)]
    with pytest.raises(SystemExit) as caught:
        main([*command, "--box-comparison", scene, str(destination)])
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert words in captured.err
    assert "coperceive eval run det-a" in captured.err or "drop the flag" in captured.err
    assert not destination.exists()


@pytest.mark.parametrize("scene", ["../pair", "a/b", "a\\b", "..", ".hidden", "", "cache"])
def test_a_scene_id_that_is_not_a_plain_name_is_refused_before_any_path(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], scene: str
) -> None:
    destination = tmp_path / "boxes.json"
    with pytest.raises(SystemExit) as caught:
        main(_compare(root, "--box-comparison", scene, str(destination)))
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert "scene_id" in captured.err
    assert captured.out == ""  # refused before the comparison table is printed
    assert not destination.exists()


@pytest.mark.parametrize("run_id", ["../x", "a/b", "a\\b", "..", ".", ".hidden", "", "a\nb"])
def test_a_run_id_that_is_not_a_plain_name_is_refused_before_any_path(
    root: Path, run_id: str
) -> None:
    (root / "x").mkdir()
    shutil.copy(root / "predictions" / "det-b" / "run.json", root / "x" / "run.json")
    for pair in (("det-a", run_id), (run_id, "det-a")):
        with pytest.raises(PredictionError, match="run_id"):
            build_box_comparison(root / "predictions", SCENE, *pair)


# ---- the schema, the response model and the writer --------------------------------------


def test_the_schema_the_response_model_and_the_writer_agree(root: Path) -> None:
    document = _build(root)
    assert _schema_problems(document) == []
    validate_schema(document, SCHEMA)
    assert set(document) == set(SCHEMA["required"]) == set(SCHEMA["properties"])
    assert BoxComparison.model_validate(document).model_dump() == document
    assert set(BoxComparison.model_fields) == set(SCHEMA["properties"])
    definitions = SCHEMA["$defs"]
    for name, value in (
        ("groundTruth", _fused(document)["frames"][0]["ground_truth"][0]),
        ("prediction", _fused(document)["frames"][0]["predictions"]["a"][0]),
        ("frame", _fused(document)["frames"][0]),
        ("counts", _fused(document)["totals"]),
        ("differences", _fused(document)["totals"]["differences"]),
        ("runCounts", _fused(document)["totals"]["a"]),
        ("bin", _fused(document)["breakdowns"]["distance"][0]),
        ("output", _fused(document)),
        ("run", document["runs"]["a"]),
        ("outputRef", document["outputs_only_in"]["a"][0]),
    ):
        assert set(value) == set(definitions[name]["required"]), name
        assert set(value) == set(definitions[name]["properties"]), name
        assert definitions[name]["additionalProperties"] is False, name


def test_the_schema_is_closed_and_names_every_status() -> None:
    assert SCHEMA["properties"]["format_version"] == {"type": "integer", "const": 1}
    definitions = SCHEMA["$defs"]
    assert definitions["gtStatus"]["enum"] == ["tp", "miss", "ignored", "absent"]
    assert definitions["prediction"]["properties"]["status"]["enum"] == ["tp", "fp"]
    assert definitions["groundTruth"]["properties"]["difference"]["enum"] == list(DIFFERENCES)
    assert definitions["differences"]["required"] == list(DIFFERENCES)


def _frame(document: Any) -> Any:
    return document["outputs"][0]["frames"][0]


DAMAGE: list[Callable[[Any], object]] = [
    lambda document: document.update(extra=1),
    lambda document: document.update(format_version=2),
    lambda document: document.pop("notes"),
    lambda document: document["runs"]["a"].update(records="scene"),
    lambda document: _frame(document)["ground_truth"][0].update(a="fn"),
    lambda document: _frame(document)["ground_truth"][0].pop("key"),
    lambda document: _frame(document)["predictions"]["a"][0].update(row=-1),
    lambda document: _frame(document)["predictions"]["a"][0].update(status="ignored"),
    lambda document: document["outputs"][0]["totals"]["differences"].update(both=-1),
    lambda document: document["outputs"][0]["breakdowns"].pop("occlusion"),
]


@pytest.mark.parametrize("damage", DAMAGE)
def test_a_document_that_breaks_the_format_fails_both_validators(
    root: Path, damage: Callable[[Any], object]
) -> None:
    document = _build(root)
    damage(document)
    with pytest.raises(SchemaError):
        validate_schema(document, SCHEMA)
    assert _schema_problems(document) != []


# ---- the route ----------------------------------------------------------------------------


def test_the_route_returns_the_document_and_the_api_description_covers_it(root: Path) -> None:
    client = _client(root)
    response = client.get(URL, params={"compare": "det-b"})
    assert response.status_code == 200, response.text
    assert response.json() == _build(root)
    validate_schema(response.json(), SCHEMA)
    swapped = client.get(URL.replace("det-a", "det-b"), params={"compare": "det-a"}).json()
    assert swapped["runs"]["a"]["run_id"] == "det-b"
    assert swapped["outputs"][0]["totals"]["differences"] == _differences(
        both=1, only_a=2, only_b=1, neither=1, excluded=1
    )

    api = create_app(root=root, token=None).openapi()
    path = "/api/scenes/{scene_id}/predictions/{run_id}/box-comparison"
    body = api["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]
    assert body["schema"] == {"$ref": "#/components/schemas/BoxComparison"}
    declared = api["components"]["schemas"]["BoxComparison"]
    assert set(declared["required"]) == set(SCHEMA["required"])


def test_the_route_writes_nothing(root: Path) -> None:
    def listing() -> list[tuple[str, int, int]]:
        files = sorted(path for path in root.rglob("*") if path.is_file())
        return [(str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in files]

    before = listing()
    assert _client(root).get(URL, params={"compare": "det-b"}).status_code == 200
    assert listing() == before


# The 404 answers of an id in the path that reached nothing: no route matched (the id
# decoded to more than one segment), or a plain name that is no scene and no run.
NAMES_NOTHING = [
    (404, "Not Found"),
    (404, "scene not found"),
    (404, "no run '%2e%2e' under the predictions root"),
]


@pytest.mark.parametrize(
    "bad",
    ["../x", "a/b", "a\\b", "..", ".", ".hidden", "det-b/../det-b", "%2e%2e", "..%2Fx", "a\nb", ""],
)
def test_the_route_refuses_ids_with_separators_dots_and_percent_encoding(
    root: Path, bad: str
) -> None:
    """As a query value the id arrives decoded once: it must fail the name rule (400) or
    name no run (404), and never reach a file outside the predictions root."""
    (root / "x").mkdir()
    (root / "x" / "run.json").write_text("{}", encoding="utf-8")
    client = _client(root)
    response = client.get(URL, params={"compare": bad})
    expected = 404 if bad == "%2e%2e" else 400
    assert response.status_code == expected, (bad, response.text)
    # In the path, percent-encoded once and twice (a server decodes a path once, the test
    # client twice). An id that holds a slash once decoded is more than one path segment,
    # so no route matches it. Any other id reaches the handler, which refuses it by the
    # name rule (400) or, when it is a plain name, finds nothing under it. A folder that
    # was reached answers "has no predictions for scene", which is none of these.
    for encoded in (bad.replace("%", "%25"), bad):
        if encoded in ("", ".", ".."):
            continue  # the HTTP client itself removes these path segments
        quoted = encoded.replace("/", "%2F").replace("\\", "%5C").replace("\n", "%0A")
        for url in (
            f"/api/scenes/{SCENE}/predictions/{quoted}/box-comparison",
            f"/api/scenes/{quoted}/predictions/det-a/box-comparison",
        ):
            answer = client.get(url, params={"compare": "det-b"})
            reply = (answer.status_code, answer.json()["detail"])
            if "/" in bad:
                assert reply == (404, "Not Found"), (url, reply)
            else:
                assert reply[0] == 400 or reply in NAMES_NOTHING, (url, reply)


@pytest.mark.parametrize(
    ("sent", "status", "as_run", "as_scene"),
    [
        ("..%2Fx", 404, "Not Found", "Not Found"),
        ("det-b%2F..%2Fdet-b", 404, "Not Found", "Not Found"),
        ("..%252Fx", 400, "run_id '..%2Fx' is not a directory name", "bad scene id"),
        ("a%252Fb", 404, "no run 'a%2Fb' under the predictions root", "scene not found"),
        ("..", 400, "run_id '..' is not a directory name", "bad scene id"),
        ("%2e%2e", 400, "run_id '..' is not a directory name", "bad scene id"),
    ],
)
def test_a_server_that_unquotes_the_path_once_gives_one_answer_per_encoded_id(
    root: Path, sent: str, status: int, as_run: str, as_scene: str
) -> None:
    """``%2F`` is a slash once the path is unquoted, so no route has that shape. ``%252F``
    stays a literal ``%2F`` inside one segment: the id fails the name rule or names nothing.
    A dot segment, plain or encoded, reaches the handler as the id ``..`` and is refused."""
    (root / "x").mkdir()
    (root / "x" / "run.json").write_text("{}", encoding="utf-8")
    run_url = f"/api/scenes/{SCENE}/predictions/{sent}/box-comparison"
    scene_url = f"/api/scenes/{sent}/predictions/det-a/box-comparison"
    assert _served(root, run_url) == (status, as_run)
    assert _served(root, scene_url) == (status, as_scene)


def test_the_route_answers_400_for_nul_and_overlong_ids_and_404_for_what_is_missing(
    root: Path,
) -> None:
    client = _client(root)
    for bad in ("a\x00b", "a" * 300):
        assert client.get(URL, params={"compare": bad}).status_code == 400, bad[:8]
        quoted = bad.replace("\x00", "%00")
        url = f"/api/scenes/{SCENE}/predictions/{quoted}/box-comparison"
        assert client.get(url, params={"compare": "det-b"}).status_code == 400, bad[:8]
    missing = client.get(URL, params={"compare": "no-such-run"})
    assert missing.status_code == 404
    assert "no-such-run" in missing.json()["detail"]
    assert client.get(URL).status_code == 422  # the second run is required
    other = "/api/scenes/other/predictions/det-a/box-comparison"
    assert client.get(other, params={"compare": "det-b"}).status_code == 404

    (root / "predictions" / "det-b" / SCENE / "metrics.json").unlink()
    unevaluated = client.get(URL, params={"compare": "det-b"})
    assert unevaluated.status_code == 404
    assert "coperceive eval run det-b" in unevaluated.json()["detail"]


def test_an_outcomes_link_that_leaves_the_run_folder_is_refused(root: Path, tmp_path: Path) -> None:
    """outcomes.json is resolved under the scene's result folder before it is opened."""
    outside = tmp_path / "outside.json"
    stored = root / "predictions" / "det-b" / SCENE / "outcomes.json"
    outside.write_bytes(stored.read_bytes())
    stored.unlink()
    stored.symlink_to(outside)
    response = _client(root).get(URL, params={"compare": "det-b"})
    assert response.status_code == 400
    assert "'outcomes.json' leaves" in response.json()["detail"]
    assert outside.name not in response.json()["detail"]
    with pytest.raises(EvaluationError, match="leaves"):
        build_box_comparison(root / "predictions", SCENE, "det-a", "det-b")


# ---- the route's cache ----------------------------------------------------------------


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, str]]]:
    """Every build the route asks for, as (run a, run b), with an empty cache to start."""
    calls: list[tuple[str, str]] = []

    def counted(predictions: Path, scene_id: str, a: str, b: str) -> dict[str, object]:
        calls.append((a, b))
        return build_box_comparison(predictions, scene_id, a, b)

    evalview.clear_cache()
    monkeypatch.setattr(evalview, "build_box_comparison", counted)
    yield calls
    evalview.clear_cache()


def test_the_route_builds_a_pair_once_while_its_files_are_unchanged(
    root: Path, builds: list[tuple[str, str]]
) -> None:
    client = _client(root)
    first = client.get(URL, params={"compare": "det-b"})
    second = client.get(URL, params={"compare": "det-b"})
    assert first.status_code == second.status_code == 200
    assert first.content == second.content
    assert second.json() == _build(root)
    assert builds == [("det-a", "det-b")]
    key = ((root / "predictions").resolve(), SCENE, "det-a", "det-b")
    assert evalview.comparison_keys() == (key,)


@pytest.mark.parametrize("change", ["evaluate b again", "evaluate a again", "another scene"])
def test_a_changed_file_of_either_run_builds_the_pair_again(
    root: Path, builds: list[tuple[str, str]], capsys: pytest.CaptureFixture[str], change: str
) -> None:
    """Scoring either run again rewrites its scene files; a scene folder that gains a
    metrics.json changes the count of a run that stopped early. Each builds anew, and the
    body is the document of the files as they are now."""
    client = _client(root)
    before = client.get(URL, params={"compare": "det-b"}).json()
    if change == "evaluate b again":
        _evaluate(root, "det-b", "max_range_m: 30\n")
    elif change == "evaluate a again":
        _evaluate(root, "det-a", "max_range_m: 30\n")
    else:
        extra = root / "predictions" / "det-a" / "elsewhere"
        extra.mkdir()
        (extra / "metrics.json").write_text("{}\n", encoding="utf-8")
    capsys.readouterr()
    after = client.get(URL, params={"compare": "det-b"})
    assert after.status_code == 200, after.text
    assert builds == [("det-a", "det-b")] * 2
    assert after.json() == _build(root)
    if change != "another scene":
        assert after.json() != before


def test_a_link_planted_after_a_cached_answer_is_still_refused(
    root: Path, tmp_path: Path, builds: list[tuple[str, str]]
) -> None:
    client = _client(root)
    assert client.get(URL, params={"compare": "det-b"}).status_code == 200
    stored = root / "predictions" / "det-b" / SCENE / "outcomes.json"
    outside = tmp_path / "outside.json"
    outside.write_bytes(stored.read_bytes())
    stored.unlink()
    stored.symlink_to(outside)
    response = client.get(URL, params={"compare": "det-b"})
    assert response.status_code == 400
    assert "'outcomes.json' leaves" in response.json()["detail"]
    assert builds == [("det-a", "det-b")]


def test_the_cache_keeps_the_latest_pairs_and_each_order_and_root_is_its_own_document(
    root: Path, builds: list[tuple[str, str]]
) -> None:
    pairs = [("det-a", "det-b"), ("det-b", "det-a"), ("det-a", "det-a"), ("det-b", "det-b")]
    client = _client(root)
    for a, b in pairs:
        url = URL.replace("det-a", a)
        assert client.get(url, params={"compare": b}).json()["runs"]["a"]["run_id"] == a
    # A copy of the same runs under another predictions root is another entry.
    other = root.parent / "other-predictions"
    shutil.copytree(root / "predictions", other)
    evalview.box_comparison(other, SCENE, "det-a", "det-b")
    assert len(pairs) == evalview.COMPARISON_CACHE_LIMIT
    held = [(path.name, a, b) for path, _scene, a, b in evalview.comparison_keys()]
    assert held == [("predictions", a, b) for a, b in pairs[1:]] + [
        ("other-predictions", "det-a", "det-b")
    ]
    assert client.get(URL, params={"compare": "det-b"}).status_code == 200
    assert builds == [*pairs, ("det-a", "det-b"), ("det-a", "det-b")]
