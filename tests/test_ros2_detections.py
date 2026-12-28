# SPDX-License-Identifier: Apache-2.0
"""``vision_msgs/msg/Detection3DArray`` through ``coperceive ros2 convert`` and
``coperceive ros2 live``: the layouts, the choice between them, the boxes, and where they go.

Every recording is synthetic, from the encoder in ``tests/ros2_recording.py``. The expected
boxes were worked out by hand from the values written.
"""

from __future__ import annotations

import json
import math
import random
import sqlite3
import struct
from contextlib import closing
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
import yaml
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.evaluation.predictions import read_boxes, read_run_meta, validate_boxes
from coperceive.model import BoxFrame
from coperceive.ros2 import cdr, detections
from coperceive.ros2.bag import MAX_DEFINITION_BYTES, BagError, open_bag
from coperceive.ros2.config import ConfigError, DetectionTopic, parse_config
from coperceive.ros2.convert import ConvertError, convert, format_report
from coperceive.ros2.detections import DetectionError, decode, layout_of
from coperceive.ros2.live import BOX_BYTES, Limits, LiveSession, Provider, load_rclpy
from coperceive.se3 import SE3
from coperceive.store import read_scene
from fastapi.testclient import TestClient

from tests.fake_rclpy import FakeRos
from tests.ros2_recording import (
    DETECTIONS,
    ODOMETRY,
    POINT_CLOUD2,
    Found,
    Writer,
    detections_definition,
    detections_writer,
    odometry,
    write_bag,
    xyzi_cloud,
)

Row = tuple[str, str, int, bytes]
S = math.sqrt(0.5)
YAW90 = (0.0, 0.0, S, S)  # ROS order x, y, z, w
T0 = 100  # seconds
MS = 1_000_000  # nanoseconds in a millisecond
VERSIONS = (1, 2, 3, 4)
BOXES = "/car1/boxes"
# A sensor half a metre ahead of the body's origin, 1.8 m up, turned a quarter to the left.
MOUNT = {"translation": [0.5, 0.0, 1.8], "rotation_xyzw": [0.0, 0.0, S, S]}


def _us(ms: int) -> int:
    return T0 * 1_000_000 + ms * 1000


def _odom(ms: int) -> Row:
    data = odometry(T0, ms * MS, "map", (10.0, 20.0, 0.0))
    return ("/car1/odom", ODOMETRY, T0 * 10**9 + ms * MS, data)


def _boxes(ms: int, *found: Found, version: int = 4, frame_id: str = "lidar") -> Row:
    data = detections_writer(version, T0, ms * MS, frame_id, found).done()
    return (BOXES, DETECTIONS, T0 * 10**9 + ms * MS, data)


def _entry(**changes: Any) -> dict[str, Any]:
    """The ``detections`` entry of car1; a change to None leaves the key out."""
    entry: dict[str, Any] = {
        "topic": BOXES,
        "frame": "sensor",
        "body_from_sensor": MOUNT,
        "classes": {"car": "car", "ped": "pedestrian", 7: "truck"},
        "source": "single",
        "layout": "vision_msgs_4",
        **changes,
    }
    return {key: value for key, value in entry.items() if value is not None}


def _truth(**changes: Any) -> dict[str, Any]:
    return _entry(source=None, ground_truth=True, **changes)


def _config(*entries: dict[str, Any]) -> dict[str, Any]:
    car: dict[str, Any] = {
        "id": "car1",
        "type": "vehicle",
        "pose": {"topic": "/car1/odom", "frame": "world"},
        "detections": list(entries or (_entry(),)),
    }
    return {"version": 1, "world_frame": "map", "agents": [car]}


def _definitions(version: int) -> list[tuple[str, str, str]]:
    return [(DETECTIONS, "ros2msg", detections_definition(version))]


def _convert(tmp_path: Path, rows: list[Row], config: dict[str, Any], **options: Any) -> Any:
    bag = write_bag(tmp_path / "recording", rows, definitions=options.pop("definitions", None))
    return convert(bag, parse_config(config), tmp_path / "scenes" / "drive", **options)


def _near(got: tuple[float, ...], want: tuple[float, ...]) -> bool:
    return all(abs(a - b) < 1e-9 for a, b in zip(got, want, strict=True))


# --- layouts and decoder ---------------------------------------------------------------


@pytest.mark.parametrize("little", [True, False])
@pytest.mark.parametrize("version", VERSIONS)
def test_each_layout_decodes_field_by_field(version: int, little: bool) -> None:
    names = ("3", "-12") if version == 1 else ("car", "p")
    found = (
        Found(
            center=(1.0, -2.0, 0.5),
            size=(4.5, 1.9, 1.6),
            results=((names[0], 0.75), (names[1], 0.25)),
            xyzw=YAW90,
            box_id="track 7",
            frame_id="other",
            stamp=(5, 6),
        ),
        Found(results=()),
    )
    writer = detections_writer(version, 100, 250, "lidar", found, little=little)
    message = decode(f"vision_msgs_{version}", writer.done())
    assert message.header == cdr.Header(100, 250, "lidar")
    first, second = message.detections
    assert first.header == cdr.Header(5, 6, "other")
    assert first.hypotheses == ((names[0], 0.75), (names[1], 0.25))
    assert (first.center, first.size) == ((1.0, -2.0, 0.5), (4.5, 1.9, 1.6))
    assert first.orientation_xyzw == YAW90
    assert first.box_id == (None if version == 1 else "track 7")
    assert (second.hypotheses, second.box_id) == ((), None)
    empty = detections_writer(version, 1, 2, "", ()).done()
    assert decode(f"vision_msgs_{version}", empty).detections == ()


