# SPDX-License-Identifier: Apache-2.0
"""What each agent sends per sample: the measurement module and its route.

The scene is synthetic and every number in it is made up. The expected sizes are computed
here independently of the module: raw points from the point index read with pyarrow, boxes
from ``struct.pack`` with the record layout written out below.
"""

from __future__ import annotations

import math
import struct
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from coperceive.app.payload_models import PayloadSizes
from coperceive.app.server import create_app
from coperceive.bundle import BundleExportRequest, export_bundle, open_bundle
from coperceive.demo import create
from coperceive.diagnostics import shared_objects
from coperceive.evaluation.predictions import PredictionBox, RunMeta, write_run
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.models.transmitted import FrameSizes, SceneSizes, TransmittedStore
from coperceive.payload_sizes import (
    NO_ANNOTATIONS,
    NO_POINT_INDEX,
    NO_RUN,
    NO_SWEEPS,
    NOT_ANSWERED,
    NOT_COVERED,
    NOT_IN_RUN,
    NOT_RECORDED,
    RECEIVER,
    BoxValues,
    PayloadError,
    measure_payloads,
    serialise_boxes,
)
from coperceive.remote_view.client import StreamClient
from coperceive.remote_view.scenes import DiskCache, RemoteScenes
from coperceive.se3 import SE3
from coperceive.store import read_scene, write_scene
from fastapi.testclient import TestClient

from tests.budget_fixture import edit_run

SCENE = "payload-000"
TIMES = [0, 100_000, 200_000]
RECORD = "<11fH"  # written out here, not imported: the test's own statement of the layout
TURN = SE3(0.9238795325112867, 0.0, 0.0, 0.3826834323650898, 0.0, 0.0, 0.0)  # 45 deg yaw


def _pose(time_us: int, x: float) -> StampedPose:
    return StampedPose(time_us, SE3.identity().translation(x, 0.0, 0.0))


def _cloud(agent: str, sensor: str, time_us: int, count: int) -> PointCloud:
    values = [float(item) for item in range(count * 4)]
    return PointCloud(agent, sensor, time_us, count, struct.pack(f"<{count * 4}f", *values))


def _box(agent: str, time_us: int, category: str, x: float) -> Annotation:
    return Annotation(agent, time_us, None, category, (x, 1.5, 0.75), (4.5, 1.9, 1.6), TURN, None)


ANNOTATIONS = (
    _box("car-a", 0, "car", 8.0),
    _box("car-a", 0, "pedestrian", 3.0),
    _box("car-a", 100_000, "car", 9.0),
    _box("rsu-b", 0, "truck", 20.0),
)


