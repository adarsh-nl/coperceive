# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""Synthetic V2V4Real OpenCOOD tree: check, detect, index, transforms. No dataset bytes."""

from __future__ import annotations

import math
import struct
from pathlib import Path

import numpy as np
import pytest
import yaml
from coperceive.adapters.build import BuildError
from coperceive.adapters.registry import resolve_adapter
from coperceive.adapters.spec import builtin_manifest_path, load_manifest
from coperceive.cluster_datasets import detect_cluster_dataset, index_cluster_dataset
from coperceive.model import Scene
from coperceive.se3 import SE3

from tests.griffin_release import write_release as write_griffin
from tests.opencood_release import (
    AgentTrack,
    Box,
    SceneSpec,
    Vec3,
    pose_matrix,
    two_cav_scene,
    write_release,
)

SCENE = "testoutput_CAV_data_2022-06-01-10-00-00_1"


def _scene() -> SceneSpec:
    base = two_cav_scene(SCENE)
    agents = [
        AgentTrack("0", base.agents[0].poses, base.agents[0].boxes, cameras=False),
        AgentTrack("1", base.agents[1].poses, base.agents[1].boxes, cameras=False),
    ]
    return SceneSpec(SCENE, agents)


def _write(root: Path, split: str = "train") -> Path:
    write_release(root, split, [_scene()], pose_form="matrix")
    import yaml

    for path in (root / split / SCENE).rglob("*.yaml"):
        record = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or "lidar_pose" not in record:
            continue
        record["gps"] = [39.976794, -83.019263, 226.195, 2.6243, -0.000349, 0.004712]
        record["true_ego_pos"] = record["lidar_pose"]
        for vehicle in record.get("vehicles", {}).values():
            vehicle["ass_id"] = -1
        path.write_text(yaml.safe_dump(record, sort_keys=True), encoding="utf-8")
    return root


def test_adapter_check_accepts_a_synthetic_v2v4real_train_tree(tmp_path: Path) -> None:
    root = _write(tmp_path)
    adapter = resolve_adapter("v2v4real")
    report = adapter.check(root, {"split": "train"})
    assert report.scenes == 1
    assert report.errors == ()
    assert dict(report.counts[SCENE])["agents"] == 2


def test_split_is_required_and_limited_to_train_and_test(tmp_path: Path) -> None:
    root = _write(tmp_path)
    adapter = resolve_adapter("v2v4real")
    with pytest.raises(Exception, match="split"):
        adapter.scenes(root, {})
    with pytest.raises(Exception, match="train, test"):
        adapter.scenes(root, {"split": "validate"})


def test_detect_and_index_choose_v2v4real_from_the_scenario_and_agent_names(
    tmp_path: Path,
) -> None:
    root = _write(tmp_path)
    detected = detect_cluster_dataset(root / "train")
    assert detected["status"] == "ok"
    assert detected["adapter"] == "v2v4real"
    assert detected["split"] == "train"
    assert detected["scene_count"] == 1
    indexed = index_cluster_dataset("v2v4real", root / "train")
    assert indexed["adapter"] == "v2v4real"
    assert indexed["scene_count"] == 1
    assert indexed["scenes"][0]["agent_count"] == 2
    assert indexed["estimated_cache_bytes"] > 0


def test_a_partial_scenario_fails_with_the_missing_agent_reason(tmp_path: Path) -> None:
    root = _write(tmp_path)
    import shutil

    for agent in ("0", "1"):
        shutil.rmtree(root / "train" / SCENE / agent)
    with pytest.raises(Exception, match="no agents"):
        resolve_adapter("v2v4real").check(root, {"split": "train"})