def test_a_tracking_id_counts_only_while_the_detector_is_tracking() -> None:
    data = detections_writer(2, 1, 2, "", (Found(box_id="7", tracking=False), Found())).done()
    assert [one.box_id for one in decode("vision_msgs_2", data).detections] == [None, None]


def _message(version: int) -> Writer:
    results = (("3", 0.5), ("4", 0.25))
    found = (Found(results=results, box_id="a"), Found(results=results, box_id="b"))
    return detections_writer(version, 100, 2, "lidar", found, little=version != 2)


@pytest.mark.parametrize("version", VERSIONS)
def test_a_damaged_message_is_refused(version: int) -> None:
    layout, writer = f"vision_msgs_{version}", _message(version)
    whole = writer.done()
    decode(layout, whole)
    for cut in range(len(whole)):
        with pytest.raises(cdr.CdrError):
            decode(layout, whole[:cut])
    order = "<" if writer.little else ">"
    for offset in writer.lengths:
        for lie in (0xFFFFFFFF, 0x7FFFFFFF, len(whole) - offset, len(whole)):
            changed = bytearray(whole)
            struct.pack_into(order + "I", changed, offset, lie)
            with pytest.raises(cdr.CdrError):
                decode(layout, bytes(changed))
    with pytest.raises(cdr.CdrError):
        decode(layout, whole + bytes(8))


@pytest.mark.parametrize("version", VERSIONS)
def test_changed_bytes_are_decoded_or_refused_and_nothing_else(version: int) -> None:
    whole = _message(version).done()
    entry = parse_config(_config()).agents[0].detections[0]
    rng = random.Random(20261227)
    for _ in range(400):
        changed = bytearray(whole)
        for _ in range(rng.randint(1, 4)):
            changed[rng.randrange(4, len(changed))] = rng.randrange(256)
        try:
            message = decode(f"vision_msgs_{version}", bytes(changed))
        except cdr.CdrError:
            continue
        detections.boxes_from_ros(message, entry, lambda _: None, set())


@pytest.mark.parametrize("written", VERSIONS)
@pytest.mark.parametrize("read", VERSIONS)
def test_boxes_of_another_layout_are_refused(written: int, read: int) -> None:
    data = _message(written).done()
    if {written, read} <= {3, 4} or written == read:
        assert len(decode(f"vision_msgs_{read}", data).detections) == 2
    else:
        with pytest.raises(cdr.CdrError):
            decode(f"vision_msgs_{read}", data)


def test_the_decoder_limits_hold_at_their_exact_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detections, "MAX_DETECTIONS", 2)
    monkeypatch.setattr(detections, "MAX_HYPOTHESES", 3)
    full = Found(results=(("a", 0.1),) * 3)
    decode("vision_msgs_4", detections_writer(4, 1, 2, "", (full, full)).done())
    over = Found(results=(("a", 0.1),) * 4)
    for found in ((full, full, full), (over,)):
        with pytest.raises(cdr.CdrError):
            decode("vision_msgs_4", detections_writer(4, 1, 2, "", found).done())


@pytest.mark.parametrize("version", VERSIONS)
def test_a_definition_names_its_layout(version: int) -> None:
    text = detections_definition(version)
    want = "vision_msgs_4" if version == 3 else f"vision_msgs_{version}"
    assert layout_of(text) == want
    assert layout_of(text.replace("MSG: vision_msgs/", "MSG: vision_msgs/msg/")) == want
    assert layout_of(text.replace("\n", "\r\n")) == want


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("string id\n", ""),  # a field less
        ("string id\n", "string id\nbool sure\n"),  # a field more
        ("float64 score", "float32 score"),
        ("Vector3 size", "Point size"),
        ("string class_id", "string<=8 class_id"),
        ("Detection3D[] detections", "Detection3D[<=5] detections"),
        ("float64 z 0\nfloat64 w 1", "float64 w 1\nfloat64 z 0"),  # a dependency's own fields
        ("MSG: vision_msgs/ObjectHypothesis\n", "MSG: other_msgs/ObjectHypothesis\n"),
        ("Detection3D[] detections", "string id, vision_msgs/Detection3D[] detections"),
    ],
)
def test_a_definition_that_differs_is_not_a_known_layout(old: str, new: str) -> None:
    text = detections_definition(4)
    assert old in text
    assert layout_of(text.replace(old, new)) is None
    assert layout_of("") is None and layout_of("no fields here") is None


# --- the choice of the layout -----------------------------------------------------------


@pytest.mark.parametrize("version", VERSIONS)
def test_the_recordings_definition_decides_the_layout(tmp_path: Path, version: int) -> None:
    found = Found(results=(("7", 0.5),))
    rows = [_odom(0), _boxes(0, found, version=version)]
    other = "vision_msgs_1" if version != 1 else "vision_msgs_2"
    report = _convert(
        tmp_path, rows, _config(_entry(layout=other)), definitions=_definitions(version)
    )
    assert report.predictions == 1
    (box,) = _predicted(tmp_path)
    assert (box.category, box.score) == ("truck", 0.5)
    text = format_report(report)
    assert "from the recording's own message definition" in text
    assert f"the configuration's {other} is not used" in text


