# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false
"""JSON frames for the in-app viewer.

The page draws these with three.js. This module does not import a web
framework or a viewer SDK. Point bytes are little-endian float32 ``x, y, z``
in the scene world frame. The scrubber times are the recorded pose times.
Poses are the discrete samples: ``max_gap_us`` is 0, so a time that is not a
sample is omitted rather than interpolated.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from coperceive.diagnostics import annotation_center_world
from coperceive.errors import CoperceiveError
from coperceive.model import Annotation, BoxFrame, Modality, PointCloud, Scene, Sensor
from coperceive.patches.format import BoxKey, row_digest
from coperceive.se3 import SE3
from coperceive.transform import lookup_pose

_BOX_CORNERS = (
    (-1.0, -1.0, -1.0),
    (1.0, -1.0, -1.0),
    (1.0, 1.0, -1.0),
    (-1.0, 1.0, -1.0),
    (-1.0, -1.0, 1.0),
    (1.0, -1.0, 1.0),
    (1.0, 1.0, 1.0),
    (-1.0, 1.0, 1.0),
)
_BOX_EDGES = (
    (0, 1),
    (1, 2),
    (2, 3),
    (3, 0),
    (4, 5),
    (5, 6),
    (6, 7),
    (7, 4),
    (0, 4),
    (1, 5),
    (2, 6),
    (3, 7),
)


def is_hidden_scene_name(name: str) -> bool:
    """Names the viewer and validator must not list.

    ``.partial`` is an import that has not been renamed into place yet.
    """
    return name.startswith(".") or name.endswith(".partial")


def _has_scene_marker(path: Path, *, require_complete: bool) -> bool:
    if not (path / "manifest.json").is_file():
        return False
    if require_complete and not (path / "COMPLETE.json").is_file():
        return False
    return True


def scene_directories(root: Path, *, require_complete: bool = False) -> list[Path]:
    """Scene directories directly under ``root``, in name order.

    ``require_complete`` keeps only directories that have both ``manifest.json``
    and ``COMPLETE.json``, the same pair Rust's ``validate_dataset_root`` requires
    before the desktop app will open a folder.
    """
    if not root.is_dir():
        raise FileNotFoundError(root)
    if is_hidden_scene_name(root.name):
        return []
    if _has_scene_marker(root, require_complete=require_complete):
        return [root]
    found: list[Path] = []
    for child in sorted(root.iterdir(), key=lambda path: path.name):
        if is_hidden_scene_name(child.name) or not child.is_dir():
            continue
        if _has_scene_marker(child, require_complete=require_complete):
            found.append(child)
    return found


def dataset_root_error(root: Path) -> str | None:
    """``None`` when ``root`` matches Rust ``validate_dataset_root``.

    A usable root is an existing directory that is itself a scene, or that
    contains one, and that scene has both ``manifest.json`` and ``COMPLETE.json``.
    """
    if not root.exists():
        return f"Dataset directory does not exist: {root}"
    if not root.is_dir():
        return f"Path is not a directory: {root}"
    if scene_directories(root, require_complete=True):
        return None
    return (
        f"No coperceive scenes in {root}. A scene folder contains manifest.json and COMPLETE.json."
    )


def summarize(scene: Scene) -> dict[str, object]:
    """Agents, sensors, and the pose times a scrubber can select."""
    return {
        "scene_id": scene.scene_id,
        "world_frame": scene.world_frame,
        "clock_unit": scene.clock.unit,
        "agents": [
            {
                "agent_id": agent.agent_id,
                "agent_type": agent.agent_type.value,
                "display_name": agent.display_name,
            }
            for agent in scene.agents
        ],
        "sensors": [
            {
                "sensor_id": sensor.sensor_id,
                "agent_id": sensor.agent_id,
                "modality": sensor.modality.value,
            }
            for sensor in scene.sensors
        ],
        "times_us": list(pose_times(scene)),
        # What the scene carries, so the page can say "no lidar staged" instead of
        # drawing nothing. Whether image files exist is the server's to add.
        "point_sweeps": len(scene.point_clouds),
        "image_rows": len(scene.images),
    }


def pose_times(scene: Scene) -> tuple[int, ...]:
    """Sorted unique pose timestamps. These are the scrubber steps."""
    return tuple(sorted({pose.time_us for agent in scene.agents for pose in agent.poses}))


def frame_document(
    scene: Scene, time_us: int, *, keys: Sequence[BoxKey] | None = None
) -> dict[str, object]:
    """One scrubber step: poses, box lines, and camera frustums. No point bytes.

    Each box carries ``row_digest``, the key that names it in an annotation patch
    (:func:`coperceive.patches.format.row_digest` of its row). ``keys`` is given for a
    patched scene, one per box of ``scene.annotations``
    (:func:`coperceive.patches.apply.apply_patch_with_keys`): each box then carries the
    digest of its row in the unpatched scene, or null and in ``added_by`` the id of the
    edit that added it.

    ``uncalibrated_cameras`` lists the cameras with images but without a focal length (a
    converted ROS 2 recording has none): they have no frustum, and nothing can be projected
    onto their images, but the images themselves can be shown.
    """
    agents: list[dict[str, object]] = []
    for agent in scene.agents:
        try:
            pose = lookup_pose(agent, time_us, max_gap_us=0)
        except CoperceiveError:
            agents.append({"agent_id": agent.agent_id, "pose": None})
            continue
        agents.append({"agent_id": agent.agent_id, "pose": _pose_json(pose)})
    posed = {row["agent_id"] for row in agents if row["pose"] is not None}
    point_sensors: list[dict[str, object]] = []
    for cloud in scene.point_clouds:
        # Without its agent's pose a sweep has no place in the world (world_points refuses it).
        if cloud.time_us != time_us or cloud.agent_id not in posed:
            continue
        point_sensors.append(
            {
                "agent_id": cloud.agent_id,
                "sensor_id": cloud.sensor_id,
                "count": cloud.count,
            }
        )
    return {
        "scene_id": scene.scene_id,
        "time_us": time_us,
        "interpolated": False,
        "agents": agents,
        "boxes": _boxes(scene, time_us, keys),
        "frustums": _frustums(scene, time_us),
        "uncalibrated_cameras": _uncalibrated(scene, time_us, posed),
        "point_sensors": point_sensors,
    }


def image_path(scene: Scene, time_us: int, agent_id: str, sensor_id: str) -> str | None:
    """Relative path recorded for one camera sample, or ``None`` when it is absent."""
    for image in scene.images:
        if image.time_us == time_us and image.agent_id == agent_id and image.sensor_id == sensor_id:
            return image.path
    return None


def frame_points(scene: Scene, time_us: int, agent_id: str, sensor_id: str) -> bytes:
    """World ``x, y, z`` float32 bytes for one sweep. Empty when that sweep is absent."""
    for cloud in scene.point_clouds:
        if cloud.time_us == time_us and cloud.agent_id == agent_id and cloud.sensor_id == sensor_id:
            return world_points(scene, cloud)
    return b""


def world_points(scene: Scene, cloud: PointCloud) -> bytes:
    """The sweep's points in the world, placed by its agent's pose at the sweep's own time."""
    pose = lookup_pose(scene.agent(cloud.agent_id), cloud.time_us, max_gap_us=0)
    sensor = scene.sensor(cloud.agent_id, cloud.sensor_id)
    return points_to_world(cloud.xyz_i_f32, pose.compose(sensor.body_from_sensor))