def _scene() -> Scene:
    """car-a: poses at every sample, two lidars. rsu-b: no pose at the last sample, one
    lidar, one sweep at a time that is not a sample. drone-c: no lidar and no boxes."""
    agents = (
        Agent("car-a", AgentType.VEHICLE, tuple(_pose(t, t / 1e5) for t in TIMES)),
        Agent("rsu-b", AgentType.INFRASTRUCTURE, (_pose(0, 50.0), _pose(100_000, 50.0))),
        Agent("drone-c", AgentType.UAV, (_pose(0, 5.0), _pose(200_000, 6.0))),
    )
    sensors = (
        Sensor("top", "car-a", Modality.LIDAR, SE3.identity()),
        Sensor("rear", "car-a", Modality.LIDAR, SE3.identity()),
        Sensor("mast", "rsu-b", Modality.LIDAR, SE3.identity()),
    )
    clouds = (
        _cloud("car-a", "top", 0, 3),
        _cloud("car-a", "rear", 0, 2),
        _cloud("car-a", "top", 100_000, 4),
        _cloud("rsu-b", "mast", 0, 1),
        _cloud("rsu-b", "mast", 150_000, 5),  # no agent has a pose then: never a sample
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=SCENE,
        world_frame="ENU",
        clock=Clock("us", "synthetic payload fixture"),
        agents=agents,
        sensors=sensors,
        annotations=ANNOTATIONS,
        objects=shared_objects(ANNOTATIONS),
        point_clouds=clouds,
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    scenes = tmp_path / "scenes"
    write_scene(_scene(), scenes / SCENE)
    (scenes / SCENE / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    return scenes


def _prediction(
    agent: str, source: str, time_us: int, category: str, score: float
) -> PredictionBox:
    return PredictionBox(
        scene_id=SCENE,
        agent_id=agent,
        source=source,
        time_us=time_us,
        category=category,
        score=score,
        track_id=None,
        center=(7.0, -1.0, 0.8),
        size_lwh=(4.0, 2.0, 1.5),
        box_from_rpy=TURN,
        frame=BoxFrame.BODY,
    )


PREDICTIONS = (
    _prediction("car-a", "single", 0, "car", 0.9),
    _prediction("car-a", "single", 0, "bicycle", 0.4),  # a class run.json does not list
    _prediction("car-a", "fused", 0, "car", 0.8),
    _prediction("car-a", "fused", 0, "car", 0.7),
    _prediction("car-a", "fused", 100_000, "car", 0.6),
    _prediction("rsu-b", "fused", 0, "truck", 0.5),  # rsu-b has no single output
)


def _run(tmp_path: Path) -> Path:
    predictions = tmp_path / "predictions"
    meta = RunMeta(
        run_id="det",
        model="fixture",
        score_note="made up",
        categories=("car", "truck"),
        sources=(("single", "own sensors"), ("fused", "after receiving")),
        created_utc="2026-12-22T00:00:00Z",
    )
    write_run(predictions, "det", meta, PREDICTIONS)
    return predictions


def _index_bytes(scene_dir: Path) -> dict[tuple[str, int], int]:
    """The nbytes of point_index.parquet summed per (agent, time), read directly."""
    totals: dict[tuple[str, int], int] = {}
    for row in pq.read_table(scene_dir / "point_index.parquet").to_pylist():
        key = (str(row["agent_id"]), int(row["time_us"]))
        totals[key] = totals.get(key, 0) + int(row["nbytes"])
    return totals


def _packed(rows: list[tuple[tuple[float, ...], float, int]]) -> int:
    packed = [struct.pack(RECORD, *geometry, score, cls) for geometry, score, cls in rows]
    return len(b"".join(packed))


def _geometry(
    center: tuple[float, float, float], size: tuple[float, float, float], q: SE3
) -> tuple[float, ...]:
    return (*center, *size, q.qw, q.qx, q.qy, q.qz)


def _agent(body: dict[str, Any], agent_id: str) -> dict[str, Any]:
    return next(row for row in body["agents"] if row["agent_id"] == agent_id)


def test_raw_points_are_the_point_index_bytes_of_each_agent_at_each_sample(root: Path) -> None:
    body: dict[str, Any] = measure_payloads(root / SCENE, SCENE)
    assert body["times_us"] == TIMES
    stored = _index_bytes(root / SCENE)
    for agent_id in ("car-a", "rsu-b", "drone-c"):
        column = _agent(body, agent_id)["raw_points"]
        assert column["bytes"] == [stored.get((agent_id, t)) for t in TIMES], agent_id
    car = _agent(body, "car-a")["raw_points"]
    assert car == {
        "note": None,
        "bytes": [80, 64, None],
        "points": [5, 4, None],
        "sweeps": [2, 1, None],
    }
    rsu = _agent(body, "rsu-b")["raw_points"]
    assert rsu["bytes"] == [16, None, None]  # the sweep at 150 000 us is at no sample
    assert _agent(body, "drone-c")["raw_points"] == {
        "note": NO_SWEEPS,
        "bytes": [None, None, None],
        "points": [None, None, None],
        "sweeps": [None, None, None],
    }


def test_annotation_boxes_are_the_length_of_the_stated_record(root: Path) -> None:
    body: dict[str, Any] = measure_payloads(root / SCENE, SCENE)
    assert body["boxes_from"] == {"kind": "annotations", "run_id": None, "source": None}
    assert body["serialisations"]["boxes"]["bytes_per_item"] == struct.calcsize(RECORD) == 46
    classes = sorted({"car", "pedestrian", "truck"})
    expected: dict[tuple[str, int], int] = {}
    for agent_id, time_us in {(ann.agent_id, ann.time_us) for ann in ANNOTATIONS}:
        rows = [
            (
                _geometry(ann.center, ann.size_lwh, ann.box_from_rpy),
                math.nan,
                classes.index(ann.category),
            )
            for ann in ANNOTATIONS
            if (ann.agent_id, ann.time_us) == (agent_id, time_us)
        ]
        expected[(agent_id, time_us)] = _packed(rows)
    car = _agent(body, "car-a")["boxes"]
    # No agent has an annotation at 200 000 us: car-a's pose there is not a measured zero.
    assert car == {
        "note": None,
        "bytes": [expected[("car-a", 0)], expected[("car-a", 100_000)], None],
        "boxes": [2, 1, None],
        "missing": [None, None, NOT_COVERED],
    }
    rsu = _agent(body, "rsu-b")["boxes"]
    # At 100 000 us car-a is annotated, so rsu-b's pose without a box is 0 bytes.
    assert rsu == {
        "note": None,
        "bytes": [expected[("rsu-b", 0)], 0, None],
        "boxes": [1, 0, None],
        "missing": [None, None, NOT_RECORDED],
    }
    drone = _agent(body, "drone-c")["boxes"]
    assert drone == {
        "note": NO_ANNOTATIONS,
        "bytes": [None] * 3,
        "boxes": [None] * 3,
        "missing": [None] * 3,
    }


def test_run_boxes_count_the_single_output_only(root: Path, tmp_path: Path) -> None:
    predictions = _run(tmp_path)
    body: dict[str, Any] = measure_payloads(
        root / SCENE, SCENE, predictions_root=predictions, run_id="det"
    )
    assert body["boxes_from"] == {"kind": "run", "run_id": "det", "source": "single"}
    classes = sorted({"car", "truck", "bicycle"})  # run.json categories and the classes seen
    rows = [
        (_geometry(box.center, box.size_lwh, TURN), box.score, classes.index(box.category))
        for box in PREDICTIONS
        if box.source == "single"
    ]
    car = _agent(body, "car-a")["boxes"]
    # 100 000 us has a fused row only, which says nothing about what an agent sent.
    assert car == {
        "note": None,
        "bytes": [_packed(rows), None, None],
        "boxes": [2, None, None],
        "missing": [None, NOT_COVERED, NOT_COVERED],
    }
    rsu = _agent(body, "rsu-b")["boxes"]
    assert rsu["bytes"] == [None, None, None] and rsu["boxes"] == [None, None, None]
    assert "has no single boxes for this agent" in rsu["note"]
    # The raw points do not depend on where the boxes come from.
    plain: dict[str, Any] = measure_payloads(root / SCENE, SCENE)
    assert [row["raw_points"] for row in body["agents"]] == [
        row["raw_points"] for row in plain["agents"]
    ]


def test_an_imported_run_with_some_samples_is_missing_at_the_others(
    root: Path, tmp_path: Path
) -> None:
    """A run imported for the first sample only (``predictions import`` takes any subset of
    frames): the later samples are not 0 bytes, they were never looked at."""
    predictions = tmp_path / "predictions"
    meta = RunMeta(
        run_id="keyframes",
        model="fixture",
        score_note="made up",
        categories=("car",),
        sources=(("single", "own sensors"),),
        created_utc="2026-12-22T00:00:00Z",
    )
    first = tuple(
        _prediction(agent, "single", 0, "car", 0.5) for agent in ("car-a", "rsu-b", "car-a")
    )
    write_run(predictions, "keyframes", meta, first)
    body: dict[str, Any] = measure_payloads(
        root / SCENE, SCENE, predictions_root=predictions, run_id="keyframes"
    )
    one = struct.calcsize(RECORD)
    assert _agent(body, "car-a")["boxes"] == {
        "note": None,
        "bytes": [2 * one, None, None],
        "boxes": [2, None, None],
        "missing": [None, NOT_COVERED, NOT_COVERED],
    }
    assert _agent(body, "rsu-b")["boxes"]["missing"] == [None, NOT_COVERED, NOT_RECORDED]


def test_an_imported_run_with_fused_rows_everywhere_counts_only_its_single_samples(
    root: Path, tmp_path: Path
) -> None:
    """An imported run with fused rows at every sample and single rows at keyframes only
    (0 and 200 000 us): between the keyframes the per-agent boxes are missing, not 0, even
    though the run has fused rows there. At a keyframe an agent with a pose and no single box
    of its own, while another agent has one, is a measured 0."""
    predictions = tmp_path / "predictions"
    meta = RunMeta(
        run_id="keyframes-fused",
        model="fixture",
        score_note="made up",
        categories=("car",),
        sources=(("single", "own sensors"), ("fused", "after receiving")),
        created_utc="2026-12-22T00:00:00Z",
    )
    rows = [_prediction("car-a", "fused", t, "car", 0.7) for t in TIMES]
    rows += [_prediction("rsu-b", "fused", t, "car", 0.7) for t in (0, 100_000)]
    rows += [
        _prediction("car-a", "single", 0, "car", 0.6),
        _prediction("car-a", "single", 200_000, "car", 0.6),
        _prediction("drone-c", "single", 0, "car", 0.6),
    ]
    write_run(predictions, "keyframes-fused", meta, rows)
    body: dict[str, Any] = measure_payloads(
        root / SCENE, SCENE, predictions_root=predictions, run_id="keyframes-fused"
    )
    one = struct.calcsize(RECORD)
    assert _agent(body, "car-a")["boxes"] == {
        "note": None,
        "bytes": [one, None, one],
        "boxes": [1, None, 1],
        "missing": [None, NOT_COVERED, None],
    }
    assert _agent(body, "drone-c")["boxes"] == {
        "note": None,
        "bytes": [one, None, 0],
        "boxes": [1, None, 0],
        "missing": [None, NOT_RECORDED, None],
    }
    rsu = _agent(body, "rsu-b")["boxes"]  # fused rows only: not measured
    assert rsu["bytes"] == [None] * 3 and "has no single boxes for this agent" in rsu["note"]


def test_a_run_that_finished_the_scene_is_still_missing_where_it_has_no_single_row(
    root: Path, tmp_path: Path
) -> None:
    """A run whose provenance lists the scene as completed counts a sample only where it has
    a single row of some agent: the record that it finished is not per-agent output."""
    predictions = tmp_path / "predictions"
    meta = RunMeta(
        run_id="finished",
        model="fixture",
        score_note="made up",
        categories=("car",),
        sources=(("single", "own sensors"),),
        created_utc="2026-12-22T00:00:00Z",
        provenance={"status": "complete", "completed_scenes": [SCENE]},
    )
    write_run(predictions, "finished", meta, (_prediction("car-a", "single", 0, "car", 0.5),))
    body: dict[str, Any] = measure_payloads(
        root / SCENE, SCENE, predictions_root=predictions, run_id="finished"
    )
    assert _agent(body, "car-a")["boxes"] == {
        "note": None,
        "bytes": [struct.calcsize(RECORD), None, None],
        "boxes": [1, None, None],
        "missing": [None, NOT_COVERED, NOT_COVERED],
    }
    other = replace(meta, provenance={"status": "complete", "completed_scenes": ["another"]})
    write_run(predictions, "finished", other, (), force=True)  # run.json only
    listed: dict[str, Any] = measure_payloads(
        root / SCENE, SCENE, predictions_root=predictions, run_id="finished"
    )
    assert _agent(listed, "car-a")["boxes"]["missing"] == [None, NOT_COVERED, NOT_COVERED]


def test_a_scene_without_a_point_index_or_without_boxes_is_missing_not_zero(root: Path) -> None:
    (root / SCENE / "point_index.parquet").unlink()
    (root / SCENE / "points.bin").unlink()
    no_index: dict[str, Any] = measure_payloads(root / SCENE, SCENE)
    for row in no_index["agents"]:
        assert row["raw_points"]["note"] == NO_POINT_INDEX
        assert row["raw_points"]["bytes"] == [None, None, None]
    bare = Scene(
        schema_version=SCHEMA_VERSION,
        scene_id="bare",
        world_frame="ENU",
        clock=Clock("us", "no boxes"),
        agents=(Agent("car-a", AgentType.VEHICLE, (_pose(0, 0.0),)),),
        sensors=(),
        annotations=(),
        objects=(),
    )
    write_scene(bare, root / "bare")
    body: dict[str, Any] = measure_payloads(root / "bare", "bare")
    boxes = _agent(body, "car-a")["boxes"]
    assert boxes == {"note": NO_ANNOTATIONS, "bytes": [None], "boxes": [None], "missing": [None]}
    assert _agent(body, "car-a")["raw_points"]["note"] == NO_SWEEPS


def test_a_damaged_point_index_is_refused(root: Path) -> None:
    path = root / SCENE / "point_index.parquet"
    table = pq.read_table(path).to_pylist()
    table[0]["nbytes"] = 17
    pq.write_table(pa.Table.from_pylist(table), path)
    with pytest.raises(PayloadError, match="row 0 has nbytes 17") as caught:
        measure_payloads(root / SCENE, SCENE)
    assert caught.value.status == 422
    # A row without a time, or with a negative count, is damaged too: never time 0 or a size.
    for key, value in (("time_us", None), ("count", -1)):
        rows = [dict(row) for row in table]
        rows[0]["nbytes"] = int(rows[0]["count"]) * 16
        rows[0][key] = value
        if key == "count":
            rows[0]["nbytes"] = -16
        pq.write_table(pa.Table.from_pylist(rows), path)
        with pytest.raises(PayloadError, match="row 0 has no agent, no time") as caught:
            measure_payloads(root / SCENE, SCENE)
        assert caught.value.status == 422


def _sent(tmp_path: Path, *frames: FrameSizes, scene: str = SCENE, **more: object) -> Path:
    """The run ``det`` with transmitted sizes, stored and listed as ``model run`` does."""
    predictions = _run(tmp_path)
    store = TransmittedStore(predictions / "det", None)
    store.put(SceneSizes(scene, 8, ("fused", "head"), frames))
    edit_run(tmp_path, "det", transmitted_features=store.provenance(), **more)
    return predictions


def _of_run(root: Path, predictions: Path) -> dict[str, Any]:
    return measure_payloads(root / SCENE, SCENE, predictions_root=predictions, run_id="det")


def test_features_are_the_sizes_the_run_transmitted(root: Path, tmp_path: Path) -> None:
    predictions = _sent(
        tmp_path,
        FrameSizes(0, "car-a", {"rsu-b": 500}),
        FrameSizes(100_000, "car-a", {"rsu-b": 700}),
    )
    body = _of_run(root, predictions)
    assert body["features_from"] == {"run_id": "det", "bits": 8, "layers": ["fused", "head"]}
    assert _agent(body, "rsu-b")["features"] == {
        "note": None,
        "bytes": [500, 700, None],
        "missing": [None, None, NOT_RECORDED],
    }
    # drone-c is there at 0 us and the measured frame does not name it: it sent nothing. At
    # 200 000 us the run has no frame, which is not 0.
    assert _agent(body, "drone-c")["features"] == {
        "note": None,
        "bytes": [0, None, None],
        "missing": [None, NOT_RECORDED, NOT_ANSWERED],
    }
    # The receiver sent nothing: no value, never 0, and a code of its own at each measured
    # sample instead of a note that the agent is not measured.
    assert _agent(body, "car-a")["features"] == {
        "note": None,
        "bytes": [None] * 3,
        "missing": [RECEIVER, RECEIVER, NOT_ANSWERED],
    }
    assert PayloadSizes.model_validate(body).model_dump() == body
    answer = _client(root, predictions).get(URL, params={"run_id": "det"})
    assert answer.status_code == 200 and answer.json() == body


def test_a_receiver_that_changes_is_missing_only_where_it_receives(
    root: Path, tmp_path: Path
) -> None:
    predictions = _sent(
        tmp_path,
        FrameSizes(0, "car-a", {"rsu-b": 500}),
        FrameSizes(100_000, "rsu-b", {"car-a": 600}),
        agents=["car-a", "rsu-b"],
    )
    body = _of_run(root, predictions)
    assert _agent(body, "car-a")["features"] == {
        "note": None,
        "bytes": [None, 600, None],
        "missing": [RECEIVER, None, NOT_ANSWERED],
    }
    assert _agent(body, "rsu-b")["features"]["missing"] == [None, RECEIVER, NOT_RECORDED]
    assert _agent(body, "drone-c")["features"]["note"] == NOT_IN_RUN


def test_without_usable_sizes_features_say_why_and_the_rest_is_measured(
    root: Path, tmp_path: Path
) -> None:
    def notes(body: dict[str, Any]) -> str:
        found = {row["features"]["note"] for row in body["agents"]}
        assert len(found) == 1 and body["features_from"] is None
        for row in body["agents"]:
            assert row["features"]["bytes"] == [None] * 3
        assert _agent(body, "car-a")["raw_points"]["bytes"] == [80, 64, None]
        assert _agent(body, "car-a")["boxes"]["bytes"][0] == 2 * struct.calcsize(RECORD)
        return found.pop()

    assert notes(measure_payloads(root / SCENE, SCENE)) == NO_RUN
    frame = FrameSizes(0, "car-a", {"rsu-b": 500})
    plain = _run(tmp_path / "plain")
    assert notes(_of_run(root, plain)).startswith("Run det has no transmitted sizes.")
    other = _sent(tmp_path / "other", frame, scene="another")
    assert "for other scenes and none for this one" in notes(_of_run(root, other))
    # The bytes of an agent that the scene no longer has would drop out of the total unseen.
    again = _sent(tmp_path / "again", FrameSizes(0, "car-a", {"rsu-b": 500, "van-z": 300}))
    assert "name agent van-z, which this scene does not have" in notes(_of_run(root, again))
    predictions = _sent(tmp_path / "bound", frame)
    path = predictions / "det" / SCENE / "transmitted.json"
    stored = path.read_text(encoding="utf-8")
    path.write_text(stored.replace("500", "501"), encoding="utf-8")
    assert "is not the file run.json lists" in notes(_of_run(root, predictions))
    path.unlink()
    missing = notes(_of_run(root, predictions))
    assert "transmitted.json is missing" in missing
    # A run copied from a cluster needs a new copy, not a new GPU run: that step comes first.
    assert missing.index("choose Open predictions for its job again") < missing.index("--force")


def test_serialise_boxes_packs_one_record_per_box() -> None:
    boxes = [BoxValues("van", None, tuple(float(i) for i in range(10)))] * 3
    blob = serialise_boxes(boxes, ["car", "van"])
    assert len(blob) == 3 * 46
    values = struct.unpack(RECORD, blob[:46])
    assert values[:10] == tuple(float(i) for i in range(10))
    assert math.isnan(values[10]) and values[11] == 1
    with pytest.raises(PayloadError, match="does not fit"):
        serialise_boxes([BoxValues("car", 1.0, (1e300,) * 10)], ["car"])


def _client(root: Path, predictions: Path | None = None, token: str | None = None) -> Any:
    # Any on purpose: without httpx's types the client's methods are unknown to the type
    # checker, and the tests below only read status and JSON.
    return TestClient(create_app(root=root, token=token, predictions=predictions))


URL = f"/api/scenes/{SCENE}/payload-sizes"


def test_the_route_returns_the_measurement_and_declares_its_model(
    root: Path, tmp_path: Path
) -> None:
    predictions = _run(tmp_path)
    client = _client(root, predictions)
    response = client.get(URL)
    assert response.status_code == 200, response.text
    assert response.json() == measure_payloads(root / SCENE, SCENE)
    with_run = client.get(URL, params={"run_id": "det"})
    assert with_run.status_code == 200, with_run.text
    expected = measure_payloads(root / SCENE, SCENE, predictions_root=predictions, run_id="det")
    assert with_run.json() == expected
    assert PayloadSizes.model_validate(expected).model_dump() == expected

    api = create_app(root=root, token=None).openapi()
    content = api["paths"]["/api/scenes/{scene_id}/payload-sizes"]["get"]["responses"]["200"]
    assert content["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PayloadSizes"
    }


def test_the_route_is_behind_the_token(root: Path) -> None:
    client = _client(root, token="secret")
    assert client.get(URL).status_code == 401
    answer = client.get(URL, headers={"Authorization": "Bearer secret"})
    assert answer.status_code == 200, answer.text


def test_the_route_needs_only_the_tables_and_writes_nothing(root: Path) -> None:
    (root / SCENE / "points.bin").unlink()  # the point index alone is enough

    def listing() -> list[tuple[str, int, int]]:
        files = sorted(path for path in root.rglob("*") if path.is_file())
        return [(str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in files]

    before = listing()
    response = _client(root).get(URL)
    assert response.status_code == 200, response.text
    assert _agent(response.json(), "car-a")["raw_points"]["bytes"] == [80, 64, None]
    assert listing() == before


@pytest.mark.parametrize(
    ("scene_id", "run_id", "status"),
    [
        (SCENE, "..", 400),
        (SCENE, ".hidden", 400),
        (SCENE, "a\\b", 400),
        (SCENE, "", 400),
        (SCENE, "line\nbreak", 400),
        ("cache", "det", 400),  # a reserved name under a run directory
        ("a%5Cb", None, 400),  # a backslash once the path is unquoted
        (SCENE, "a\x00b", 400),
        (f"{SCENE}.partial", None, 400),
        ("no-such-scene", None, 404),
        (SCENE, "no-such-run", 404),
    ],
)
def test_the_route_refuses_bad_ids_before_building_a_path(
    root: Path, tmp_path: Path, scene_id: str, run_id: str | None, status: int
) -> None:
    client = _client(root, _run(tmp_path))
    params = {} if run_id is None else {"run_id": run_id}
    response = client.get(f"/api/scenes/{scene_id}/payload-sizes", params=params)
    assert response.status_code == status, response.text


def test_a_run_without_a_predictions_root_or_without_this_scene_is_404(
    root: Path, tmp_path: Path
) -> None:
    response = _client(root).get(URL, params={"run_id": "det"})
    assert response.status_code == 404
    assert response.json()["detail"] == "no predictions root"
    predictions = _run(tmp_path)
    other = root / "other"
    write_scene(replace(_scene(), scene_id="other"), other)
    (other / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    missing = _client(root, predictions).get(
        "/api/scenes/other/payload-sizes", params={"run_id": "det"}
    )
    assert missing.status_code == 404
    assert "has no predictions for scene 'other'" in missing.json()["detail"]


def test_a_cluster_scene_is_measured_from_the_point_index_of_its_mirror(
    root: Path, tmp_path: Path
) -> None:
    """Viewing a cluster scene over SSH: the route reads the tables the local mirror holds.
    The streamer runs here as a local process, as in tests/test_remote_view.py."""
    pending = root / "pending"  # being prepared: a manifest, no COMPLETE.json yet
    pending.mkdir()
    manifest = (root / SCENE / "manifest.json").read_text(encoding="utf-8")
    (pending / "manifest.json").write_text(manifest, encoding="utf-8")
    argv = [sys.executable, "-m", "coperceive", "dataset", "stream", "--root", str(root)]
    stream = StreamClient(argv, timeout_s=30)
    mirror = tmp_path / "mirror"
    remote = RemoteScenes(stream, mirror, DiskCache(tmp_path / "disk-cache", 64 * 1024**2))
    try:
        client: Any = TestClient(create_app(root=mirror, token=None, remote=remote))
        answer = client.get(URL)
        assert answer.status_code == 200, answer.text
        stored = _index_bytes(root / SCENE)
        for row in answer.json()["agents"]:
            assert row["raw_points"]["bytes"] == [stored.get((row["agent_id"], t)) for t in TIMES]
        assert (mirror / SCENE / "point_index.parquet").is_file()
        assert not (mirror / SCENE / "points.bin").exists()  # the sweeps were never fetched
        assert answer.json() == measure_payloads(root / SCENE, SCENE)
        assert client.get("/api/scenes/a..b/payload-sizes").status_code == 400
        assert client.get("/api/scenes/pending/payload-sizes").status_code == 404
        assert client.get("/api/scenes/no-such-scene/payload-sizes").status_code == 404
    finally:
        stream.close()


def test_a_local_copy_bundle_counts_the_sweeps_of_the_recipients_own_scene(
    tmp_path: Path,
) -> None:
    """A result bundle without sensor data, opened against the recipient's own copy of the
    scene: the samples and boxes are the bundle's, the raw points that copy's point index."""
    demo = create(tmp_path / "demo", seed=0).root
    shared = export_bundle(
        BundleExportRequest(
            run_id="demo",
            scenes_root=demo / "scenes",
            predictions_root=demo / "predictions",
            out=tmp_path / "shared.cpbundle",
            dataset_id="demo",
            include_sensor_data=False,
            created_utc="2026-01-01T00:00:00Z",
        )
    )
    opened = open_bundle(shared, data_root=tmp_path / "data", library_roots=[demo / "scenes"])
    scene_id = "demo-junction"
    served = opened.scenes_root / scene_id
    assert not (served / "point_index.parquet").exists()  # the bundle carries no sweeps
    app = create_app(
        root=opened.scenes_root,
        predictions=opened.predictions_root,
        bundle_info=opened.report_path,
        token=None,
    )
    client: Any = TestClient(app)
    answer = client.get(f"/api/scenes/{scene_id}/payload-sizes")
    assert answer.status_code == 200, answer.text
    body: dict[str, Any] = answer.json()
    bundled = read_scene(served, points=False)
    times = sorted({pose.time_us for agent in bundled.agents for pose in agent.poses})
    assert body["times_us"] == times
    assert body["boxes_from"]["kind"] == "annotations"
    local = _index_bytes(demo / "scenes" / scene_id)
    boxes = Counter((ann.agent_id, ann.time_us) for ann in bundled.annotations)
    one = struct.calcsize(RECORD)
    measured = 0
    for agent in bundled.agents:
        row = _agent(body, agent.agent_id)
        wanted = [local.get((agent.agent_id, t)) for t in times]
        assert row["raw_points"]["bytes"] == wanted, agent.agent_id
        measured += sum(value is not None for value in wanted)
        for time_us, size in zip(times, row["boxes"]["bytes"], strict=True):
            if (agent.agent_id, time_us) in boxes:
                assert size == boxes[(agent.agent_id, time_us)] * one, (agent.agent_id, time_us)
    assert measured > 0, "the local copy's sweeps were counted"
    assert boxes, "the bundle has annotations to count"