def test_the_configurations_layout_is_used_only_without_a_definition(tmp_path: Path) -> None:
    rows = [_odom(0), _boxes(0, Found(), version=2)]
    report = _convert(tmp_path, rows, _config(_entry(layout="vision_msgs_2")))
    assert report.predictions == 1
    assert "layout: vision_msgs_2 (from the configuration; the recording" in format_report(report)


@pytest.mark.parametrize(
    ("definitions", "layout", "match"),
    [
        (None, None, "does not carry the definition .* Add layout to its detections entry"),
        ([], None, "does not carry the definition"),
        ([(DETECTIONS, "ros2idl", "module x {};")], None, "does not carry the definition"),
        ([("other/msg/Type", "ros2msg", "string id")], None, "does not carry the definition"),
        ([(DETECTIONS, "ros2msg", "string id\n")], "vision_msgs_4", "does not know"),
        ([(DETECTIONS, "ros2msg", "string id\n")] * 2, "vision_msgs_4", "does not know"),
        ([(DETECTIONS, "ros2msg", "#" * (MAX_DEFINITION_BYTES + 1))], None, "larger than the lim"),
        ([(DETECTIONS, "ros2msg", "")], "vision_msgs_4", "is empty, not a text, or larger"),
        (_definitions(2) + _definitions(4), "vision_msgs_4", "lists more than one definition"),
        (
            [*_definitions(4), (DETECTIONS, "ros2msg", "string id\n")],
            "vision_msgs_4",
            "lists more than one definition",
        ),
    ],
)
def test_an_unknown_layout_is_refused_with_what_to_do(
    tmp_path: Path, definitions: Any, layout: str | None, match: str
) -> None:
    rows = [_odom(0), _boxes(0, Found())]
    with pytest.raises(DetectionError, match=match) as refusal:
        _convert(tmp_path, rows, _config(_entry(layout=layout)), definitions=definitions)
    assert BOXES in str(refusal.value) and DETECTIONS in str(refusal.value)
    assert not (tmp_path / "scenes").exists()


def test_two_definitions_of_one_layout_agree(tmp_path: Path) -> None:
    rows = [_odom(0), _boxes(0, Found())]
    both = _definitions(3) + _definitions(4)  # versions 3 and 4 have the same fields
    assert _convert(tmp_path, rows, _config(), definitions=both).predictions == 1


def test_definitions_are_read_only_from_the_table_and_columns_rosbag2_writes(
    tmp_path: Path,
) -> None:
    bag = write_bag(tmp_path / "a", [_odom(0)], definitions=_definitions(4))
    assert open_bag(bag).message_definitions(DETECTIONS) == [detections_definition(4)]
    assert open_bag(bag).message_definitions(ODOMETRY) == []
    assert open_bag(write_bag(tmp_path / "b", [_odom(0)])).message_definitions(DETECTIONS) == []
    with closing(sqlite3.connect(bag / "recording_0.db3")) as connection:
        connection.execute("ALTER TABLE message_definitions RENAME COLUMN encoding TO coding")
        connection.commit()
    with pytest.raises(BagError, match="recording_0.db3"):
        open_bag(bag).message_definitions(DETECTIONS)


# --- configuration ------------------------------------------------------------------------


def test_a_detections_entry_is_read_into_its_parts() -> None:
    world = _truth(topic="/car1/truth", frame="world", body_from_sensor=None, shared_ids=True)
    config = parse_config(_config(_entry(min_score=0.25), world))
    first, second = config.agents[0].detections
    assert first == DetectionTopic(
        BOXES,
        BoxFrame.BODY,
        first.body_from_sensor,
        {"car": "car", "ped": "pedestrian", "7": "truck"},
        "single",
        0.25,
        "vision_msgs_4",
    )
    assert _near(first.body_from_sensor.apply((1.0, 0.0, 0.0)), (0.5, 1.0, 1.8))
    assert not first.ground_truth and second.ground_truth and second.shared_ids
    assert (second.frame, second.body_from_sensor) == (BoxFrame.WORLD, SE3.identity())
    assert config.detection_topic("/car1/truth") is second
    assert config.detection_topic("/car1/odom") is None


@pytest.mark.parametrize(
    ("entries", "match"),
    [
        ([_entry(source=None)], r"needs the key source.*ground_truth: true instead"),
        ([_entry(ground_truth=False, source=None)], "needs the key source"),
        ([_entry(ground_truth=True)], "takes no source and no min_score"),
        ([_truth(min_score=0.5)], "takes no source and no min_score"),
        ([_entry(ground_truth="yes")], "ground_truth must be true or false"),
        ([_entry(source="a/b")], r"digit \(it names the boxes in the predictions run\)"),
        ([_entry(shared_ids=True)], "shared_ids is only for a topic with ground_truth"),
        ([_entry(body_from_sensor=None)], "frame sensor needs body_from_sensor"),
        ([_entry(frame="body")], "the frames body and world take none"),
        ([_entry(frame="optical")], "frame"),
        ([_entry(classes=None)], "classes"),
        ([_entry(classes={})], "must be a mapping from the detector's class ids"),
        ([_entry(classes=["car"])], "must be a mapping from the detector's class ids"),
        ([_entry(classes={7: "car", "7": "bus"})], "lists the class id '7' twice"),
        ([_entry(classes={True: "car"})], "class id True"),
        ([_entry(classes={"car": 3})], r"classes\['car'\]"),
        ([_entry(min_score="high")], "min_score"),
        ([_entry(min_score=float("nan"))], "min_score"),
        ([_entry(layout="vision_msgs_5")], "layout"),
        ([_entry(score=0.5)], "score"),
        ([_entry(topic="/car1/odom")], "/car1/odom"),
        ([_entry(), _entry(topic="/b")], "already has a topic for the source single"),
        ([_truth(), _truth(topic="/b")], "already has a topic for the ground truth"),
    ],
)
def test_a_bad_detections_entry_is_refused(entries: list[dict[str, Any]], match: str) -> None:
    with pytest.raises(ConfigError, match=match) as refusal:
        parse_config(_config(*entries))
    assert "detections" in str(refusal.value)