def points_to_world(xyz_i_f32: bytes, world_from_sensor: SE3) -> bytes:
    """Map sensor-frame ``x, y, z, intensity`` bytes into world ``x, y, z``.

    Vectorised over the sweep with exactly the arithmetic of ``SE3.apply``
    (``q·(0,p)·q̄ + t`` in float64, then float32), so the bytes are the same as a
    point-by-point loop, about fifty times faster: a 56 000-point sweep was ~60 ms
    of CPU per request, the limit of playback over the cluster link.
    """
    if not xyz_i_f32:
        return b""
    xyz = np.frombuffer(xyz_i_f32, dtype="<f4").reshape(-1, 4)[:, :3].astype(np.float64)
    px, py, pz = xyz[:, 0], xyz[:, 1], xyz[:, 2]
    aw, ax, ay, az = (
        world_from_sensor.qw,
        world_from_sensor.qx,
        world_from_sensor.qy,
        world_from_sensor.qz,
    )
    # m = q * (0, p)
    mw = aw * 0.0 - ax * px - ay * py - az * pz
    mx = aw * px + ax * 0.0 + ay * pz - az * py
    my = aw * py - ax * pz + ay * 0.0 + az * px
    mz = aw * pz + ax * py - ay * px + az * 0.0
    # r = m * conj(q), conj(q) = (aw, -ax, -ay, -az)
    cw, cx, cy, cz = aw, -ax, -ay, -az
    rx = mw * cx + mx * cw + my * cz - mz * cy
    ry = mw * cy - mx * cz + my * cw + mz * cx
    rz = mw * cz + mx * cy - my * cx + mz * cw
    out = np.empty((len(xyz), 3), dtype="<f4")
    out[:, 0] = rx + world_from_sensor.tx
    out[:, 1] = ry + world_from_sensor.ty
    out[:, 2] = rz + world_from_sensor.tz
    return out.tobytes()


def fov_y_rad(sensor: Sensor) -> float | None:
    """Vertical field of view from the pinhole. ``None`` when it cannot be formed."""
    if sensor.modality is not Modality.CAMERA:
        return None
    if sensor.fy is None or sensor.cy is None or sensor.fy == 0.0:
        return None
    return 2.0 * math.atan(sensor.cy / sensor.fy)