def test_hand_computed_v2v4real_pose_box_and_point_transforms(tmp_path: Path) -> None:
    root = tmp_path / "v2v4real"
    scene = SceneSpec(
        SCENE,
        [
            AgentTrack(
                "0",
                poses=[((10.0, 20.0, 1.9), (0.0, 90.0, 0.0))],
                boxes=[Box(650, location=(16.0, 30.0, 0.0), angle=(0.0, 90.0, 0.0))],
                cameras=False,
            ),
            AgentTrack("1", poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))]),
        ],
        stems=(69,),
    )
    write_release(root, "train", [scene], pose_form="matrix")
    adapter = resolve_adapter("v2v4real")
    ref = adapter.scenes(root, {"split": "train"})[0]
    loaded = adapter.load(root, ref)

    pose = loaded.agent("0").poses[0]
    # ADR 0012: source (10, 20, 1.9) is schema (10, -20, 1.9).
    assert (
        pose.world_from_body.tx,
        pose.world_from_body.ty,
        pose.world_from_body.tz,
    ) == pytest.approx((10.0, -20.0, 1.9))
    ann = next(a for a in loaded.annotations if a.track_id == "650")
    # Source box centre (16, 30, 0.75) is schema (16, -30, 0.75).
    assert ann.center == pytest.approx((16.0, -30.0, 0.75))
    # The box centre is in both the pose-applied point cloud and the annotation;
    # the reflected world point is (16, -30, 0.75), never source (16, 30, 0.75).
    points = [pose.world_from_body.apply(point) for point in _points(loaded, "0", pose.time_us)]
    expected = (16.0, -30.0, 0.75)
    assert min(math.dist(point, expected) for point in points) < 1e-4
    assert min(math.dist(point, (16.0, 30.0, 0.75)) for point in points) > 1.0


def test_the_intensity_stays_filled_and_the_manifest_says_why(tmp_path: Path) -> None:
    """The files have a colour field, so "there is no intensity" is not known to be true; what
    is missing is a source for its encoding (conventions V4R-3)."""
    lidar = load_manifest(builtin_manifest_path("v2v4real")).streams.lidar
    assert lidar is not None and lidar.intensity_fill == 0.0
    assert lidar.intensity_reason is not None
    assert "there is no intensity" not in lidar.intensity_reason
    assert "no source documents" in lidar.intensity_reason
    root = _write(tmp_path)
    adapter = resolve_adapter("v2v4real")
    loaded = adapter.load(root, adapter.scenes(root, {"split": "train"})[0])
    stored = {v for c in loaded.point_clouds for (*_, v) in struct.iter_unpack("<4f", c.xyz_i_f32)}
    assert stored == {0.0}


def _points(scene: object, agent_id: str, time_us: int) -> list[tuple[float, float, float]]:
    import struct

    from coperceive.model import Scene

    assert isinstance(scene, Scene)
    cloud = next(
        item for item in scene.point_clouds if item.agent_id == agent_id and item.time_us == time_us
    )
    return [
        (values[0], values[1], values[2])
        for index in range(cloud.count)
        for values in [struct.unpack_from("<4f", cloud.xyz_i_f32, index * 16)]
    ]


def test_mirror_would_be_caught_if_the_provisional_reflection_is_removed(
    tmp_path: Path,
) -> None:
    root = tmp_path / "v2v4real"
    write_release(
        root,
        "train",
        [
            SceneSpec(
                SCENE,
                [
                    AgentTrack(
                        "0",
                        poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))],
                        boxes=[Box(650, location=(16.0, -6.0, 0.0), angle=(0.0, 0.0, 0.0))],
                        cameras=False,
                    ),
                    AgentTrack("1", poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))]),
                ],
                stems=(69,),
            )
        ],
        pose_form="matrix",
    )
    # Asymmetric source point on the source -y side. The provisional ADR 0012
    # reflection must put it on schema +y; a missing mirror would leave it at -y
    # and this test would fail.
    from coperceive.adapters.registry import resolve_adapter

    adapter = resolve_adapter("v2v4real")
    ref = adapter.scenes(root, {"split": "train"})[0]
    scene = adapter.load(root, ref)
    ann = scene.annotations[0]
    assert ann.center == pytest.approx((16.0, 6.0, 0.75))


