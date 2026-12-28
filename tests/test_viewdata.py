# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import math
import struct
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    ImageRef,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.rerun_export import export_rerun
from coperceive.se3 import SE3
from coperceive.store import write_scene
from coperceive.viewdata import (
    dataset_root_error,
    fov_y_rad,
    frame_document,
    frame_points,
    scene_directories,
    summarize,
    world_points,
)


def _scene() -> Scene:
    pose = StampedPose(0, SE3.identity().translation(10.0, 0.0, 0.0))
    later = StampedPose(100_000, SE3.identity().translation(11.0, 0.0, 0.0))
    agent = Agent("vehicle", AgentType.VEHICLE, (pose, later))
    lidar = Sensor("lidar_top", "vehicle", Modality.LIDAR, SE3.identity())
    camera = Sensor(
        "front",
        "vehicle",
        Modality.CAMERA,
        SE3.identity(),
        200,
        100,
        100.0,
        100.0,
        100.0,
        50.0,
    )
    box = Annotation(
        "vehicle",
        0,
        None,
        "car",
        (1.0, 0.0, 0.0),
        (2.0, 2.0, 2.0),
        SE3.identity(),
        None,
        BoxFrame.BODY,
    )
    cloud = PointCloud(
        "vehicle",
        "lidar_top",
        0,
        1,
        struct.pack("<ffff", 1.0, 0.0, 0.0, 0.5),
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id="desk",
        world_frame="ENU",
        clock=Clock("us", "viewer fixture"),
        agents=(agent,),
        sensors=(lidar, camera),
        annotations=(box,),
        objects=(),
        point_clouds=(cloud,),
    )


def test_world_point_and_box_follow_the_body_pose() -> None:
    scene = _scene()
    blob = world_points(scene, scene.point_clouds[0])
    point = struct.unpack("<fff", blob)
    assert point == pytest.approx((11.0, 0.0, 0.0))
    frame = frame_document(scene, 0)
    boxes = frame["boxes"]
    assert isinstance(boxes, list)
    box_rows = cast(list[object], boxes)
    assert len(box_rows) == 1
    row = box_rows[0]
    assert isinstance(row, dict)
    box = cast(dict[object, object], row)
    assert box["center"] == pytest.approx([11.0, 0.0, 0.0])
    frustums = frame["frustums"]
    assert isinstance(frustums, list)
    frustum_rows = cast(list[object], frustums)
    assert len(frustum_rows) == 1
    frustum_item = frustum_rows[0]
    assert isinstance(frustum_item, dict)
    frustum = cast(dict[object, object], frustum_item)
    assert frustum["fov_y_rad"] == pytest.approx(2.0 * math.atan(0.5))
    assert frustum["aspect"] == pytest.approx(2.0)
    assert frustum["image_width_px"] == 200
    assert frustum["fx"] == pytest.approx(100.0)
    assert frustum["cy"] == pytest.approx(50.0)
    summary = summarize(scene)
    assert summary["times_us"] == [0, 100_000]
    later = frame_points(scene, 100_000, "vehicle", "lidar_top")
    assert later == b""


def test_listing_requires_complete_when_asked(tmp_path: Path) -> None:
    scene = _scene()
    write_scene(scene, tmp_path / "desk")
    assert scene_directories(tmp_path) == [tmp_path / "desk"]
    assert scene_directories(tmp_path, require_complete=True) == []
    assert dataset_root_error(tmp_path) is not None
    (tmp_path / "desk" / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    assert scene_directories(tmp_path, require_complete=True) == [tmp_path / "desk"]
    assert dataset_root_error(tmp_path) is None
    missing = tmp_path / "gone"
    message = dataset_root_error(missing)
    assert message is not None
    assert "does not exist" in message


def test_each_frustum_is_posed_at_its_sample_and_says_whether_it_has_an_image() -> None:
    """agent pose(t) x camera mount at every sample; the image flag per sample."""
    camera = Sensor(
        "camera0", "vehicle", Modality.CAMERA, SE3.identity().translation(0.5, 0.0, 1.6),
        image_width_px=64, image_height_px=48, fx=40.0, fy=40.0, cx=32.0, cy=24.0,
    )  # fmt: skip
    poses = tuple(
        StampedPose(i * 100_000, SE3.identity().translation(float(i), 0.0, 0.0)) for i in range(3)
    )
    scene = Scene(
        schema_version=SCHEMA_VERSION,
        scene_id="follow",
        world_frame="ENU",
        clock=Clock("us", "t"),
        agents=(Agent("vehicle", AgentType.VEHICLE, poses),),
        sensors=(camera,),
        annotations=(),
        objects=(),
        images=(
            ImageRef("vehicle", "camera0", 0, "a.png"),
            ImageRef("vehicle", "camera0", 200_000, "c.png"),
        ),
    )
    for index, has_image in ((0, True), (1, False), (2, True)):
        rows = cast(list[dict[str, object]], frame_document(scene, index * 100_000)["frustums"])
        (row,) = rows
        pose = cast(dict[str, object], row["pose"])
        assert [pose["tx"], pose["ty"], pose["tz"]] == pytest.approx([index + 0.5, 0.0, 1.6])
        assert row["has_image"] is has_image, index


def test_a_camera_without_calibration_is_listed_apart_from_the_frustums() -> None:
    """Its images can be shown, and nothing can be projected onto them. A camera that has no
    image at all is not listed, and neither is one whose agent has no pose."""
    bare = Sensor("bare", "vehicle", Modality.CAMERA, SE3.identity(), 64, 48)
    here, there = (StampedPose(at, SE3.identity()) for at in (0, 100_000))
    scene = Scene(
        schema_version=SCHEMA_VERSION,
        scene_id="bare",
        world_frame="ENU",
        clock=Clock("us", "t"),
        agents=(
            Agent("vehicle", AgentType.VEHICLE, (here, there)),
            Agent("late", AgentType.VEHICLE, (there,)),
        ),
        sensors=(
            bare,
            replace(bare, sensor_id="calibrated", fx=40.0, fy=40.0, cx=32.0, cy=24.0),
            replace(bare, sensor_id="never"),
            replace(bare, agent_id="late"),
        ),
        annotations=(),
        objects=(),
        images=tuple(
            ImageRef(agent, sensor, 0, f"{agent}-{sensor}.png")
            for agent, sensor in (("vehicle", "bare"), ("vehicle", "calibrated"), ("late", "bare"))
        ),
    )
    row = {"agent_id": "vehicle", "sensor_id": "bare", "image_width_px": 64, "image_height_px": 48}
    first, second = frame_document(scene, 0), frame_document(scene, 100_000)
    assert first["uncalibrated_cameras"] == [{**row, "has_image": True}]
    assert second["uncalibrated_cameras"] == [
        {**row, "has_image": False},
        {**row, "agent_id": "late", "has_image": False},
    ]
    for document in (first, second):
        frustums = cast(list[dict[str, object]], document["frustums"])
        assert [item["sensor_id"] for item in frustums] == ["calibrated"]


def test_camera_without_a_pinhole_has_no_frustum() -> None:
    sensor = Sensor("lidar_top", "vehicle", Modality.LIDAR, SE3.identity())
    assert fov_y_rad(sensor) is None


def test_rerun_export_writes_a_recording(tmp_path: Path) -> None:
    pytest.importorskip("rerun")
    scene = _scene()
    root = tmp_path / "desk"
    write_scene(scene, root)
    dest = tmp_path / "desk.rrd"
    samples = export_rerun(scene, dest)
    assert samples == 2
    assert dest.is_file()
    assert dest.stat().st_size > 0