def test_the_guides_detections_example_is_valid() -> None:
    guide = Path(__file__).parents[1] / "docs" / "guides" / "ros2-recordings.md"
    text = guide.read_text(encoding="utf-8").split("## Detected boxes", 1)[1]
    config = parse_config(yaml.safe_load(text.split("```yaml\n", 1)[1].split("```", 1)[0]))
    detector, truth = config.agents[0].detections
    assert (detector.source, detector.ground_truth) == ("single", False)
    assert truth.ground_truth


# --- the boxes ------------------------------------------------------------------------------


def _one(found: Found, **changes: Any) -> tuple[tuple[detections.Box, ...], list[str], set[str]]:
    message = decode("vision_msgs_4", detections_writer(4, 100, 2, "lidar", (found,)).done())
    entry = parse_config(_config(_entry(**changes))).agents[0].detections[0]
    notes: list[str] = []
    unmapped: set[str] = set()
    return detections.boxes_from_ros(message, entry, notes.append, unmapped), notes, unmapped


def test_a_box_is_placed_through_the_sensors_mount() -> None:
    (box,), notes, _ = _one(Found(center=(1.0, 2.0, 3.0), size=(4.0, 2.0, 1.5), box_id="a"))
    # A quarter turn to the left takes (1, 2) to (-2, 1); then the mount's 0.5 and 1.8 metres.
    assert _near(box.center, (-1.5, 1.0, 4.8))
    assert box.size_lwh == (4.0, 2.0, 1.5)
    assert _near(box.rotation.apply((1.0, 0.0, 0.0)), (0.0, 1.0, 0.0))  # its front: body's left
    assert (box.category, box.score, box.track_id, notes) == ("car", 0.75, "a", [])


def test_the_highest_finite_score_names_the_class() -> None:
    scores = (("ped", 0.2), ("car", float("nan")), ("7", 0.9), ("car", 0.9))
    (box,), _, _ = _one(Found(results=scores))
    assert (box.category, box.score) == ("truck", 0.9)


@pytest.mark.parametrize(
    ("found", "reason"),
    [
        (Found(frame_id="camera"), detections.OTHER_FRAME),
        (Found(results=()), detections.NO_CLASS),
        (Found(results=(("car", float("inf")),)), detections.NO_CLASS),
        (Found(results=(("cat", 0.9), ("car", 0.8))), detections.OTHER_CLASS),
        (Found(results=(("car", 0.4999),)), detections.LOW_SCORE),
        (Found(xyzw=(0.0, 0.0, 0.0, 0.0)), detections.NO_ROTATION),
        (Found(xyzw=(0.0, 0.0, 0.0, 1.1)), detections.NO_ROTATION),
        (Found(center=(float("nan"), 0.0, 0.0)), detections.NO_PLACE),
        (Found(center=(0.0, 1e300, 0.0)), detections.NO_PLACE),
        (Found(size=(4.0, 0.0, 1.5)), detections.NO_PLACE),
        (Found(size=(4.0, 2.0, float("nan"))), detections.NO_PLACE),
    ],
)
def test_a_box_that_cannot_be_used_is_left_out_with_its_reason(found: Found, reason: str) -> None:
    boxes, notes, unmapped = _one(found, min_score=0.5)
    assert (boxes, notes) == ((), [reason])
    assert unmapped == ({"cat"} if reason == detections.OTHER_CLASS else set())


def test_what_is_kept_but_worth_knowing_is_noted() -> None:
    boxes, notes, _ = _one(Found(results=(("car", 0.5),), frame_id=""), min_score=0.5)
    assert (len(boxes), notes) == (1, [])  # the limit itself passes; an empty frame says nothing
    (_,), notes, _ = _one(Found(stamp=(99, 0)))
    assert notes == [detections.OTHER_STAMP]
    (_,), notes, _ = _one(Found(stamp=(0, 0)))
    assert notes == []
    for degrees, want in ((4.9, []), (5.1, [detections.TILTED])):
        half = math.radians(degrees) / 2
        (box,), notes, _ = _one(Found(xyzw=(math.sin(half), 0.0, 0.0, math.cos(half))))
        assert notes == want
        up = box.rotation.apply((0.0, 0.0, 1.0))[2]
        assert up == pytest.approx(math.cos(math.radians(degrees)))  # the lean is kept


# --- where the boxes go -----------------------------------------------------------------------


def _predicted(tmp_path: Path, run: str = "ros2-detections") -> tuple[Any, ...]:
    return read_boxes(tmp_path / "scenes" / "predictions", run, "drive")