def test_existing_dataset_detection_is_unchanged(tmp_path: Path) -> None:
    from coperceive.remote.recognise import recognise

    opv2v = tmp_path / "opv2v"
    write_release(opv2v, "test", [two_cav_scene("scene-1")])
    assert recognise(opv2v) == "OPV2V · test"
    v2xset = tmp_path / "v2xset"
    write_release(v2xset, "test", [two_cav_scene("scene-1", rsu=True)])
    assert recognise(v2xset) == "V2XSet · test"
    griffin = tmp_path / "griffin"
    write_griffin(griffin, {"scene-a": [0]})
    assert recognise(griffin) == "Griffin"


def test_real_field_shapes_and_angle_units_are_accepted(tmp_path: Path) -> None:
    """A real-shape YAML: gps/true_ego_pos/ass_id present, angle in degrees."""
    root = tmp_path / "v2v4real"
    scene = SceneSpec(
        SCENE,
        [
            AgentTrack(
                "0",
                poses=[((10.0, 20.0, 1.9), (0.0, 90.0, 0.0))],
                boxes=[
                    Box(
                        650,
                        location=(16.0, 30.0, 0.0),
                        angle=(0.0, 1.5, 0.0),
                    )
                ],
                cameras=False,
            ),
            AgentTrack("1", poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))], cameras=False),
        ],
        stems=(69,),
    )
    write_release(root, "train", [scene], pose_form="matrix")
    adapter = resolve_adapter("v2v4real")
    ref = adapter.scenes(root, {"split": "train"})[0]
    loaded = adapter.load(root, ref)
    # 1.5 degrees, not radians (the official loader feeds angle through x1_to_x2,
    # which applies np.radians). A 1.5 rad yaw would point nearly 90 degrees.
    ann = next(a for a in loaded.annotations if a.track_id == "650")
    rotated = ann.box_from_rpy.apply((1.0, 0.0, 0.0))
    assert rotated[1] == pytest.approx(math.sin(math.radians(1.5)) * -1.0, abs=1e-9)
    # No camera records in the real tree: only the fixed lidar sensor.
    assert {sensor.modality.value for sensor in loaded.sensors} == {"lidar"}
    assert loaded.images == ()


def test_real_stems_are_100ms_apart_and_147_frames_last_14_6s(tmp_path: Path) -> None:
    root = tmp_path / "v2v4real"
    write_release(
        root,
        "test",
        [
            SceneSpec(
                SCENE,
                [
                    AgentTrack(
                        "0",
                        poses=[((0.0, float(i), 1.9), (0.0, 0.0, 0.0)) for i in range(3)],
                        cameras=False,
                    ),
                    AgentTrack("1", poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))], cameras=False),
                ],
                stems=(0, 1, 2),
            )
        ],
        pose_form="matrix",
    )
    adapter = resolve_adapter("v2v4real")
    ref = adapter.scenes(root, {"split": "test"})[0]
    scene = adapter.load(root, ref)
    times = [pose.time_us for pose in scene.agent("0").poses]
    assert times == [0, 100_000, 200_000]

    long_root = tmp_path / "v2v4real-long"
    stems = tuple(range(147))
    write_release(
        long_root,
        "test",
        [
            SceneSpec(
                SCENE,
                [
                    AgentTrack(
                        "0",
                        poses=[((0.0, float(i), 1.9), (0.0, 0.0, 0.0)) for i in stems],
                        cameras=False,
                    ),
                    AgentTrack("1", poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))], cameras=False),
                ],
                stems=stems,
            )
        ],
        pose_form="matrix",
    )
    long_ref = adapter.scenes(long_root, {"split": "test"})[0]
    long_scene = adapter.load(long_root, long_ref)
    long_times = [pose.time_us for pose in long_scene.agent("0").poses]
    assert long_times[-1] - long_times[0] == 14_600_000


def test_opv2v_still_rejects_a_frame_without_camera_records(tmp_path: Path) -> None:
    from coperceive.adapters.registry import resolve_adapter as resolve

    root = tmp_path / "opv2v"
    write_release(
        root,
        "test",
        [
            SceneSpec(
                "scene-1",
                [
                    AgentTrack("641", poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))], cameras=False),
                    AgentTrack("650", poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))], cameras=False),
                ],
                stems=(0,),
            )
        ],
    )
    report = resolve("opv2v").check(root, {"split": "test"})
    assert report.errors
    assert "no key starts with 'camera'" in report.errors[0]


