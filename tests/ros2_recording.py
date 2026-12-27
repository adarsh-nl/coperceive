# SPDX-License-Identifier: Apache-2.0
"""A small ENCODER for synthetic ROS 2 recordings, for the tests of ``coperceive.ros2``.

It shares no code with ``coperceive/ros2/cdr.py``: its own alignment loop, one function per
message type, layouts written from the same field tables (docs/design/v02-b10-ros2-bridge.md).
An encoder and a decoder by the same author agree with each other; only a bag recorded by a
real ROS 2 system proves the layouts. Nothing here is real data.
"""

from __future__ import annotations

import sqlite3
import struct
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

POSE_STAMPED = "geometry_msgs/msg/PoseStamped"
ODOMETRY = "nav_msgs/msg/Odometry"
POINT_CLOUD2 = "sensor_msgs/msg/PointCloud2"
IMAGE = "sensor_msgs/msg/Image"
DETECTIONS = "vision_msgs/msg/Detection3DArray"
IDENTITY_XYZW = (0.0, 0.0, 0.0, 1.0)
# (name, offset, datatype, count) rows of a PointCloud2 field table; 7 is FLOAT32.
XYZI_FIELDS = (("x", 0, 7, 1), ("y", 4, 7, 1), ("z", 8, 7, 1), ("intensity", 12, 7, 1))


@dataclass
class Writer:
    """Bytes of one message body. ``lengths`` holds the message offset of every length field."""

    little: bool = True
    pad_byte: int = 0
    body: bytearray = field(default_factory=bytearray)
    lengths: list[int] = field(default_factory=list[int])

    def put(self, code: str, value: float) -> None:
        size = struct.calcsize("=" + code)
        while len(self.body) % size:
            self.body.append(self.pad_byte)
        order = "<" if self.little else ">"
        packed = struct.pack(order + code, value if code in "fd" else int(value))
        self.body += packed

    def length(self, value: int) -> None:
        while len(self.body) % 4:
            self.body.append(self.pad_byte)
        self.lengths.append(4 + len(self.body))
        self.put("I", value)

    def string(self, text: str) -> None:
        raw = text.encode("utf-8") + b"\x00"
        self.length(len(raw))
        self.body += raw

    def doubles(self, values: Sequence[float]) -> None:
        for value in values:
            self.put("d", value)

    def octets(self, data: bytes) -> None:
        self.length(len(data))
        self.body += data

    def header(self, sec: int, nanosec: int, frame_id: str) -> None:
        self.put("i", sec)
        self.put("I", nanosec)
        self.string(frame_id)

    def done(self) -> bytes:
        return bytes([0, 1 if self.little else 0, 0, 0]) + bytes(self.body)


def pose_stamped(
    sec: int,
    nanosec: int,
    frame_id: str,
    position: Sequence[float],
    xyzw: Sequence[float] = IDENTITY_XYZW,
    *,
    little: bool = True,
    pad_byte: int = 0,
) -> bytes:
    writer = Writer(little, pad_byte)
    writer.header(sec, nanosec, frame_id)
    writer.doubles(position)
    writer.doubles(xyzw)
    return writer.done()


def odometry(
    sec: int,
    nanosec: int,
    frame_id: str,
    position: Sequence[float],
    xyzw: Sequence[float] = IDENTITY_XYZW,
    *,
    child_frame_id: str = "base_link",
    little: bool = True,
) -> bytes:
    writer = Writer(little)
    writer.header(sec, nanosec, frame_id)
    writer.string(child_frame_id)
    writer.doubles(position)
    writer.doubles(xyzw)
    writer.doubles([0.5] * 36)  # pose covariance
    writer.doubles([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])  # twist: linear, angular
    writer.doubles([0.25] * 36)  # twist covariance
    return writer.done()


def point_cloud2_writer(
    sec: int,
    nanosec: int,
    frame_id: str,
    data: bytes,
    *,
    width: int,
    height: int = 1,
    fields: Sequence[tuple[str, int, int, int]] = XYZI_FIELDS,
    point_step: int = 16,
    row_step: int | None = None,
    is_bigendian: bool = False,
    is_dense: bool = True,
    little: bool = True,
) -> Writer:
    writer = Writer(little)
    writer.header(sec, nanosec, frame_id)
    writer.put("I", height)
    writer.put("I", width)
    writer.length(len(fields))
    for name, offset, datatype, count in fields:
        writer.string(name)
        writer.put("I", offset)
        writer.put("B", datatype)
        writer.put("I", count)
    writer.put("B", int(is_bigendian))
    writer.put("I", point_step)
    writer.put("I", width * point_step if row_step is None else row_step)
    writer.octets(data)
    writer.put("B", int(is_dense))
    return writer