def test_a_detectors_boxes_become_predictions_and_never_annotations(tmp_path: Path) -> None:
    rows = [
        _odom(0),
        _odom(100),
        _boxes(0, Found(box_id="4"), Found(box_id="4"), Found(results=(("cat", 1.0),))),
        _boxes(100),
    ]
    report = _convert(tmp_path, rows, _config())
    scene = read_scene(tmp_path / "scenes" / "drive")
    assert (scene.annotations, scene.objects) == ((), ())
    where = "/car1/boxes (predictions run ros2-detections, source single)"
    assert dict(scene.agents[0].platform)["ros2_predictions_single"] == where
    first, second = _predicted(tmp_path)
    assert (first.agent_id, first.source, first.time_us) == ("car1", "single", _us(0))
    assert (first.category, first.score, first.frame) == ("car", 0.75, BoxFrame.BODY)
    assert _near(first.center, (-1.5, 1.0, 4.8)) and first.size_lwh == (4.0, 2.0, 1.5)
    assert (first.track_id, second.track_id) == ("4", None)
    root = tmp_path / "scenes" / "predictions"
    meta = read_run_meta(root, "ros2-detections")
    validate_boxes(scene, meta, (first, second))
    assert meta.categories == ("car", "pedestrian", "truck")
    assert "not ground truth" in str(meta.notes) and "not in the message" in meta.score_note
    assert (report.ground_truth, report.predictions) == (0, 2)
    text = format_report(report)
    assert "boxes 2: written as a detector's output, not as ground truth, into the pred" in text
    assert "class ids not in classes: 'cat'" in text
    assert detections.SAME_ID in text
    assert "ground truth boxes 0, predicted boxes 2" in text


def test_ground_truth_is_written_only_when_the_configuration_says_so(tmp_path: Path) -> None:
    config = _config(_truth(frame="world", body_from_sensor=None))
    rows = [
        _odom(0),
        _boxes(0, Found(xyzw=YAW90, box_id="9"), Found(), frame_id="map"),
        _boxes(100, Found(), frame_id="lidar"),  # not the world frame: not converted
    ]
    report = _convert(tmp_path, rows, config)
    scene = read_scene(tmp_path / "scenes" / "drive")
    first, second = scene.annotations
    assert (first.agent_id, first.time_us, first.track_id) == ("car1", _us(0), "car1/9")
    assert (first.center, first.size_lwh, first.frame) == (
        (1.0, 2.0, 3.0),
        (4.0, 2.0, 1.5),
        BoxFrame.WORLD,
    )
    assert _near(first.box_from_rpy.apply((1.0, 0.0, 0.0)), (0.0, 1.0, 0.0))
    assert second.track_id is None and scene.objects == ()
    assert dict(scene.agents[0].platform)["ros2_ground_truth"] == BOXES
    assert not (tmp_path / "scenes" / "predictions").exists()
    assert report.topics[BOXES].skipped == {
        "frame_id is not the world_frame of the configuration": 1
    }
    assert "written as ground truth, into the scene's annotations" in format_report(report)


@pytest.mark.parametrize("shared", [True, False])
def test_an_id_is_one_object_across_agents_only_when_ids_are_shared(
    tmp_path: Path, shared: bool
) -> None:
    config = _config(_truth(shared_ids=shared))
    config["agents"].append(json.loads(json.dumps(config["agents"][0]).replace("car1", "car2")))
    rows = [_odom(0), _boxes(0, Found(box_id="1"))]
    rows += [(row[0].replace("car1", "car2"), *row[1:]) for row in rows]
    _convert(tmp_path, rows, config)
    scene = read_scene(tmp_path / "scenes" / "drive")
    ids = [note.track_id for note in scene.annotations]
    assert ids == (["1", "1"] if shared else ["car1/1", "car2/1"])
    assert [item.track_id for item in scene.objects] == (["1"] if shared else [])