# --- lidar_pose as a 4x4 matrix (conventions V4R-4, V4R-5). Synthetic matrices only. ---

M = ((1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0))  # the ADR 0012 y reflection


def _one_frame(root: Path, pose: tuple[Vec3, Vec3], boxes: tuple[Box, ...] = ()) -> Path:
    scene = SceneSpec(
        SCENE,
        [
            AgentTrack("0", poses=[pose], boxes=boxes, cameras=False),
            AgentTrack("1", poses=[((0.0, 0.0, 1.9), (0.0, 0.0, 0.0))], cameras=False),
        ],
        stems=(69,),
    )
    write_release(root, "train", [scene], pose_form="matrix")
    return root / "train" / SCENE / "0" / "000069.yaml"


def _set_pose(path: Path, value: object, *, dumper: type[yaml.Dumper] | None = None) -> None:
    record = yaml.safe_load(path.read_text(encoding="utf-8"))
    record["lidar_pose"] = value
    record["true_ego_pos"] = value
    if dumper is None:
        path.write_text(yaml.safe_dump(record, sort_keys=True), encoding="utf-8")
    else:
        path.write_text(yaml.dump(record, Dumper=dumper, sort_keys=True), encoding="utf-8")


def _load(root: Path) -> Scene:
    adapter = resolve_adapter("v2v4real")
    return adapter.load(root, adapter.scenes(root, {"split": "train"})[0])


def _rotation_rows(pose: SE3) -> np.ndarray:
    rotation = pose.translation(0.0, 0.0, 0.0)
    axes = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    return np.array([rotation.apply(axis) for axis in axes]).T


def _expected_world_from_body(matrix: list[list[float]]) -> tuple[np.ndarray, np.ndarray]:
    """``M · T · M`` for the source LiDAR-to-world ``T``: rotation and translation."""
    t = np.array(matrix, dtype=np.float64)
    m = np.array(M)
    return m @ t[:3, :3] @ m, m @ t[:3, 3]


# A tilted, turned pose: roll 7, yaw 33, pitch -4 degrees, so a missing or doubled
# reflection, or a transposed rotation, all show.
TILTED: tuple[Vec3, Vec3] = ((12.5, -40.25, 1.75), (7.0, 33.0, -4.0))


def test_nested_list_4x4_pose_is_lidar_to_world_reflected_once(tmp_path: Path) -> None:
    root = tmp_path / "v2v4real"
    path = _one_frame(root, TILTED)
    record = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert np.array(record["lidar_pose"]).shape == (4, 4)  # nested lists, as written

    pose = _load(root).agent("0").poses[0].world_from_body
    rotation, translation = _expected_world_from_body(pose_matrix(TILTED))
    assert _rotation_rows(pose) == pytest.approx(rotation, abs=1e-12)
    assert (pose.tx, pose.ty, pose.tz) == pytest.approx(tuple(translation), abs=1e-12)
    # Not the unreflected T (no reflection) nor M·T (a reflection of the points only);
    # a second reflection would give back T.
    source = np.array(pose_matrix(TILTED))
    assert not np.allclose(_rotation_rows(pose), source[:3, :3], atol=1e-3)
    assert not np.allclose(_rotation_rows(pose), np.array(M) @ source[:3, :3], atol=1e-3)
    assert pose.ty == pytest.approx(40.25)


def test_numpy_tagged_4x4_pose_loads_without_unsafe_load(tmp_path: Path) -> None:
    root = tmp_path / "v2v4real"
    path = _one_frame(root, TILTED)
    _set_pose(path, np.array(pose_matrix(TILTED), dtype=np.float64), dumper=yaml.Dumper)
    text = path.read_text(encoding="utf-8")
    assert "multiarray._reconstruct" in text  # PyYAML's numpy tag, as in issue #5
    with pytest.raises(yaml.constructor.ConstructorError):
        yaml.safe_load(text)  # plain safe_load refuses it; the dataset loader must not

    pose = _load(root).agent("0").poses[0].world_from_body
    rotation, translation = _expected_world_from_body(pose_matrix(TILTED))
    assert _rotation_rows(pose) == pytest.approx(rotation, abs=1e-12)
    assert (pose.tx, pose.ty, pose.tz) == pytest.approx(tuple(translation), abs=1e-12)