def xyzi_cloud(
    sec: int, nanosec: int, frame_id: str, points: Sequence[Sequence[float]], *, little: bool = True
) -> bytes:
    """A PointCloud2 of float32 x, y, z, intensity points with no padding."""
    data = b"".join(struct.pack("<4f", *point) for point in points)
    writer = point_cloud2_writer(sec, nanosec, frame_id, data, width=len(points), little=little)
    return writer.done()


def image_writer(
    sec: int,
    nanosec: int,
    frame_id: str,
    data: bytes,
    *,
    width: int,
    height: int,
    encoding: str = "rgb8",
    step: int | None = None,
    is_bigendian: bool = False,
    little: bool = True,
) -> Writer:
    """A sensor_msgs/msg/Image; ``step`` defaults to the bytes of one row of ``data``."""
    writer = Writer(little)
    writer.header(sec, nanosec, frame_id)
    writer.put("I", height)
    writer.put("I", width)
    writer.string(encoding)
    writer.put("B", int(is_bigendian))
    writer.put("I", len(data) // max(height, 1) if step is None else step)
    writer.octets(data)
    return writer


@dataclass(frozen=True)
class Found:
    """One Detection3D to encode. ``results`` holds (class id, score) pairs; ``frame_id`` and
    ``stamp`` of None repeat the message's own."""

    center: Sequence[float] = (1.0, 2.0, 3.0)
    size: Sequence[float] = (4.0, 2.0, 1.5)
    results: Sequence[tuple[str, float]] = (("car", 0.75),)
    xyzw: Sequence[float] = IDENTITY_XYZW
    box_id: str = ""
    tracking: bool = True  # is_tracking of vision_msgs 2
    frame_id: str | None = None
    stamp: tuple[int, int] | None = None


def detections_writer(
    version: int,
    sec: int,
    nanosec: int,
    frame_id: str,
    found: Sequence[Found],
    *,
    little: bool = True,
    cloud_bytes: int = 5,
) -> Writer:
    """A Detection3DArray as ``version`` 1, 2, 3 or 4 of vision_msgs lays it out."""
    writer = Writer(little)
    writer.header(sec, nanosec, frame_id)
    writer.length(len(found))
    for one in found:
        own = (sec, nanosec) if one.stamp is None else one.stamp
        writer.header(*own, frame_id if one.frame_id is None else one.frame_id)
        writer.length(len(one.results))
        for class_id, score in one.results:
            if version == 1:
                writer.put("q", int(class_id))
            else:
                writer.string(class_id)
            writer.put("d", score)
            writer.doubles([9.0] * (7 if version == 1 else 43))  # pose, with 2+ covariance
        writer.doubles(one.center)
        writer.doubles(one.xyzw)
        writer.doubles(one.size)
        if version <= 2:  # source_cloud, one uint8 field a point
            writer.header(sec, nanosec, "cloud")
            writer.put("I", 1)
            writer.put("I", cloud_bytes)
            writer.length(1)
            writer.string("x")
            writer.put("I", 0)
            writer.put("B", 2)
            writer.put("I", 1)
            writer.put("B", 0)
            writer.put("I", 1)
            writer.put("I", cloud_bytes)
            writer.octets(bytes(cloud_bytes))
            writer.put("B", 1)
        if version == 2:
            writer.put("B", int(one.tracking))
        if version >= 2:
            writer.string(one.box_id)
    return writer


def detections_definition(version: int) -> str:
    """The text a recording's message_definitions table holds for Detection3DArray: the root
    type's fields, then each type it uses after a line of = and its name."""
    cloud = "sensor_msgs/PointCloud2 source_cloud\n"
    last = {1: cloud, 2: cloud + "bool is_tracking\nstring tracking_id\n"}
    result = {
        1: "int64 id\nfloat64 score\ngeometry_msgs/Pose pose\n",
        2: "string id\nfloat64 score\ngeometry_msgs/PoseWithCovariance pose\n",
    }
    sections = {
        "std_msgs/Header": "builtin_interfaces/Time stamp\nstring frame_id\n",
        "builtin_interfaces/Time": "int32 sec\nuint32 nanosec\n",
        "vision_msgs/Detection3D": "std_msgs/Header header\n\n# what it may be\n"
        "ObjectHypothesisWithPose[] results\nBoundingBox3D bbox  # the box\n"
        + last.get(version, "string id\n"),
        "vision_msgs/ObjectHypothesisWithPose": result.get(
            version, "ObjectHypothesis hypothesis\ngeometry_msgs/PoseWithCovariance pose\n"
        ),
        "vision_msgs/BoundingBox3D": "geometry_msgs/Pose center\ngeometry_msgs/Vector3 size\n",
        "geometry_msgs/Pose": "Point position\nQuaternion orientation\n",
        "geometry_msgs/Point": "float64 x\nfloat64 y\nfloat64 z\n",
        "geometry_msgs/Quaternion": "float64 x 0\nfloat64 y 0\nfloat64 z 0\nfloat64 w 1\n",
        "geometry_msgs/Vector3": "float64 x\nfloat64 y\nfloat64 z\n",
    }
    if version >= 2:
        sections["geometry_msgs/PoseWithCovariance"] = "Pose pose\nfloat64[36] covariance\n"
    if version >= 3:
        sections["vision_msgs/ObjectHypothesis"] = "string class_id\nfloat64 score\n"
    else:
        sections["sensor_msgs/PointCloud2"] = (
            "std_msgs/Header header\nuint32 height\nuint32 width\nPointField[] fields\n"
            "bool is_bigendian\nuint32 point_step\nuint32 row_step\nuint8[] data\nbool is_dense\n"
        )
        sections["sensor_msgs/PointField"] = (
            "uint8 INT8    = 1\nuint8 UINT8=2\nstring name\nuint32 offset\nuint8 datatype\n"
            "uint32 count\n"
        )
    text = "# A list of boxes.\nstd_msgs/Header header\nDetection3D[] detections\n"
    return text + "".join(f"{'=' * 80}\nMSG: {name}\n{body}" for name, body in sections.items())


def write_bag(
    folder: Path,
    messages: Sequence[tuple[str, str, int, bytes]],
    *,
    metadata: bool = True,
    storage: str = "sqlite3",
    serialization_format: str = "cdr",
    name: str = "recording_0.db3",
    definitions: Sequence[tuple[str, str, str]] | None = None,
) -> Path:
    """A rosbag2-style folder holding ``(topic, type, receive_ns, data)`` rows; returns it.
    ``definitions`` adds the message_definitions table of ROS 2 Iron and later, with these
    (type, encoding, text) rows."""
    folder.mkdir(parents=True)
    connection = sqlite3.connect(folder / name)
    connection.execute(
        "CREATE TABLE topics(id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, "
        "serialization_format TEXT NOT NULL, offered_qos_profiles TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE messages(id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL, "
        "timestamp INTEGER NOT NULL, data BLOB NOT NULL)"
    )
    connection.execute("CREATE INDEX timestamp_idx ON messages (timestamp ASC)")
    if definitions is not None:
        connection.execute(
            "CREATE TABLE message_definitions(id INTEGER PRIMARY KEY, topic_type TEXT NOT NULL, "
            "encoding TEXT NOT NULL, encoded_message_definition TEXT NOT NULL, "
            "type_description_hash TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO message_definitions(topic_type, encoding, encoded_message_definition, "
            "type_description_hash) VALUES (?, ?, ?, '')",
            definitions,
        )
    ids: dict[str, int] = {}
    counts: dict[str, int] = {}
    types: dict[str, str] = {}
    for topic, kind, receive_ns, data in messages:
        if topic not in ids:
            ids[topic] = len(ids) + 1
            types[topic] = kind
            connection.execute(
                "INSERT INTO topics VALUES (?, ?, ?, ?, '')",
                (ids[topic], topic, kind, serialization_format),
            )
        counts[topic] = counts.get(topic, 0) + 1
        connection.execute(
            "INSERT INTO messages(topic_id, timestamp, data) VALUES (?, ?, ?)",
            (ids[topic], receive_ns, data),
        )
    connection.commit()
    connection.close()
    if metadata:
        rows = [
            {
                "topic_metadata": {
                    "name": topic,
                    "type": types[topic],
                    "serialization_format": serialization_format,
                    "offered_qos_profiles": "",
                },
                "message_count": counts[topic],
            }
            for topic in ids
        ]
        information = {
            "version": 5,
            "storage_identifier": storage,
            "relative_file_paths": [name],
            "message_count": len(messages),
            "topics_with_message_count": rows,
            "compression_format": "",
            "compression_mode": "",
        }
        text = yaml.safe_dump({"rosbag2_bagfile_information": information})
        (folder / "metadata.yaml").write_text(text, encoding="utf-8")
    return folder