def _frustums(scene: Scene, time_us: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    # Which cameras recorded an image at this sample: the viewer hides a camera's
    # image plane where there is none, instead of leaving the last one in place.
    imaged = {
        (image.agent_id, image.sensor_id) for image in scene.images if image.time_us == time_us
    }
    for sensor in scene.sensors:
        fov = fov_y_rad(sensor)
        if fov is None:
            continue
        try:
            pose = lookup_pose(scene.agent(sensor.agent_id), time_us, max_gap_us=0)
        except CoperceiveError:
            continue
        world_from_sensor = pose.compose(sensor.body_from_sensor)
        aspect = _aspect(sensor)
        rows.append(
            {
                "agent_id": sensor.agent_id,
                "sensor_id": sensor.sensor_id,
                "pose": _pose_json(world_from_sensor),
                "fov_y_rad": fov,
                "aspect": aspect,
                "image_width_px": sensor.image_width_px,
                "image_height_px": sensor.image_height_px,
                "fx": sensor.fx,
                "fy": sensor.fy,
                "cx": sensor.cx,
                "cy": sensor.cy,
                "has_image": (sensor.agent_id, sensor.sensor_id) in imaged,
            }
        )
    return rows


def _uncalibrated(scene: Scene, time_us: int, posed: set[object]) -> list[dict[str, object]]:
    imaged: dict[tuple[str, str], bool] = {}  # camera -> it has an image at this step
    for image in scene.images:
        key = (image.agent_id, image.sensor_id)
        imaged[key] = imaged.get(key, False) or image.time_us == time_us
    return [
        {
            "agent_id": sensor.agent_id,
            "sensor_id": sensor.sensor_id,
            "image_width_px": sensor.image_width_px,
            "image_height_px": sensor.image_height_px,
            "has_image": imaged[(sensor.agent_id, sensor.sensor_id)],
        }
        for sensor in scene.sensors
        if sensor.modality is Modality.CAMERA
        and (sensor.agent_id, sensor.sensor_id) in imaged
        and sensor.agent_id in posed
        and fov_y_rad(sensor) is None
    ]


def _aspect(sensor: Sensor) -> float:
    if sensor.image_width_px is not None and sensor.image_height_px is not None:
        return sensor.image_width_px / sensor.image_height_px
    if sensor.cx is not None and sensor.cy is not None and sensor.cy != 0.0:
        return sensor.cx / sensor.cy
    return 1.0


def _boxes(scene: Scene, time_us: int, keys: Sequence[BoxKey] | None) -> list[dict[str, object]]:
    if keys is None:
        return [
            {**_box_json(scene, ann), "row_digest": row_digest(ann)}
            for ann in scene.annotations
            if ann.time_us == time_us
        ]
    return [
        {**_box_json(scene, ann), "row_digest": key.row, "added_by": key.added_by}
        for ann, key in zip(scene.annotations, keys, strict=True)
        if ann.time_us == time_us
    ]


def _box_json(scene: Scene, ann: Annotation) -> dict[str, object]:
    center = annotation_center_world(scene, ann, max_gap_us=0)
    rotation = _world_rotation(scene, ann)
    return {
        "agent_id": ann.agent_id,
        "track_id": ann.track_id,
        "category": ann.category,
        "center": [center[0], center[1], center[2]],
        "size_lwh": [ann.size_lwh[0], ann.size_lwh[1], ann.size_lwh[2]],
        "pose": _pose_json(rotation.translation(center[0], center[1], center[2])),
        "lines": _box_lines(center, ann.size_lwh, rotation),
    }


def _world_rotation(scene: Scene, ann: Annotation) -> SE3:
    if ann.frame is BoxFrame.WORLD:
        rotation = ann.box_from_rpy
        return SE3(rotation.qw, rotation.qx, rotation.qy, rotation.qz, 0.0, 0.0, 0.0)
    pose = lookup_pose(scene.agent(ann.agent_id), ann.time_us, max_gap_us=0)
    composed = pose.compose(ann.box_from_rpy)
    return SE3(composed.qw, composed.qx, composed.qy, composed.qz, 0.0, 0.0, 0.0)


def _box_lines(
    center: tuple[float, float, float],
    size: tuple[float, float, float],
    rotation: SE3,
) -> list[float]:
    corners: list[tuple[float, float, float]] = []
    for sx, sy, sz in _BOX_CORNERS:
        local = (sx * size[0] * 0.5, sy * size[1] * 0.5, sz * size[2] * 0.5)
        rotated = rotation.apply(local)
        corners.append((rotated[0] + center[0], rotated[1] + center[1], rotated[2] + center[2]))
    lines: list[float] = []
    for start, end in _BOX_EDGES:
        lines.extend(corners[start])
        lines.extend(corners[end])
    return lines


box_lines = _box_lines  # public name for coperceive.evalview; same 24-vertex edge list


def _pose_json(pose: SE3) -> dict[str, object]:
    return {
        "qw": pose.qw,
        "qx": pose.qx,
        "qy": pose.qy,
        "qz": pose.qz,
        "tx": pose.tx,
        "ty": pose.ty,
        "tz": pose.tz,
    }