def test_the_app_scores_and_serves_predictions_beside_ground_truth(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _config(_entry(), _truth(topic="/car1/truth"))
    real, missed = Found(), Found(center=(20.0, 0.0, 1.0))
    ghost = Found(center=(-20.0, 0.0, 1.0), results=(("car", 0.5),))
    rows = [
        _odom(0),
        _boxes(0, real, ghost),
        ("/car1/truth", *_boxes(0, real, missed)[1:]),
    ]
    _convert(tmp_path, rows, config)
    root = tmp_path / "scenes"
    client = _client(None, root)
    path = "/api/scenes/drive/predictions"
    (listed,) = client.get(path).json()["runs"]
    assert (listed["run_id"], listed["evaluated"]) == ("ros2-detections", False)
    main(["eval", "run", "ros2-detections", "--root", str(root)])
    capsys.readouterr()
    found = pq.read_table(root / "predictions" / "ros2-detections" / "drive" / "matches.parquet")
    pairs = sorted((str(row["kind"]), str(row["status"])) for row in found.to_pylist())
    assert pairs == [("gt", "miss"), ("gt", "tp"), ("prediction", "fp"), ("prediction", "tp")]
    assert client.get(path).json()["runs"][0]["evaluated"] is True
    drawn = client.get(f"{path}/ros2-detections/frame", params={"time_us": _us(0)})
    assert sorted(row["status"] for row in drawn.json()["rows"]) == ["fp", "miss", "tp", "tp"]


def test_boxes_follow_the_time_steps_and_what_has_no_pose_is_counted(tmp_path: Path) -> None:
    config = _config()
    config["agents"][0]["point_clouds"] = [
        {"topic": "/car1/points", "sensor": "lidar", "frame": "body"}
    ]
    frames = {"topic": "/car1/points", "tolerance_ms": 20, "max_pose_gap_ms": 200}
    config["time"] = {"frames": frames}
    cloud = xyzi_cloud(T0, 100 * MS, "lidar", ((1.0, 2.0, 3.0, 0.5),))
    rows = [
        _odom(0),
        _odom(200),
        ("/car1/points", POINT_CLOUD2, T0 * 10**9 + 100 * MS, cloud),
        _boxes(110, Found()),  # 10 ms after the step: placed on it
        _boxes(150, Found()),  # 50 ms: no step within the tolerance
    ]
    report = _convert(tmp_path, rows, config)
    assert [box.time_us for box in _predicted(tmp_path)] == [_us(100)]
    row = report.topics[BOXES]
    assert (row.read, row.converted, sum(row.skipped.values())) == (2, 1, 1)
    note = read_scene(tmp_path / "scenes" / "drive").clock.scale_note
    assert "sweeps, images and boxes moved to the nearest stamp" in str(note)


def test_boxes_at_a_time_without_a_pose_are_counted(tmp_path: Path) -> None:
    rows = [_odom(0), _boxes(0, Found()), _boxes(50, Found(), Found())]
    report = _convert(tmp_path, rows, _config())
    row = report.topics[BOXES]
    assert (row.read, row.converted) == (2, 1)
    assert row.skipped == {"no pose of the agent at the time of its boxes": 1}
    assert (report.predictions, len(_predicted(tmp_path))) == (1, 1)
    text = format_report(report)
    assert "warning: 1 messages of boxes are at a time where their agent has no pose" in text
    assert "add time.frames to the configuration" in text
    fits = _convert(tmp_path / "fits", rows[:2], _config())
    assert "warning" not in format_report(fits)


def _roadside(*entries: dict[str, Any]) -> dict[str, Any]:
    """car1 with a pose that never changes: at (10, 20, 0), facing the world's x axis."""
    config = _config(*entries)
    still = {"translation": [10.0, 20.0, 0.0], "rotation_xyzw": [0.0, 0.0, 0.0, 1.0]}
    config["agents"][0]["pose"] = {"fixed": still, "frame": "world"}
    return config


def test_a_fixed_pose_is_written_at_the_times_of_its_boxes_too(tmp_path: Path) -> None:
    config = _roadside(_entry(), _truth(topic="/car1/truth"))
    config["agents"][0]["point_clouds"] = [
        {"topic": "/car1/points", "sensor": "lidar", "frame": "body"}
    ]
    cloud = xyzi_cloud(T0, 0, "lidar", ((1.0, 2.0, 3.0, 0.5),))
    rows = [
        ("/car1/points", POINT_CLOUD2, T0 * 10**9, cloud),
        _boxes(30, Found()),
        ("/car1/truth", *_boxes(50, Found())[1:]),
    ]
    report = _convert(tmp_path, rows, config)
    scene = read_scene(tmp_path / "scenes" / "drive")
    assert [pose.time_us for pose in scene.agents[0].poses] == [_us(0), _us(30), _us(50)]
    assert all(
        _near(pose.world_from_body.apply((0.0, 0.0, 0.0)), (10.0, 20.0, 0.0))
        for pose in scene.agents[0].poses
    )
    (box,) = _predicted(tmp_path)
    assert (box.time_us, [note.time_us for note in scene.annotations]) == (_us(30), [_us(50)])
    meta = read_run_meta(tmp_path / "scenes" / "predictions", "ros2-detections")
    validate_boxes(scene, meta, (box,))
    assert report.topics[BOXES].skipped == {} and "warning" not in format_report(report)


def test_an_agent_with_a_fixed_pose_may_have_detections_only(tmp_path: Path) -> None:
    rows = [_boxes(0, Found()), _boxes(100)]
    report = _convert(tmp_path, rows, _roadside())
    scene = read_scene(tmp_path / "scenes" / "drive")
    assert [pose.time_us for pose in scene.agents[0].poses] == [_us(0), _us(100)]
    assert [box.time_us for box in _predicted(tmp_path)] == [_us(0)]
    assert (report.poses, report.topics[BOXES].converted) == (2, 2)


def test_a_detector_that_found_nothing_has_a_run_and_one_without_messages_has_none(
    tmp_path: Path,
) -> None:
    report = _convert(tmp_path / "a", [_odom(0), _boxes(0)], _config())
    assert _predicted(tmp_path / "a") == () and report.predictions == 0
    report = _convert(tmp_path / "b", [_odom(0), _boxes(50, Found())], _config())
    assert not (tmp_path / "b" / "scenes" / "predictions").exists()
    text = format_report(report)
    assert "no message was converted, so nothing is written for this topic" in text
    assert "covers this scene" not in text  # there is no run
    assert read_scene(tmp_path / "b" / "scenes" / "drive").agents[0].platform == ()


@pytest.mark.parametrize("silent_first", [True, False])
def test_a_silent_detector_beside_a_written_one_is_told_what_the_run_means(
    tmp_path: Path, silent_first: bool
) -> None:
    entries = [_entry(topic="/car1/fused", source="fused"), _entry()]
    config = _config(*(entries if silent_first else reversed(entries)))
    late = ("/car1/fused", *_boxes(50, Found())[1:])  # no pose at its time
    report = _convert(tmp_path, [_odom(0), _boxes(0, Found()), late], config)
    said = " ".join(report.topics["/car1/fused"].facts)
    assert "nothing is written for this topic" in said
    assert "the predictions run covers this scene: if source fused of this agent has" in said
    assert "counts this agent's ground truth here as missed" in said
    assert "covers this scene" not in " ".join(report.topics[BOXES].facts)


# --- the predictions run ------------------------------------------------------------------------


def test_a_run_takes_more_scenes_of_one_detector_and_nothing_is_written_over(
    tmp_path: Path,
) -> None:
    bag = write_bag(tmp_path / "recording", [_odom(0), _boxes(0, Found())])
    scenes, run = tmp_path / "scenes", tmp_path / "scenes" / "predictions" / "mine"
    config = parse_config(_config())
    convert(bag, config, scenes / "one", run_id="mine")
    stored = json.loads((run / "run.json").read_text(encoding="utf-8"))
    stored["created_utc"] = "2026-01-02T03:04:05Z"
    (run / "run.json").write_text(json.dumps(stored), encoding="utf-8")
    convert(bag, config, scenes / "two", run_id="mine")
    assert json.loads((run / "run.json").read_text(encoding="utf-8")) == stored
    assert sorted(path.name for path in run.iterdir()) == ["one", "run.json", "two"]

    swapped = {"car": "pedestrian", "ped": "car", 7: "truck"}  # the same classes, other ids
    for change in ({"min_score": 0.5}, {"classes": swapped}, {"source": "fused"}):
        other = parse_config(_config(_entry(**change)))
        with pytest.raises(DetectionError, match="not written from the same detections topics"):
            convert(bag, other, scenes / "three", run_id="mine")
    left = run / "three"  # as an interrupted conversion leaves it
    left.mkdir()
    with pytest.raises(DetectionError, match="already holds the scene three") as refusal:
        convert(bag, config, scenes / "three", run_id="mine")
    assert f"{left} may be left from a conversion that was interrupted" in str(refusal.value)
    assert "remove that folder and run the command again" in str(refusal.value)
    assert not (scenes / "three").exists()
    left.rmdir()
    same = {7: "truck", "ped": "pedestrian", "car": "car"}  # the same map in another order
    convert(bag, parse_config(_config(_entry(classes=same))), scenes / "three", run_id="mine")


def test_a_run_whose_notes_have_other_words_takes_more_scenes_and_keeps_them(
    tmp_path: Path,
) -> None:
    """The notes are for the reader: an earlier version of this program worded them otherwise."""
    bag = write_bag(tmp_path / "recording", [_odom(0), _boxes(0, Found())])
    config, scenes = parse_config(_config()), tmp_path / "scenes"
    convert(bag, config, scenes / "one")
    path = scenes / "predictions" / "ros2-detections" / "run.json"
    stored = json.loads(path.read_text(encoding="utf-8")) | {"notes": "Other words."}
    path.write_text(json.dumps(stored), encoding="utf-8")
    convert(bag, config, scenes / "two")
    assert json.loads(path.read_text(encoding="utf-8")) == stored
    path.write_text(json.dumps(stored | {"score_note": "Other words."}), encoding="utf-8")
    with pytest.raises(DetectionError, match="not written from the same detections topics"):
        convert(bag, config, scenes / "three")


def test_a_run_that_cannot_be_written_is_refused_before_anything_is_read(tmp_path: Path) -> None:
    bag = write_bag(tmp_path / "recording", [_odom(0), _boxes(0, Found())])
    config, truth = parse_config(_config()), parse_config(_config(_truth()))
    with pytest.raises(DetectionError, match="no detections topic with a source"):
        convert(bag, truth, tmp_path / "scenes" / "a", run_id="mine")
    with pytest.raises(DetectionError, match="cannot be the scene too"):
        convert(bag, config, tmp_path / "scenes" / "predictions")
    with pytest.raises(DetectionError, match="Choose another name with --run"):
        convert(bag, config, tmp_path / "scenes" / "a", run_id="../out")
    with pytest.raises(DetectionError, match="cannot be written"):
        convert(bag, config, tmp_path / "scenes" / "cache")
    inside = write_bag(tmp_path / "predictions", [_odom(0), _boxes(0, Found())])
    with pytest.raises(DetectionError, match="never written to"):
        convert(inside, config, tmp_path / "a")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["predictions", "recording"]


@pytest.mark.parametrize("earlier", [True, False])
def test_a_failed_scene_leaves_no_predictions_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, earlier: bool
) -> None:
    bag = write_bag(tmp_path / "recording", [_odom(0), _boxes(0, Found())])
    config, scenes = parse_config(_config()), tmp_path / "scenes"
    if earlier:
        convert(bag, config, scenes / "one")

    def full(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("coperceive.ros2.convert.write_scene", full)
    with pytest.raises(OSError, match="No space left"):
        convert(bag, config, scenes / "two")
    assert not (scenes / "two").exists()
    if earlier:
        run = scenes / "predictions" / "ros2-detections"
        assert sorted(path.name for path in run.iterdir()) == ["one", "run.json"]
    else:
        assert not scenes.exists()


def test_the_boxes_of_a_recording_have_a_memory_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("coperceive.ros2.convert.MAX_SCENE_BOXES", 2)
    rows = [_odom(0), _boxes(0, Found(), Found())]
    assert _convert(tmp_path / "a", rows, _config()).predictions == 2
    rows = [_odom(0), _boxes(0, Found(), Found(), Found())]
    with pytest.raises(ConvertError, match="more than 2 boxes.*--start and --end"):
        _convert(tmp_path / "b", rows, _config())


def test_the_command_says_where_the_boxes_went(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bag = write_bag(tmp_path / "recording", [_odom(0), _boxes(0, Found())])
    config = tmp_path / "topics.yaml"
    config.write_text(yaml.safe_dump(_config()), encoding="utf-8")
    call = ["ros2", "convert", str(bag), "--config", str(config), "--out"]
    main([*call, str(tmp_path / "scenes" / "drive"), "--run", "detector-a"])
    assert "predictions run detector-a, source single" in capsys.readouterr().out
    assert len(_predicted(tmp_path, "detector-a")) == 1
    with pytest.raises(SystemExit) as stop:
        main([*call, str(tmp_path / "scenes" / "drive2"), "--run", "a/b"])
    assert stop.value.code == 1
    assert "Choose another name with --run" in capsys.readouterr().err


# --- live ----------------------------------------------------------------------------------------


def _live(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any], limits: Limits | None = None
) -> tuple[FakeRos, LiveSession, Provider]:
    ros = FakeRos(graph={"/car1/odom": [ODOMETRY], BOXES: [DETECTIONS]})
    ros.install(monkeypatch)
    session = LiveSession(parse_config(config), limits)
    provider = Provider(load_rclpy(), session, clock=lambda: 7)
    provider.start()
    provider.step(now=0.0)
    return ros, session, provider


def _client(session: LiveSession | None, root: Path) -> Any:
    # Any on purpose: the client's methods are unknown to the type checker without httpx's types.
    app = create_app(root=root, token="secret", live=session)
    return TestClient(app, headers={"Authorization": "Bearer secret"})


def test_live_boxes_are_what_ros2_convert_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [_odom(0), _boxes(0, Found(box_id="4"), Found(results=(("cat", 1.0),)))]
    _convert(tmp_path, rows, _config())
    (written,) = _predicted(tmp_path)
    ros, session, provider = _live(monkeypatch, _config())
    for topic, _, _, data in rows:
        ros.publish(topic, data)
    while ros.queue:
        provider.step(now=0.5)
    client = _client(session, tmp_path / "root")
    pose, item = client.get("/api/live/items").json()["items"]
    assert (item["kind"], item["boxes"], item["bytes"]) == ("boxes", 1, BOX_BYTES)
    answer = client.get(f"/api/live/items/{item['seq']}/boxes").json()
    (box,) = answer.pop("boxes")
    assert answer == {
        "seq": item["seq"],
        "agent_id": "car1",
        "time_us": _us(0),
        "frame": "body",
        "ground_truth": False,
        "source": "single",
    }
    assert (box["category"], box["score"], box["track_id"]) == ("car", 0.75, "4")
    assert (tuple(box["center"]), tuple(box["size_lwh"])) == (written.center, written.size_lwh)
    rotation = written.box_from_rpy
    assert (box["qw"], box["qx"], box["qy"], box["qz"]) == (
        rotation.qw,
        rotation.qx,
        rotation.qy,
        rotation.qz,
    )
    states = {state["topic"]: state for state in client.get("/api/live/status").json()["topics"]}
    row = states[BOXES]
    assert (row["role"], row["ground_truth"], row["source"]) == ("detections", False, "single")
    assert row["unmapped_classes"] == ["cat"]
    assert (states["/car1/odom"]["ground_truth"], states["/car1/odom"]["source"]) == (None, None)
    refused = client.get(f"/api/live/items/{pose['seq']}/boxes")
    assert refused.status_code == 404
    assert "is a pose, not a detections message" in refused.json()["detail"]


def test_live_needs_the_layout_in_the_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    _, session, _ = _live(monkeypatch, _config(_entry(layout=None)))
    states = {state.name: state for state in session.topic_states()}
    assert states[BOXES].state == "refused" and states["/car1/odom"].state == "subscribed"
    assert "does not carry the definition" in str(states[BOXES].problem)
    assert "Add layout to its detections entry" in str(states[BOXES].problem)


@pytest.mark.parametrize("types", [[DETECTIONS, ODOMETRY], [ODOMETRY]])
def test_a_live_detections_topic_of_another_type_is_refused_in_plain_words(
    monkeypatch: pytest.MonkeyPatch, types: list[str]
) -> None:
    _, session, _ = _live(monkeypatch, _config())
    assert session.offer(BOXES, types) is None
    (state,) = (state for state in session.topic_states() if state.name == BOXES)
    assert f"detections are {DETECTIONS}" in str(state.problem)
    assert session.offer("/car1/odom", [DETECTIONS, ODOMETRY]) is None
    (state,) = (state for state in session.topic_states() if state.name == "/car1/odom")
    assert "a pose is geometry_msgs/msg/PoseStamped or nav_msgs" in str(state.problem)


def test_live_boxes_count_against_the_buffers_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    limits = Limits(detections_per_topic=2, max_bytes=3 * BOX_BYTES)
    ros, session, provider = _live(monkeypatch, _config(), limits)
    for ms, count in ((0, 1), (10, 1), (20, 1), (30, 3)):
        ros.publish(BOXES, _boxes(ms, *[Found()] * count)[3])
        provider.step(now=0.5)
        held = session.buffer.page(0, 99).items
        assert len(held) <= 2 and sum(item.size for item in held) <= 3 * BOX_BYTES
    assert [item.size for item in session.buffer.page(0, 99).items] == [3 * BOX_BYTES]