def test_pure_translation_pose_puts_body_frame_boxes_at_their_world_positions(
    tmp_path: Path,
) -> None:
    root = tmp_path / "v2v4real"
    pose = ((100.0, 50.0, 2.0), (0.0, 0.0, 0.0))
    box = Box(651, location=(5.0, -3.0, 0.0), angle=(0.0, 20.0, 0.0), center=(0.0, 0.0, 0.75))
    _one_frame(root, pose, (box,))
    scene = _load(root)
    world = scene.agent("0").poses[0].world_from_body
    assert _rotation_rows(world) == pytest.approx(np.eye(3), abs=1e-12)
    assert (world.tx, world.ty, world.tz) == pytest.approx((100.0, -50.0, 2.0))
    ann = next(a for a in scene.annotations if a.track_id == "651")
    # The box stays in the body frame (V4R-7): source (5, -3, 0.75), reflected in y.
    assert ann.center == pytest.approx((5.0, 3.0, 0.75))
    # Through the pose: source body (5, -3, 0.75) + (100, 50, 2) = world (105, 47, 2.75),
    # reflected in y.
    assert world.apply(ann.center) == pytest.approx((105.0, -47.0, 2.75))


@pytest.mark.parametrize(
    ("matrix", "message"),
    [
        (
            [[1.01, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0, 0, 0, 1]],
            "not orthonormal",
        ),
        (
            [[1.0, 0.2, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0, 0, 0, 1]],
            "not orthonormal",
        ),
        (
            [[1.0, 0.0, 0.0, 0.0], [0.0, -1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0, 0, 0, 1]],
            "determinant",
        ),
        (
            [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0, 0, 1, 1]],
            "last row must be 0 0 0 1",
        ),
        (
            [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0, 0, 0, 2]],
            "last row must be 0 0 0 1",
        ),
        ([[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]], "4x4 matrix"),
        (
            [[[1.0, 0.0], [], 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0, 0, 0, 1]],
            "4x4 matrix",
        ),
        ([10.0, 20.0, 1.9, 0.0, 90.0, 0.0], "flat list of 6 numbers"),
    ],
    ids=[
        "scaled",
        "sheared",
        "reflection",
        "last-row-z",
        "last-row-w",
        "3x4",
        "nested-row",
        "flat-six",
    ],
)
def test_a_pose_that_is_not_a_rigid_4x4_is_refused_naming_the_file(
    tmp_path: Path, matrix: list[object], message: str
) -> None:
    root = tmp_path / "v2v4real"
    path = _one_frame(root, ((0.0, 0.0, 1.9), (0.0, 0.0, 0.0)))
    _set_pose(path, matrix)
    with pytest.raises(BuildError, match=message) as caught:
        _load(root)
    assert f"{SCENE}/0/000069.yaml" in str(caught.value)
    assert "lidar_pose" in str(caught.value)


def test_six_digit_rounding_of_a_real_rotation_is_accepted(tmp_path: Path) -> None:
    """A matrix written with six significant digits per entry stays within tolerance."""
    root = tmp_path / "v2v4real"
    path = _one_frame(root, TILTED)
    rounded = [[float(f"{v:.6g}") for v in row] for row in pose_matrix(TILTED)]
    _set_pose(path, rounded)
    pose = _load(root).agent("0").poses[0].world_from_body
    rotation, _ = _expected_world_from_body(pose_matrix(TILTED))
    assert _rotation_rows(pose) == pytest.approx(rotation, abs=1e-5)
    assert math.isclose(math.hypot(pose.qw, pose.qx, pose.qy, pose.qz), 1.0, abs_tol=1e-12)
