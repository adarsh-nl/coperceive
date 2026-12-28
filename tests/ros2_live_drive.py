# SPDX-License-Identifier: Apache-2.0
"""A small synthetic drive for the live timeline and recording tests: two cars and one
roadside unit whose topics are stamped independently, and a session fed with it directly
(``LiveSession.deliver``, what the ROS 2 client's callback calls). No ROS is involved.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from coperceive.ros2.config import BridgeConfig, parse_config
from coperceive.ros2.detections import DETECTIONS
from coperceive.ros2.live import Limits, LiveSession

from tests.ros2_recording import (
    IMAGE,
    ODOMETRY,
    POINT_CLOUD2,
    POSE_STAMPED,
    Found,
    detections_writer,
    image_writer,
    odometry,
    pose_stamped,
    xyzi_cloud,
)

T0 = 100  # seconds, the header stamps' start
MS = 1_000_000  # nanoseconds in a millisecond
TYPES = {
    "/car1/odom": ODOMETRY,
    "/car1/points": POINT_CLOUD2,
    "/car1/image": IMAGE,
    "/car2/pose": POSE_STAMPED,
    "/car2/points": POINT_CLOUD2,
    "/rsu1/points": POINT_CLOUD2,
    "/car1/boxes": DETECTIONS,
    "/rsu1/objects": DETECTIONS,
}
FRAMES = {"topic": "/car1/points", "tolerance_ms": 40, "max_pose_gap_ms": 120}
QUARTER = (0.0, 0.0, 0.5**0.5, 0.5**0.5)  # ROS order x, y, z, w
Row = tuple[str, str, int, bytes]  # topic, type, receive time in ns, serialised message


def config(
    frames: dict[str, Any] | None = None, *, detector: bool = False, truth: bool = False
) -> BridgeConfig:
    """``detector``: car1 publishes predictions. ``truth``: the roadside unit, whose pose is
    fixed, publishes ground truth boxes."""
    mount = {"translation": [0.5, 0.0, 1.8], "rotation_xyzw": [0, 0, 0, 1]}
    fixed = {"translation": [12.0, -4.0, 6.0], "rotation_xyzw": [0, 0, 0, 1]}
    data: dict[str, Any] = {
        "version": 1,
        "world_frame": "map",
        "agents": [
            {
                "id": "car1",
                "type": "vehicle",
                "pose": {"topic": "/car1/odom", "frame": "world"},
                "point_clouds": [
                    {
                        "topic": "/car1/points",
                        "sensor": "lidar",
                        "frame": "sensor",
                        "body_from_sensor": mount,
                    }
                ],
                "cameras": [
                    {
                        "topic": "/car1/image",
                        "sensor": "front",
                        "frame": "link",
                        "body_from_sensor": mount,
                    }
                ],
            },
            {
                "id": "car2",
                "type": "vehicle",
                "pose": {"topic": "/car2/pose", "frame": "world"},
                "point_clouds": [{"topic": "/car2/points", "sensor": "lidar", "frame": "body"}],
            },
            {
                "id": "rsu1",
                "type": "infrastructure",
                "pose": {"fixed": fixed, "frame": "world"},
                "point_clouds": [{"topic": "/rsu1/points", "sensor": "lidar", "frame": "body"}],
            },
        ],
    }
    if frames is not None:
        data["time"] = {"frames": frames}
    if detector:
        data["agents"][0]["detections"] = [
            {
                "topic": "/car1/boxes",
                "frame": "body",
                "classes": {"car": "car"},
                "source": "single",
                "layout": "vision_msgs_4",
            }
        ]
    if truth:
        data["agents"][2]["detections"] = [
            {
                "topic": "/rsu1/objects",
                "frame": "body",
                "classes": {"car": "car"},
                "ground_truth": True,
                "layout": "vision_msgs_4",
            }
        ]
    return parse_config(data)


def _row(topic: str, at_ms: int, data: bytes) -> Row:
    return topic, TYPES[topic], T0 * 10**9 + at_ms * MS + 3 * MS, data


def _stamp(at_ms: int) -> tuple[int, int]:
    return T0 + at_ms // 1000, at_ms % 1000 * MS


def pose1(at_ms: int) -> Row:
    place = (at_ms / 100, 2.0, 0.0)
    return _row("/car1/odom", at_ms, odometry(*_stamp(at_ms), "map", place, QUARTER))


def pose2(at_ms: int) -> Row:
    place = (20.0, at_ms / 100, 0.5)
    return _row("/car2/pose", at_ms, pose_stamped(*_stamp(at_ms), "map", place))


def sweep(agent: str, at_ms: int, points: int = 2) -> Row:
    cloud = [(1.0 + index, float(at_ms), 3.0, 0.5) for index in range(points)]
    return _row(f"/{agent}/points", at_ms, xyzi_cloud(*_stamp(at_ms), agent, cloud))


def image(at_ms: int) -> Row:
    pixels = bytes((at_ms + value) % 256 for value in range(2 * 3 * 3))
    data = image_writer(*_stamp(at_ms), "camera", pixels, width=3, height=2, encoding="bgr8")
    return _row("/car1/image", at_ms, data.done())


def boxes(
    at_ms: int,
    found: Sequence[Found] = (Found(), Found(center=(9.0, 1.0, 0.5))),
    topic: str = "/car1/boxes",
) -> Row:
    frame = topic.split("/")[1]
    return _row(topic, at_ms, detections_writer(4, *_stamp(at_ms), frame, found).done())


def objects(at_ms: int) -> Row:
    """Ground truth of the roadside unit: two boxes, the first with a track."""
    found = (Found(box_id="7"), Found(center=(-3.0, 2.0, 0.5)))
    return boxes(at_ms, found, "/rsu1/objects")


def after(row: Row, delay_ms: int) -> Row:
    """The same message, received ``delay_ms`` later."""
    topic, kind, receive_ns, data = row
    return topic, kind, receive_ns + delay_ms * MS, data


def drive(steps: int = 6) -> list[Row]:
    """100 ms scans of car1; everything else on its own clock. car2 sends no pose from 250
    to 450 ms, which is wider than ``max_pose_gap_ms``. In the order received."""
    rows: list[Row] = []
    for step in range(steps):
        at = step * 100
        rows += [pose1(at - 10 + 1000), pose1(at + 45 + 1000), sweep("car1", at + 1000)]
        rows += [sweep("car2", at + 1020), sweep("rsu1", at + 1033, 1), image(at + 1008)]
        if not 250 <= at + 30 <= 450:
            rows += [pose2(at + 1030), pose2(at + 1060)]
    return sorted(rows, key=lambda row: row[2])


def live_session(settings: BridgeConfig, limits: Limits | None = None) -> LiveSession:
    """A session whose topics are all subscribed to, with nothing delivered yet."""
    session = LiveSession(settings, limits)
    for name in session.topics:
        session.subscribed(name, TYPES[name])
    session.running()
    return session


def play(session: LiveSession, rows: list[Row]) -> None:
    for topic, _, receive_ns, data in rows:
        session.deliver(topic, data, receive_ns)


def tree(folder: Path) -> dict[str, bytes]:
    """Every file of a folder by its relative path."""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }
