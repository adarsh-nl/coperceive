# SPDX-License-Identifier: Apache-2.0
"""``coperceive ros2 convert``: the rosbag2 SQLite reader, the CDR decoder, the topic
configuration and the conversion to a scene.

Every recording here is synthetic, built by the encoder in ``tests/ros2_recording.py``. That
encoder and the decoder were written by the same author from the same field tables, so
these tests show that the two agree and that malformed input is refused; they do not show
that the layouts match what a real ROS 2 system records.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import random
import sqlite3
import struct
import subprocess
import sys
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from coperceive.cli import main
from coperceive.model import AgentType, Modality
from coperceive.ros2 import cdr
from coperceive.ros2.bag import BagError, connect, open_bag
from coperceive.ros2.config import (
    BridgeConfig,
    ConfigError,
    load_config,
    parse_config,
    wxyz_from_ros,
)
from coperceive.ros2.convert import (
    MAX_POINT_STEP,
    ConvertError,
    Unconvertible,
    Window,
    convert,
    format_report,
    image_png,
    points_from_cloud,
    pose_from_ros,
    stamp_us,
)
from coperceive.se3 import SE3
from coperceive.store import read_scene
from coperceive.validate import validate_root
from coperceive.viewdata import image_path
from PIL import Image

from tests.ros2_recording import (
    IMAGE,
    ODOMETRY,
    POINT_CLOUD2,
    POSE_STAMPED,
    Writer,
    image_writer,
    odometry,
    point_cloud2_writer,
    pose_stamped,
    write_bag,
    xyzi_cloud,
)

Row = tuple[str, str, int, bytes]
S = math.sqrt(0.5)
YAW90 = (0.0, 0.0, S, S)  # ROS order x, y, z, w
T0 = 100  # seconds
MS = 1_000_000  # nanoseconds in a millisecond
POINTS = ((1.0, 2.0, 3.0, 0.5), (4.0, 5.0, 6.0, 0.25), (-1.0, -2.0, -3.0, 1.0))


def _stamp(ms: int) -> tuple[int, int]:
    return T0 + ms // 1000, (ms % 1000) * MS


def _us(ms: int) -> int:
    return T0 * 1_000_000 + ms * 1000


def _receive(ms: int) -> int:
    return (T0 * 1000 + ms + 7) * MS  # recorded 7 ms after it was stamped


def _odom(ms: int, position: tuple[float, float, float], xyzw: Any = YAW90) -> Row:
    data = odometry(*_stamp(ms), "map", position, xyzw)
    return ("/car1/odom", ODOMETRY, _receive(ms), data)


def _pose2(ms: int, position: tuple[float, float, float], frame_id: str = "map") -> Row:
    data = pose_stamped(*_stamp(ms), frame_id, position)
    return ("/car2/pose", POSE_STAMPED, _receive(ms), data)


def _cloud(topic: str, ms: int, points: Any = POINTS) -> Row:
    return (topic, POINT_CLOUD2, _receive(ms), xyzi_cloud(*_stamp(ms), "lidar", points))


def _config() -> dict[str, Any]:
    mount = {"translation": [0.0, 0.0, 1.8], "rotation_xyzw": [0.0, 0.0, 0.0, 1.0]}
    car1_cloud = {
        "topic": "/car1/points",
        "sensor": "lidar",
        "frame": "sensor",
        "body_from_sensor": mount,
    }
    car2_cloud = {"topic": "/car2/points", "sensor": "top", "frame": "body"}
    return {
        "version": 1,
        "world_frame": "map",
        "agents": [
            {
                "id": "car1",
                "type": "vehicle",
                "pose": {"topic": "/car1/odom", "frame": "world"},
                "point_clouds": [car1_cloud],
            },
            {
                "id": "car2",
                "type": "vehicle",
                "pose": {"topic": "/car2/pose", "frame": "world"},
                "point_clouds": [car2_cloud],
            },
        ],
    }


def _frames(topic: str, tolerance_ms: float, max_pose_gap_ms: float) -> dict[str, Any]:
    frames = {"topic": topic, "tolerance_ms": tolerance_ms, "max_pose_gap_ms": max_pose_gap_ms}
    return {"frames": frames}


def _standard_rows() -> list[Row]:
    rows: list[Row] = []
    for k in range(5):
        rows.append(_odom(100 * k, (float(k), 2.0, 0.0)))
        rows.append(_pose2(100 * k, (10.0, float(k), 0.5)))
        rows.append(_cloud("/car1/points", 100 * k))
        rows.append(_cloud("/car2/points", 100 * k, POINTS[:2]))
    rows.append(("/tf", "tf2_msgs/msg/TFMessage", 1, b"\x00\x01\x00\x00"))
    rows.append(("/car1/image", "sensor_msgs/msg/Image", 2, b"\x00\x01\x00\x00"))
    rows.append(("/car3/odom", ODOMETRY, 3, odometry(0, 0, "map", (0.0, 0.0, 0.0))))
    return rows


def _run(
    tmp_path: Path, rows: list[Row], config: dict[str, Any] | None = None
) -> tuple[Path, BridgeConfig, Path]:
    """A recording, its parsed configuration and a free output path under ``tmp_path``."""
    folder = write_bag(tmp_path / "recording", rows)
    return folder, parse_config(_config() if config is None else config), tmp_path / "yard-run"


def _balanced(report: Any) -> None:
    for row in report.topics.values():
        assert row.read == row.converted + sum(row.skipped.values()), row.name


# --- CDR decoder ---------------------------------------------------------------------


@pytest.mark.parametrize("little", [True, False])
@pytest.mark.parametrize("lead", range(9))
def test_each_primitive_is_aligned_from_the_start_of_the_body(lead: int, little: bool) -> None:
    writer = Writer(little, pad_byte=0xEE)  # padding is skipped, whatever it holds
    for index in range(lead):
        writer.put("B", index + 1)
    writer.put("I", 0xDEADBEEF)
    writer.put("B", 9)
    writer.put("d", -2.5)
    writer.put("B", 8)
    writer.put("i", -7)
    writer.string("ab")
    writer.doubles([1.5, 2.5])
    reader = cdr.Reader(writer.done())
    assert [reader.u8("lead") for _ in range(lead)] == list(range(1, lead + 1))
    assert reader.u32("u32") == 0xDEADBEEF
    assert reader.u8("u8") == 9
    assert reader.f64s(1, "f64") == (-2.5,)
    assert reader.u8("u8") == 8
    assert reader.i32("i32") == -7
    assert reader.string("string") == "ab"
    assert reader.f64s(2, "f64s") == (1.5, 2.5)
    reader.finish()


@pytest.mark.parametrize("little", [True, False])
@pytest.mark.parametrize("frame_id", ["", "m", "map", "odom", "a/b/c/d", "x" * 9])
def test_a_pose_decodes_after_a_string_of_any_length(frame_id: str, little: bool) -> None:
    position, xyzw = (1.25, -2.5, 3.75), (0.1, 0.2, 0.3, 0.4)
    data = pose_stamped(-3, 999_999_999, frame_id, position, xyzw, little=little, pad_byte=0xEE)
    message = cdr.decode(POSE_STAMPED, data)
    assert isinstance(message, cdr.PoseMessage)
    assert message.header == cdr.Header(-3, 999_999_999, frame_id)
    assert (message.position, message.orientation_xyzw) == (position, xyzw)
    same = cdr.decode(ODOMETRY, odometry(-3, 999_999_999, frame_id, position, xyzw, little=little))
    assert same == message  # covariances and twist are passed over


@pytest.mark.parametrize("little", [True, False])
def test_a_point_cloud_decodes_field_by_field(little: bool) -> None:
    fields = (("x", 0, 7, 1), ("y", 8, 8, 1), ("intensity", 20, 4, 1), ("ring", 22, 2, 3))
    writer = point_cloud2_writer(
        7,
        8,
        "lidar_top",
        bytes(range(50)),
        width=1,
        height=2,
        fields=fields,
        point_step=25,
        row_step=25,
        is_bigendian=True,
        is_dense=False,
        little=little,
    )
    message = cdr.decode(POINT_CLOUD2, writer.done())
    assert isinstance(message, cdr.PointCloud2)
    assert message.header == cdr.Header(7, 8, "lidar_top")
    assert (message.height, message.width) == (2, 1)
    assert message.fields == tuple(cdr.PointField(*row) for row in fields)
    assert (message.is_bigendian, message.is_dense) == (True, False)
    assert (message.point_step, message.row_step, message.data) == (25, 25, bytes(range(50)))


def test_an_empty_string_may_leave_out_its_nul() -> None:
    writer = Writer()
    writer.put("i", 1)
    writer.put("I", 2)
    writer.put("I", 0)  # a length of zero: no bytes follow
    writer.doubles([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])
    message = cdr.decode(POSE_STAMPED, writer.done())
    assert message.header.frame_id == ""


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        (struct.pack("<I", 3) + b"abc", "does not end with NUL"),
        (struct.pack("<I", 3) + b"\xff\xfe\x00", "not UTF-8"),
        (struct.pack("<I", cdr.MAX_STRING_BYTES + 2) + bytes(cdr.MAX_STRING_BYTES + 2), "limit"),
        (struct.pack("<I", 9) + b"ab\x00", "needs 9 bytes, 3 remain"),
    ],
)
def test_a_bad_string_is_refused(raw: bytes, match: str) -> None:
    with pytest.raises(cdr.CdrError, match=match):
        cdr.Reader(b"\x00\x01\x00\x00" + raw).string("frame_id")


@pytest.mark.parametrize("head", [b"\x00\x02\x00\x00", b"\x00\x07\x00\x00", b"\x01\x00\x00\x00"])
def test_only_plain_cdr_is_read(head: bytes) -> None:
    body = pose_stamped(1, 2, "map", (0.0, 0.0, 0.0))[4:]
    assert cdr.decode(POSE_STAMPED, b"\x00\x01\x00\x00" + body)
    with pytest.raises(cdr.CdrError, match="is not plain CDR"):
        cdr.decode(POSE_STAMPED, head + body)
    with pytest.raises(cdr.CdrError, match="shorter than the 4-byte encapsulation header"):
        cdr.decode(POSE_STAMPED, head[:3])


def _valid_messages() -> list[tuple[str, Writer]]:
    pose = Writer()
    pose.header(1, 2, "map")
    pose.doubles([1.0, 2.0, 3.0, 0.0, 0.0, 0.0, 1.0])
    odom = Writer(little=False)
    odom.header(1, 2, "map")
    odom.string("base_link")
    odom.doubles([0.5] * 85)
    data = b"".join(struct.pack("<4f", *point) for point in POINTS)
    cloud = point_cloud2_writer(1, 2, "lidar", data, width=3)
    picture = image_writer(1, 2, "camera", bytes(range(18)), width=2, height=3, little=False)
    return [(POSE_STAMPED, pose), (ODOMETRY, odom), (POINT_CLOUD2, cloud), (IMAGE, picture)]


@pytest.mark.parametrize(("type_name", "writer"), _valid_messages())
def test_every_truncation_is_refused(type_name: str, writer: Writer) -> None:
    whole = writer.done()
    cdr.decode(type_name, whole)
    for cut in range(len(whole)):
        with pytest.raises(cdr.CdrError):
            cdr.decode(type_name, whole[:cut])


@pytest.mark.parametrize(("type_name", "writer"), _valid_messages())
def test_a_lying_length_field_is_refused(type_name: str, writer: Writer) -> None:
    whole = writer.done()
    order = "<" if writer.little else ">"
    assert writer.lengths
    for offset in writer.lengths:
        for lie in (0xFFFFFFFF, 0x7FFFFFFF, len(whole) - offset, len(whole)):
            changed = bytearray(whole)
            struct.pack_into(order + "I", changed, offset, lie)
            with pytest.raises(cdr.CdrError):
                cdr.decode(type_name, bytes(changed))


@pytest.mark.parametrize(("type_name", "writer"), _valid_messages())
def test_changed_bytes_are_decoded_or_refused_and_nothing_else(
    type_name: str, writer: Writer
) -> None:
    whole = writer.done()
    rng = random.Random(20261222)
    for _ in range(400):
        changed = bytearray(whole)
        for _ in range(rng.randint(1, 4)):
            changed[rng.randrange(4, len(changed))] = rng.randrange(256)
        try:
            cdr.decode(type_name, bytes(changed))
        except cdr.CdrError:
            pass


def test_the_field_table_has_a_limit_and_trailing_bytes_are_refused() -> None:
    many = [(f"f{index}", 0, 7, 1) for index in range(cdr.MAX_POINT_FIELDS + 1)]
    writer = point_cloud2_writer(1, 2, "lidar", b"", width=0, fields=many)
    with pytest.raises(cdr.CdrError, match="more than the limit 256"):
        cdr.decode(POINT_CLOUD2, writer.done())
    whole = pose_stamped(1, 2, "map", (0.0, 0.0, 0.0))
    assert cdr.decode(POSE_STAMPED, whole + bytes(cdr.MAX_TRAILING_BYTES))
    with pytest.raises(cdr.CdrError, match="follow the last field"):
        cdr.decode(POSE_STAMPED, whole + bytes(cdr.MAX_TRAILING_BYTES + 1))


# --- poses and times -----------------------------------------------------------------


def _message(xyzw: tuple[float, float, float, float]) -> cdr.PoseMessage:
    return cdr.PoseMessage(cdr.Header(0, 0, "map"), (10.0, 2.0, 0.0), xyzw)


def _near(got: tuple[float, float, float], want: tuple[float, float, float]) -> bool:
    return all(math.isclose(a, b, abs_tol=1e-12) for a, b in zip(got, want, strict=True))


def test_a_quarter_turn_about_each_axis_lands_where_ros_says() -> None:
    """Right-handed, x forward, y left, z up. A swapped order or a flipped sign fails here."""
    about_x = pose_from_ros(_message((S, 0.0, 0.0, S)))
    about_y = pose_from_ros(_message((0.0, S, 0.0, S)))
    about_z = pose_from_ros(_message((0.0, 0.0, S, S)))
    origin = (10.0, 2.0, 0.0)
    assert _near(about_x.apply((0.0, 1.0, 0.0)), (origin[0], origin[1], origin[2] + 1.0))
    assert _near(about_x.apply((1.0, 0.0, 0.0)), (origin[0] + 1.0, origin[1], origin[2]))
    assert _near(about_y.apply((1.0, 0.0, 0.0)), (origin[0], origin[1], origin[2] - 1.0))
    assert _near(about_y.apply((0.0, 0.0, 1.0)), (origin[0] + 1.0, origin[1], origin[2]))
    assert _near(about_z.apply((1.0, 0.0, 0.0)), (origin[0], origin[1] + 1.0, origin[2]))
    assert _near(about_z.apply((0.0, 1.0, 0.0)), (origin[0] - 1.0, origin[1], origin[2]))
    # The worked example of the design note: yaw +90 degrees at (10, 2, 0).
    assert (about_z.qw, about_z.qx, about_z.qy) == (pytest.approx(S), 0.0, 0.0)
    assert about_z.qz == pytest.approx(S)


def test_a_general_rotation_equals_the_scene_formats_roll_pitch_yaw() -> None:
    """ROS x, y, z, w built here by hand for roll 10, pitch 20, yaw 30 degrees."""
    roll, pitch, yaw = (math.radians(angle) / 2.0 for angle in (10.0, 20.0, 30.0))
    cr, sr, cp, sp, cy, sy = (
        math.cos(roll),
        math.sin(roll),
        math.cos(pitch),
        math.sin(pitch),
        math.cos(yaw),
        math.sin(yaw),
    )
    x = sr * cp * cy - cr * sp * sy
    y = cr * sp * cy + sr * cp * sy
    z = cr * cp * sy - sr * sp * cy
    w = cr * cp * cy + sr * sp * sy
    pose = pose_from_ros(_message((x, y, z, w)))
    want = SE3.from_rpy_deg(10.0, 20.0, 30.0).translation(10.0, 2.0, 0.0)
    assert pose.almost_equal(want, abs_tol=1e-12)
    wrong_order = SE3(x, y, z, w, 10.0, 2.0, 0.0)  # x, y, z, w read as w, x, y, z
    assert not wrong_order.almost_equal(want, abs_tol=1e-3)


def test_a_quaternion_that_is_not_a_rotation_is_refused_not_repaired() -> None:
    assert wxyz_from_ros(0.0, 0.0, 0.0, 0.0) is None  # all zeros: not a rotation
    assert wxyz_from_ros(0.0, 0.0, 0.0, 1.01) is None
    assert wxyz_from_ros(0.0, 0.0, math.nan, 1.0) is None
    assert wxyz_from_ros(0.0, 0.0, 0.0, 1.0005) == pytest.approx((1.0, 0.0, 0.0, 0.0))
    with pytest.raises(Unconvertible, match="unit quaternion"):
        pose_from_ros(_message((0.0, 0.0, 0.0, 0.0)))
    bad = cdr.PoseMessage(cdr.Header(0, 0, "map"), (math.inf, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))
    with pytest.raises(Unconvertible, match="position"):
        pose_from_ros(bad)


def test_times_are_microseconds_from_sec_and_nanosec() -> None:
    def header(sec: int, nanosec: int) -> cdr.Header:
        return cdr.Header(sec, nanosec, "map")

    assert stamp_us(header(1_700_000_000, 123_456_789), 5, "header") == 1_700_000_000_123_456
    assert stamp_us(header(1, 999), 5, "header") == 1_000_000  # below a microsecond: dropped
    assert stamp_us(header(-2, 500_000_000), 5, "header") == -1_500_000
    assert stamp_us(header(0, 0), 5_000, "header") == 0  # never replaced unless asked
    assert stamp_us(header(0, 0), 5_999, "header_or_receive") == 5
    assert stamp_us(header(3, 0), 5_999, "header_or_receive") == 3_000_000
    assert stamp_us(header(3, 0), 5_999, "receive") == 5
    assert stamp_us(header(3, 1_000_000_000), 5_999, "header") is None


# --- point clouds --------------------------------------------------------------------


def _cloud_message(
    data: bytes,
    fields: tuple[tuple[str, int, int, int], ...],
    point_step: int,
    *,
    width: int,
    height: int = 1,
    row_step: int | None = None,
    is_bigendian: bool = False,
    is_dense: bool = True,
) -> cdr.PointCloud2:
    return cdr.PointCloud2(
        cdr.Header(0, 0, "lidar"),
        height,
        width,
        tuple(cdr.PointField(*row) for row in fields),
        is_bigendian,
        point_step,
        width * point_step if row_step is None else row_step,
        data,
        is_dense,
    )


def _floats(blob: bytes) -> list[tuple[float, ...]]:
    return [struct.unpack_from("<4f", blob, offset) for offset in range(0, len(blob), 16)]


def test_a_big_endian_cloud_with_padding_between_fields() -> None:
    fields = (("x", 1, 7, 1), ("z", 9, 7, 1), ("y", 16, 8, 1), ("intensity", 26, 4, 1))
    data = b""
    for x, y, z, intensity in ((1.5, 2.5, 3.5, 7), (-4.0, 5.0, -6.0, 65535)):
        point = bytearray(b"\xaa" * 30)
        struct.pack_into(">f", point, 1, x)
        struct.pack_into(">f", point, 9, z)
        struct.pack_into(">d", point, 16, y)
        struct.pack_into(">H", point, 26, intensity)
        data += bytes(point)
    message = _cloud_message(data, fields, 30, width=2, is_bigendian=True)
    blob, kept, dropped = points_from_cloud(message)
    assert (kept, dropped) == (2, 0)
    assert _floats(blob) == [(1.5, 2.5, 3.5, 7.0), (-4.0, 5.0, -6.0, 65535.0)]
    little = b"".join(struct.pack("<3f", *point) for point in ((1.0, 2.0, 3.0), (4.0, 5.0, 6.0)))
    xyz = (("x", 0, 7, 1), ("y", 4, 7, 1), ("z", 8, 7, 1))
    blob, kept, _ = points_from_cloud(_cloud_message(little, xyz, 12, width=2))
    assert _floats(blob) == [(1.0, 2.0, 3.0, 0.0), (4.0, 5.0, 6.0, 0.0)]  # no intensity: 0


def test_rows_with_padding_and_every_intensity_type() -> None:
    xyz = (("x", 0, 7, 1), ("y", 4, 7, 1), ("z", 8, 7, 1))
    for datatype, code, value in (
        (1, "b", -5),
        (2, "B", 200),
        (3, "h", -300),
        (4, "H", 60000),
        (5, "i", -70000),
        (6, "I", 16_000_000),
        (7, "f", 0.5),
        (8, "d", 0.25),
    ):
        point = struct.pack("<3f", 1.0, 2.0, 3.0) + struct.pack("<" + code, value)
        step = len(point)
        row = point + point + b"\xbb" * 5  # two points, then five bytes of row padding
        fields = (*xyz, ("intensity", 12, datatype, 1))
        message = _cloud_message(row * 3, fields, step, width=2, height=3, row_step=len(row))
        blob, kept, dropped = points_from_cloud(message)
        assert (kept, dropped) == (6, 0)
        assert _floats(blob) == [(1.0, 2.0, 3.0, float(value))] * 6


@pytest.mark.parametrize("is_dense", [False, True])
def test_points_that_are_not_finite_are_left_out_and_counted(is_dense: bool) -> None:
    fields = (("x", 0, 8, 1), ("y", 8, 8, 1), ("z", 16, 8, 1), ("intensity", 24, 7, 1))
    points = (
        (1.0, 2.0, 3.0, 0.5),
        (math.nan, 2.0, 3.0, 0.5),
        (1.0, math.inf, 3.0, 0.5),
        (1.0, 2.0, -math.inf, 0.5),
        (1e300, 2.0, 3.0, 0.5),  # finite as float64, not as float32
        (4.0, 5.0, 6.0, math.nan),  # intensity alone: the point stays, intensity 0
    )
    data = b"".join(struct.pack("<3df", *point) + bytes(4) for point in points)
    message = _cloud_message(data, fields, 32, width=6, is_dense=is_dense)
    blob, kept, dropped = points_from_cloud(message)
    assert (kept, dropped) == (2, 4)
    assert _floats(blob) == [(1.0, 2.0, 3.0, 0.5), (4.0, 5.0, 6.0, 0.0)]
    only_bad = struct.pack("<3df", math.nan, 0.0, 0.0, 1.0) + bytes(4)
    assert points_from_cloud(_cloud_message(only_bad, fields, 32, width=1)) == (b"", 0, 1)


def test_an_empty_cloud_is_an_empty_sweep() -> None:
    xyz = (("x", 0, 7, 1), ("y", 4, 7, 1), ("z", 8, 7, 1))
    assert points_from_cloud(_cloud_message(b"", xyz, 12, width=0)) == (b"", 0, 0)
    assert points_from_cloud(_cloud_message(b"", xyz, 12, width=5, height=0)) == (b"", 0, 0)


XYZ = (("x", 0, 7, 1), ("y", 4, 7, 1), ("z", 8, 7, 1))


@pytest.mark.parametrize(
    ("fields", "step", "width", "height", "row_step", "size", "match"),
    [
        ((("x", 0, 7, 1), ("y", 4, 7, 1)), 12, 1, 1, None, 12, "0 fields named z"),
        ((*XYZ, ("x", 0, 7, 1)), 12, 1, 1, None, 12, "2 fields named x"),
        ((("x", 0, 5, 1), *XYZ[1:]), 12, 1, 1, None, 12, "field x has a datatype"),
        ((*XYZ, ("intensity", 0, 9, 1)), 12, 1, 1, None, 12, "field intensity has a datatype"),
        ((("x", 0, 7, 3), *XYZ[1:]), 12, 1, 1, None, 12, "field x has a datatype or count"),
        ((*XYZ[:2], ("z", 9, 7, 1)), 12, 1, 1, None, 12, "field z ends after point_step"),
        ((*XYZ[:2], ("z", 0xFFFFFFFF, 7, 1)), 12, 1, 1, None, 12, "field z ends after"),
        (XYZ, 0, 1, 1, None, 12, "field x ends after point_step"),
        (XYZ, 12, 2, 1, None, 23, "do not fit the data"),
        (XYZ, 12, 2, 2, 23, 48, "do not fit the data"),
        (XYZ, 12, 2, 2, 30, 53, "do not fit the data"),
        (XYZ, 12, 0xFFFFFFFF, 0xFFFFFFFF, None, 48, "do not fit the data"),
        (XYZ, 12, 1, 0xFFFFFFFF, 12, 48, "do not fit the data"),
        (XYZ, 8192, 1, 1, None, 8192, "point_step is more than the limit 4096"),
    ],
)
def test_a_cloud_whose_numbers_do_not_fit_its_data_is_refused(
    fields: tuple[tuple[str, int, int, int], ...],
    step: int,
    width: int,
    height: int,
    row_step: int | None,
    size: int,
    match: str,
) -> None:
    message = _cloud_message(
        bytes(size), fields, step, width=width, height=height, row_step=row_step
    )
    with pytest.raises(Unconvertible, match=match):
        points_from_cloud(message)


def test_the_decoder_limits_hold_at_their_exact_values() -> None:
    def text(characters: int) -> bytes:
        raw = b"a" * characters + b"\x00"
        return b"\x00\x01\x00\x00" + struct.pack("<I", len(raw)) + raw

    longest = cdr.Reader(text(cdr.MAX_STRING_BYTES)).string("frame_id")
    assert longest == "a" * cdr.MAX_STRING_BYTES
    with pytest.raises(cdr.CdrError, match="is 4098 bytes, more than the limit 4096"):
        cdr.Reader(text(cdr.MAX_STRING_BYTES + 1)).string("frame_id")
    most = [(f"f{index}", 0, 7, 1) for index in range(cdr.MAX_POINT_FIELDS)]
    writer = point_cloud2_writer(1, 2, "lidar", b"", width=0, fields=most)
    message = cdr.decode(POINT_CLOUD2, writer.done())
    assert isinstance(message, cdr.PointCloud2) and len(message.fields) == cdr.MAX_POINT_FIELDS
    widest = _cloud_message(bytes(MAX_POINT_STEP), XYZ, MAX_POINT_STEP, width=1)
    assert points_from_cloud(widest) == (bytes(16), 1, 0)
    too_wide = _cloud_message(bytes(MAX_POINT_STEP + 1), XYZ, MAX_POINT_STEP + 1, width=1)
    with pytest.raises(Unconvertible, match="point_step is more than the limit 4096"):
        points_from_cloud(too_wide)


def test_random_field_tables_are_converted_or_refused_and_nothing_else() -> None:
    rng = random.Random(7)
    for _ in range(600):
        step = rng.choice([0, 1, 11, 12, 16, 24, 33])
        width, height = rng.randrange(0, 5), rng.randrange(0, 4)
        names = rng.sample(["x", "y", "z", "intensity", "ring", "x"], rng.randrange(2, 7))
        fields = tuple(
            (name, rng.randrange(0, 36), rng.randrange(0, 10), rng.choice([1, 1, 1, 2]))
            for name in names
        )
        row_step = rng.choice([None, width * step, width * step + 3, 5])
        data = rng.randbytes(rng.randrange(0, 200))
        message = _cloud_message(data, fields, step, width=width, height=height, row_step=row_step)
        try:
            blob, kept, dropped = points_from_cloud(message)
        except Unconvertible:
            continue
        assert len(blob) == 16 * kept and kept + dropped == width * height


# --- configuration -------------------------------------------------------------------


def test_a_configuration_is_read_into_its_parts() -> None:
    raw = _config()
    raw["time"] = {**_frames("/car2/points", 20, 150.5), "stamp": "header_or_receive"}
    raw["agents"].append(
        {
            "id": "rsu-1",
            "type": "infrastructure",
            "pose": {
                "fixed": {"translation": [5, 6, 7], "rotation_xyzw": [0, 0, S, S]},
                "frame": "world",
            },
            "point_clouds": [{"topic": "/rsu/points", "sensor": "lidar", "frame": "body"}],
        }
    )
    config = parse_config(raw)
    assert config.world_frame == "map"
    assert config.stamp == "header_or_receive"
    assert config.frames is not None
    assert (config.frames.topic, config.frames.tolerance_us) == ("/car2/points", 20_000)
    assert config.frames.max_pose_gap_us == 150_500
    car1, car2, rsu = config.agents
    assert (car1.agent_id, car1.agent_type, car1.pose) == ("car1", AgentType.VEHICLE, "/car1/odom")
    assert car1.point_clouds[0].body_from_sensor == SE3(1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.8)
    assert car2.point_clouds[0].body_from_sensor == SE3.identity()
    assert (car2.point_clouds[0].topic, car2.point_clouds[0].sensor_id) == ("/car2/points", "top")
    assert rsu.agent_type is AgentType.INFRASTRUCTURE
    assert [entry.topic for entry in rsu.point_clouds] == ["/rsu/points"]
    assert isinstance(rsu.pose, SE3)
    assert rsu.pose.almost_equal(SE3(S, 0.0, 0.0, S, 5.0, 6.0, 7.0), abs_tol=1e-12)
    assert parse_config(_config()).stamp == "header" and parse_config(_config()).frames is None


def _changed(path: tuple[str | int, ...], value: object) -> dict[str, Any]:
    """The valid configuration with one value replaced, or removed (``...``), or added."""
    raw = _config()
    node: Any = raw
    for key in path[:-1]:
        node = node[key]
    if value is ...:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return raw


_CLOUD = ("agents", 0, "point_clouds", 0)
_FIXED: dict[str, Any] = {"translation": [5, 6, 7], "rotation_xyzw": [0, 0, 0, 1]}
_RSU_ALONE = {"id": "rsu", "type": "infrastructure", "pose": {"fixed": _FIXED, "frame": "world"}}
_FRAMES: dict[str, Any] = {"topic": "/car1/points", "tolerance_ms": 20, "max_pose_gap_ms": 100}
_CAMERA: dict[str, Any] = {
    "topic": "/car1/camera",
    "sensor": "front",
    "frame": "optical",
    "body_from_sensor": _FIXED,
}
_CAM = ("agents", 0, "cameras")
_CAMERA_ONLY_TOPIC = {"topic": "/car1/camera"}


@pytest.mark.parametrize(
    ("path", "value", "match"),
    [
        (("colour",), "red", "the file has the unknown key 'colour'"),
        (("agents", 0, "role"), "ego", r"agents\[0\] has the unknown key 'role'"),
        (("agents", 0, "images"), [], r"agents\[0\] has the unknown key 'images'"),
        (("agents", 0, "pose", "rate"), 10, "agent car1: pose has the unknown key 'rate'"),
        ((*_CLOUD, "frame_id"), "lidar", r"point_clouds\[0\] has the unknown key 'frame_id'"),
        ((*_CLOUD, "body_from_sensor", "scale"), 1, "body_from_sensor has the unknown key"),
        (("time",), {"zone": "utc"}, "time has the unknown key 'zone'"),
        (("version",), ..., "the file needs the key version"),
        (("version",), 2, "version must be 1"),
        (("version",), True, "version must be 1"),
        (("scene_id",), "yard-run", "the file has the unknown key 'scene_id'"),
        (("agents", 1), _RSU_ALONE, "agent rsu: a fixed pose is written at the times of"),
        (("world_frame",), "", "world_frame must be a non-empty text"),
        (("agents",), [], "agents must list at least one agent"),
        (("agents",), {"car1": {}}, "agents must be a list"),
        (("agents", 1, "id"), "car1", "agent id car1 is used twice"),
        (("agents", 0, "id"), "../up", r"agents\[0\].id must be a name"),
        (("agents", 0, "id"), ".hidden", r"agents\[0\].id must be a name"),
        (("agents", 0, "id"), "CON", r"agents\[0\].id must be a name"),
        (("agents", 0, "type"), "truck", "type must be one of: vehicle, uav, infrastructure"),
        (("agents", 0, "pose"), ..., r"agents\[0\] needs the key pose"),
        (("agents", 0, "pose", "topic"), ..., "pose needs exactly one of topic"),
        (("agents", 0, "pose", "fixed"), {}, "pose needs exactly one of topic"),
        (("agents", 0, "pose", "frame"), "odom", "pose.frame must be one of: world"),
        (("agents", 0, "pose", "frame"), ..., "pose needs the key frame"),
        (("agents", 0, "pose", "topic"), "car1/odom", "must be a full topic name"),
        (("agents", 1, "pose", "topic"), "/car1/odom", "'/car1/odom' is already used"),
        ((*_CLOUD, "topic"), ..., r"point_clouds\[0\] needs the key topic"),
        ((*_CLOUD, "topic"), "/car1/odom", "'/car1/odom' is already used"),
        ((*_CLOUD, "sensor"), "a b", "sensor must be a name"),
        ((*_CLOUD, "frame"), "world", "frame must be one of: sensor, body"),
        ((*_CLOUD, "frame"), "body", "frame body takes none"),
        ((*_CLOUD, "body_from_sensor"), ..., "frame sensor needs body_from_sensor"),
        ((*_CLOUD, "body_from_sensor", "rotation_xyzw"), [0, 0, 0, 0], "unit quaternion"),
        ((*_CLOUD, "body_from_sensor", "rotation_xyzw"), [0, 0, 1], "a list of 4 numbers"),
        ((*_CLOUD, "body_from_sensor", "translation"), [0, "1", 2], "must be a number"),
        ((*_CLOUD, "body_from_sensor", "translation"), [0, True, 2], "must be a number"),
        (("agents", 0, "point_clouds"), "/car1/points", "point_clouds must be a list"),
        (("time",), {"stamp": "bag"}, "time.stamp must be one of: header, header_or_receive"),
        (("time",), {"frames": {**_FRAMES, "rate_hz": 10}}, "time.frames has the unknown key"),
        (("time",), {"frames": {**_FRAMES, "topic": "/car1/odom"}}, "not one of the point cloud"),
        (("time",), {"frames": {**_FRAMES, "tolerance_ms": -1}}, "tolerance_ms must be a number"),
        (("time",), {"frames": {"topic": "/car1/points"}}, "needs the key tolerance_ms"),
        (_CAM, [{**_CAMERA, "intrinsics": 1}], r"cameras\[0\] has the unknown key"),
        (_CAM, [{**_CAMERA, "frame": "body"}], r"cameras\[0\].frame must be one of: optical, link"),
        (_CAM, [_CAMERA_ONLY_TOPIC], r"cameras\[0\] needs the key sensor"),
        (_CAM, [{**_CAMERA, "sensor": "lidar"}], "the sensor id lidar is used twice"),
        (_CAM, [{**_CAMERA, "topic": "/car1/points"}], "'/car1/points' is already used"),
        (_CAM, [{**_CAMERA, "topic": "camera"}], "must be a full topic name"),
        (_CAM, {"front": _CAMERA}, "cameras must be a list"),
        (_CAM, [_CAMERA, {**_CAMERA, "topic": "/c2", "sensor": "Front"}], "car1/front and car1/F"),
    ],
)
def test_the_configuration_validator_names_the_key(
    path: tuple[str | int, ...], value: object, match: str
) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_config(_changed(path, value))


def test_two_sensors_of_one_agent_need_two_ids_and_a_file_must_be_yaml(tmp_path: Path) -> None:
    raw = _config()
    rear = {"topic": "/car1/rear", "sensor": "lidar", "frame": "body"}
    raw["agents"][0]["point_clouds"].append(rear)
    with pytest.raises(ConfigError, match="sensor id lidar is used twice"):
        parse_config(raw)
    path = tmp_path / "topics.yaml"
    path.write_text("agents: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="not readable YAML"):
        load_config(path)
    path.write_text(yaml.safe_dump(_config()), encoding="utf-8")
    assert load_config(path) == parse_config(_config())
    with pytest.raises(ConfigError, match="the file must be a mapping"):
        parse_config(["version", 1])


def test_a_config_that_is_a_folder_or_that_the_loader_cannot_read_is_a_config_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "configs"
    folder.mkdir()
    with pytest.raises(ConfigError, match="configs is a folder. Give the topic configuration file"):
        load_config(folder)
    path = tmp_path / "topics.yaml"
    tags = (('version: !!int ""\n', "IndexError"), ("version: !!bool maybe\n", "KeyError"))
    for text, error in tags:
        path.write_text(text, encoding="utf-8")
        stopped = f"topics.yaml is not readable YAML: the loader stopped with {error}"
        with pytest.raises(ConfigError, match=f"{stopped}. Fix the file: a value written with a"):
            load_config(path)
    path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")  # deeper than the loader recurses
    with pytest.raises(ConfigError, match="topics.yaml is not readable YAML"):
        load_config(path)
    recording = write_bag(tmp_path / "recording", _standard_rows())
    out = tmp_path / "scene"
    with pytest.raises(SystemExit) as exit_info:
        main(["ros2", "convert", str(recording), "--config", str(folder), "--out", str(out)])
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert "configs is a folder. Give the topic configuration file itself with --config." in err
    assert "Traceback" not in err and not out.exists()


def test_a_config_file_that_cannot_be_read_is_a_config_error(tmp_path: Path) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("permissions are not enforced for root")
    path = tmp_path / "topics.yaml"
    path.write_text(yaml.safe_dump(_config()), encoding="utf-8")
    path.chmod(0o000)
    try:
        with pytest.raises(ConfigError, match=r"topics.yaml cannot be read \(.+\)\. Check that"):
            load_config(path)
    finally:
        path.chmod(0o644)
    assert load_config(path) == parse_config(_config())


# --- the recording reader ------------------------------------------------------------


def test_the_reader_lists_topics_and_messages_from_a_folder_or_a_file(tmp_path: Path) -> None:
    rows = _standard_rows()
    names = sorted({row[0] for row in rows})
    folder = write_bag(tmp_path / "recording", rows)
    for path in (folder, folder / "recording_0.db3"):
        bag = open_bag(path)
        assert bag.folder == folder and bag.file == folder / "recording_0.db3"
        topics = bag.topics()
        assert sorted(topics) == names
        assert topics["/car1/odom"].type == ODOMETRY
        assert topics["/car1/odom"].serialization_format == "cdr"
        records = list(bag.messages({"/car1/odom", "/car2/points"}))
        wanted = [row for row in rows if row[0] in ("/car1/odom", "/car2/points")]
        got = [(record.topic.name, record.receive_ns, record.data) for record in records]
        assert got == [(row[0], row[2], row[3]) for row in wanted]
    alone = write_bag(tmp_path / "plain", rows, metadata=False)
    assert open_bag(alone).declared == () and open_bag(alone).folder == alone
    assert open_bag(alone / "recording_0.db3").folder is None  # one file, not a rosbag2 folder
    assert sorted(open_bag(alone / "recording_0.db3").topics()) == names


def _drop(folder: Path, statement: str) -> None:
    connection = sqlite3.connect(folder / "recording_0.db3")
    connection.executescript(statement)
    connection.commit()
    connection.close()


def test_recordings_that_are_not_sqlite_are_refused_with_what_to_do(tmp_path: Path) -> None:
    mcap = tmp_path / "flight.mcap"
    mcap.write_bytes(b"\x89MCAP0\r\n" + bytes(64))
    with pytest.raises(BagError, match="is an MCAP file. Only the sqlite3 storage is read"):
        open_bag(mcap)
    only_mcap = tmp_path / "only_mcap"
    only_mcap.mkdir()
    (only_mcap / "flight_0.mcap").write_bytes(b"\x89MCAP0\r\n")
    with pytest.raises(BagError, match="is an MCAP recording.*ros2 bag convert"):
        open_bag(only_mcap)
    declared = write_bag(tmp_path / "declared", _standard_rows(), storage="mcap")
    with pytest.raises(BagError, match="names the storage 'mcap'.*record with the sqlite3"):
        open_bag(declared)
    text = tmp_path / "notes.db3"
    text.write_text("not a database", encoding="utf-8")
    with pytest.raises(BagError, match="is not an SQLite file"):
        open_bag(text)
    with pytest.raises(BagError, match="does not exist"):
        open_bag(tmp_path / "missing")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(BagError, match="holds 0 .db3 files"):
        open_bag(empty)


def test_a_database_without_the_tables_or_columns_is_refused(tmp_path: Path) -> None:
    no_table = write_bag(tmp_path / "no_table", _standard_rows())
    _drop(no_table, "DROP TABLE messages;")
    with pytest.raises(BagError, match="has no table named messages, so it is not a rosbag2"):
        open_bag(no_table).topics()
    view = write_bag(tmp_path / "view", _standard_rows())
    _drop(view, "ALTER TABLE messages RENAME TO kept; CREATE VIEW messages AS SELECT * FROM kept;")
    with pytest.raises(BagError, match="has no table named messages"):
        list(open_bag(view).messages({"/car1/odom"}))
    no_column = write_bag(tmp_path / "no_column", _standard_rows())
    _drop(no_column, "ALTER TABLE topics RENAME COLUMN type TO kind;")
    with pytest.raises(BagError, match="table topics has no column type"):
        open_bag(no_column).topics()
    long_name = write_bag(tmp_path / "long_name", _standard_rows())
    _drop(long_name, f"UPDATE topics SET type = '{'t' * 257}' WHERE name = '/tf';")
    with pytest.raises(BagError, match="the topics table is not readable"):
        open_bag(long_name).topics()
    cut = write_bag(tmp_path / "cut", _standard_rows())
    whole = (cut / "recording_0.db3").read_bytes()
    (cut / "recording_0.db3").write_bytes(whole[:5000])
    with pytest.raises(BagError):  # a user-facing refusal, never an SQLite traceback
        list(open_bag(cut).messages({"/car1/odom", "/car1/points"}))


def _metadata(folder: Path) -> dict[str, Any]:
    loaded = yaml.safe_load((folder / "metadata.yaml").read_text(encoding="utf-8"))
    return loaded["rosbag2_bagfile_information"]


def _set_metadata(folder: Path, **changes: object) -> None:
    information = {**_metadata(folder), **changes}
    text = yaml.safe_dump({"rosbag2_bagfile_information": information})
    (folder / "metadata.yaml").write_text(text, encoding="utf-8")


def test_metadata_is_checked_before_any_file_is_opened(tmp_path: Path) -> None:
    packed = write_bag(tmp_path / "packed", _standard_rows())
    _set_metadata(packed, compression_mode="FILE", compression_format="zstd")
    with pytest.raises(BagError, match="compressed"):
        open_bag(packed)
    outside = write_bag(tmp_path / "outside", _standard_rows())
    _set_metadata(outside, relative_file_paths=["../packed/recording_0.db3"])
    with pytest.raises(BagError, match="not a plain file name inside the recording's folder"):
        open_bag(outside)
    split = write_bag(tmp_path / "split", _standard_rows())
    _set_metadata(split, relative_file_paths=["recording_0.db3", "recording_1.db3"])
    with pytest.raises(BagError, match="holds 2 .db3 files. Give one .db3 file"):
        open_bag(split)
    assert open_bag(split / "recording_0.db3").file.name == "recording_0.db3"
    other = write_bag(tmp_path / "other", _standard_rows())
    rows = _metadata(other)["topics_with_message_count"]
    rows[0]["topic_metadata"]["type"] = POSE_STAMPED
    _set_metadata(other, topics_with_message_count=rows)
    with pytest.raises(BagError, match="metadata.yaml gives topic '/car1/odom' the type"):
        open_bag(other).topics()
    broken = write_bag(tmp_path / "broken", _standard_rows())
    (broken / "metadata.yaml").write_text("rosbag2: [unclosed", encoding="utf-8")
    with pytest.raises(BagError, match="is not readable YAML"):
        open_bag(broken)
    for suffix in ("-wal", "-journal"):
        open_log = write_bag(tmp_path / f"open{suffix}", _standard_rows())
        (open_log / f"recording_0.db3{suffix}").write_bytes(b"")
        assert open_bag(open_log).file.name == "recording_0.db3"  # an empty one holds nothing
        (open_log / f"recording_0.db3{suffix}").write_bytes(bytes(32))
        with pytest.raises(BagError, match=f"recording_0.db3{suffix} is beside the recording"):
            open_bag(open_log)
    for index, name in enumerate(("a\x00.db3", "\x1b[31m.db3", "a\n.db3")):
        control = write_bag(tmp_path / f"control{index}", _standard_rows())
        _set_metadata(control, relative_file_paths=[name])
        with pytest.raises(BagError, match="not a plain file name inside the recording's folder"):
            open_bag(control)
    absent = write_bag(tmp_path / "absent", _standard_rows())
    _set_metadata(absent, relative_file_paths=["absent.db3"])
    with pytest.raises(BagError, match="absent.db3 cannot be opened .*Check the path"):
        open_bag(absent)
    unlisted = write_bag(tmp_path / "unlisted", _standard_rows())
    _set_metadata(unlisted, relative_file_paths=[])
    assert open_bag(unlisted).file.name == "recording_0.db3"  # the folder's one .db3 file


def test_a_db3_file_given_beside_metadata_is_read_as_the_refusals_advise(tmp_path: Path) -> None:
    file = "recording_0.db3"
    # A folder whose metadata.yaml lists a bad file: giving the file itself works.
    listed = write_bag(tmp_path / "listed", _standard_rows())
    for entries in (["../elsewhere/recording_0.db3"], ["\x1b[31m.db3"], [7]):
        _set_metadata(listed, relative_file_paths=entries)
        with pytest.raises(BagError, match="Give the .db3 file itself instead of the folder"):
            open_bag(listed)
        bag = open_bag(listed / file)
        assert (bag.file, bag.folder) == (listed / file, listed)
        assert ("/car1/odom", ODOMETRY) in bag.declared  # the rest of the file is still read
    report = convert(listed / file, parse_config(_config()), tmp_path / "yard-run")
    assert (report.poses, report.sweeps) == (10, 10)
    # What metadata.yaml says about the recording still holds for a file given beside it.
    packed = write_bag(tmp_path / "packed", _standard_rows())
    _set_metadata(packed, compression_mode="MESSAGE", compression_format="zstd")
    with pytest.raises(BagError, match="says the recording is compressed"):
        open_bag(packed / file)
    # A metadata.yaml that cannot be read: the advice fits what was given, and it works.
    broken = write_bag(tmp_path / "broken", _standard_rows())
    (broken / "metadata.yaml").write_text("rosbag2: [unclosed", encoding="utf-8")
    with pytest.raises(BagError, match="Give the .db3 file itself from a folder without"):
        open_bag(broken)
    with pytest.raises(BagError) as refused:
        open_bag(broken / file)
    message = str(refused.value)
    assert "It is read because it lies beside the .db3 file. Copy the .db3 file into a " in message
    assert "folder without metadata.yaml and give the copy, or restore metadata.yaml" in message
    assert "Give the .db3 file itself" not in message
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / file).write_bytes((broken / file).read_bytes())
    assert open_bag(copy / file).folder is None and open_bag(copy).declared == ()
    # Types that disagree with the database: the same advice, for a folder and for a file.
    other = write_bag(tmp_path / "other", _standard_rows())
    rows = _metadata(other)["topics_with_message_count"]
    rows[0]["topic_metadata"]["type"] = POSE_STAMPED
    _set_metadata(other, topics_with_message_count=rows)
    for given in (other, other / file):
        with pytest.raises(BagError, match="copy the .db3 file into a folder without metadata"):
            open_bag(given).topics()


_MERGE_KEYS = "a0: &a0 {x: 1}\n" + "".join(
    f"a{level}: &a{level} {{<<: [*a{level - 1}, *a{level - 1}]}}\n" for level in range(1, 20)
)
_ANCHORS = "uses YAML anchors or aliases, which are not read from a recording"
_LONG_NUMBER = "has an unquoted or tagged value longer than 4096 characters"
_BASE_60 = "1:" * 2100 + "1"  # the loader would build this number in quadratic time
_NOT_YAML = r"is not readable YAML \(\w+\)"


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (_MERGE_KEYS, _ANCHORS),  # would double a mapping 19 times
        ("first: &one 1\nsecond: 2\n", _ANCHORS),
        ("first: 1\nsecond: *one\n", _ANCHORS),
        ("[" * 5000, "is nested deeper than 16 levels"),  # would pass the recursion limit
        ("{a: " * 17 + "1" + "}" * 17, "is nested deeper than 16 levels"),
        (f"a: {_BASE_60}\n", _LONG_NUMBER),
        (f'a: !!int "{_BASE_60}"\n', _LONG_NUMBER),
        ('a: !!int ""\n', _NOT_YAML),  # the loader raises IndexError, not a YAML error
        ("a: !!bool maybe\n", _NOT_YAML),  # KeyError
        ("a: !!timestamp soon\n", _NOT_YAML),  # AttributeError
    ],
)
def test_metadata_that_could_exhaust_or_break_the_loader_is_one_clear_refusal(
    text: str, match: str, tmp_path: Path
) -> None:
    folder = write_bag(tmp_path / "recording", _standard_rows())
    (folder / "metadata.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(BagError, match=f"metadata.yaml {match}. Give the .db3 file itself"):
        open_bag(folder)
    beside = f"metadata.yaml {match}. It is read because it lies beside the .db3 file. Copy"
    with pytest.raises(BagError, match=beside):
        open_bag(folder / "recording_0.db3")


def test_the_metadata_limits_hold_at_their_exact_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worded = write_bag(tmp_path / "worded", _standard_rows())
    _set_metadata(worded, note="n" * 4096, profiles="history: 3 " * 500)  # the second: quoted
    assert open_bag(worded).declared  # a quoted text may be longer than the limit
    _set_metadata(worded, note="n" * 4097)
    with pytest.raises(BagError, match="an unquoted or tagged value longer than 4096 characters"):
        open_bag(worded)
    folder = write_bag(tmp_path / "recording", _standard_rows())
    size = (folder / "metadata.yaml").stat().st_size
    monkeypatch.setattr("coperceive.ros2.bag.MAX_METADATA_BYTES", size)
    assert open_bag(folder).declared
    monkeypatch.setattr("coperceive.ros2.bag.MAX_METADATA_BYTES", size - 1)
    with pytest.raises(BagError, match=f"metadata.yaml is larger than {size - 1} bytes"):
        open_bag(folder)
    monkeypatch.setattr("coperceive.ros2.bag.MAX_METADATA_BYTES", size)
    # The helper's file nests five deep: the file, its one key, the topic list, a row, its topic.
    monkeypatch.setattr("coperceive.ros2.bag.MAX_METADATA_DEPTH", 5)
    assert open_bag(folder).declared
    monkeypatch.setattr("coperceive.ros2.bag.MAX_METADATA_DEPTH", 4)
    with pytest.raises(BagError, match="is nested deeper than 4 levels"):
        open_bag(folder)


def test_the_topic_limit_and_a_row_without_an_integer_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = write_bag(tmp_path / "recording", _standard_rows())
    monkeypatch.setattr("coperceive.ros2.bag.MAX_TOPICS", 7)
    assert len(open_bag(folder).topics()) == 7
    monkeypatch.setattr("coperceive.ros2.bag.MAX_TOPICS", 6)
    with pytest.raises(BagError, match="the topics table is not readable"):
        open_bag(folder).topics()
    monkeypatch.setattr("coperceive.ros2.bag.MAX_TOPICS", 7)
    _drop(
        folder,
        "INSERT INTO messages(topic_id, timestamp, data) "
        "SELECT id, 'soon', x'00010000' FROM topics WHERE name = '/car1/odom';",
    )
    with pytest.raises(BagError, match="a row of the messages table has no integer topic or time"):
        list(open_bag(folder).messages({"/car1/odom"}))
    with pytest.raises(BagError, match="copy the recording again"):
        convert(folder, parse_config(_config()), tmp_path / "scene")
    assert not (tmp_path / "scene").exists()


def test_the_connection_cannot_write_and_counts_without_reading(tmp_path: Path) -> None:
    folder = write_bag(tmp_path / "recording", _standard_rows())
    before = _digest(folder)
    with closing(connect(folder / "recording_0.db3")) as connection:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("INSERT INTO topics VALUES (99, '/new', 'kind', 'cdr', '')")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM messages")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("CREATE TABLE more(x)")
    counts = open_bag(folder).message_counts()
    assert counts == {
        "/car1/odom": 5,
        "/car2/pose": 5,
        "/car1/points": 5,
        "/car2/points": 5,
        "/tf": 1,
        "/car1/image": 1,
        "/car3/odom": 1,
    }
    assert _digest(folder) == before


def test_counting_is_one_plain_scan_and_unknown_topic_ids_are_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean = write_bag(tmp_path / "clean", _standard_rows())
    stray = write_bag(tmp_path / "stray", _standard_rows())
    _drop(  # topic ids that no row of the topics table has: an integer, a text, a real
        stray,
        "INSERT INTO messages(topic_id, timestamp, data) VALUES "
        "(999, 5, x'00010000'), ('x', 6, x'00010000'), (1.5, 7, x'00010000');",
    )
    statements: list[str] = []

    def traced(file: Path) -> sqlite3.Connection:
        connection = connect(file)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr("coperceive.ros2.bag.connect", traced)
    counts = open_bag(stray).message_counts()
    assert counts == open_bag(clean).message_counts() and sum(counts.values()) == 23
    assert "SELECT topic_id FROM messages" in statements
    assert not [text for text in statements if "GROUP BY" in text.upper()]  # nothing to sort
    reports = [
        convert(folder, parse_config(_config()), tmp_path / name / "yard-run")
        for folder, name in ((clean, "a"), (stray, "b"))
    ]
    assert format_report(reports[1]) == format_report(reports[0])  # reported as before
    assert reports[1].unread_messages == reports[0].unread_messages


def test_text_from_metadata_in_a_refusal_is_escaped_and_cut(tmp_path: Path) -> None:
    changes: tuple[dict[str, object], ...] = (
        {"storage_identifier": "\x1b[31m" + "s" * 5000},
        {"relative_file_paths": [["\x1b[31m"] * 2000]},
        {"relative_file_paths": ["f" * 300 + ".db3"]},
    )
    matches = ("names the storage", "not a plain file name", "not a plain file name")
    for index, (change, match) in enumerate(zip(changes, matches, strict=True)):
        folder = write_bag(tmp_path / f"recording{index}", _standard_rows())
        _set_metadata(folder, **change)
        with pytest.raises(BagError, match=match) as refused:
            open_bag(folder)
        message = str(refused.value)
        assert "\x1b" not in message and len(message) < len(str(folder)) + 400


def test_text_from_the_file_in_an_sqlite_error_is_escaped_and_cut(tmp_path: Path) -> None:
    folder = write_bag(tmp_path / "recording", _standard_rows())
    connection = sqlite3.connect(folder / "recording_0.db3")
    connection.execute("PRAGMA writable_schema = ON")
    name = "\x1b[31m" + "n" * 600  # a schema object named with a terminal escape sequence
    change = "UPDATE sqlite_master SET name = ?, sql = 'not sql' WHERE name = 'timestamp_idx'"
    connection.execute(change, (name,))
    connection.commit()
    connection.close()
    with pytest.raises(BagError) as refused:
        open_bag(folder).topics()
    message = str(refused.value)
    assert "could not be read as an SQLite database" in message
    assert "\x1b" not in message and "\\x1b[31mnnn" in message  # escaped, as SQLite quoted it
    assert len(message) < 400 and "copy the recording again" in message


# --- conversion ----------------------------------------------------------------------


def _digest(folder: Path) -> dict[str, str]:
    files = sorted(folder.iterdir())
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def test_a_recording_becomes_a_scene_that_reads_back_and_validates(tmp_path: Path) -> None:
    folder, config, out = _run(tmp_path, _standard_rows())
    before = _digest(folder)
    report = convert(folder, config, out)
    assert _digest(folder) == before  # nothing written, changed or left beside the recording
    assert sorted(path.name for path in tmp_path.iterdir()) == ["recording", "yard-run"]
    scene = read_scene(out)  # the scene's id is the name of the output folder
    assert (scene.scene_id, scene.world_frame, scene.clock.unit) == ("yard-run", "map", "us")
    assert "sec * 1 000 000 + nanosec // 1000" in scene.clock.scale_note
    listed = [(agent.agent_id, agent.agent_type, agent.display_name) for agent in scene.agents]
    vehicle = AgentType.VEHICLE
    assert listed == [("car1", vehicle, "Vehicle 1"), ("car2", vehicle, "Vehicle 2")]
    times = tuple(_us(100 * k) for k in range(5))
    assert scene.pose_times("car1") == times and scene.pose_times("car2") == times
    for k, pose in enumerate(scene.agent("car1").poses):
        want = SE3(S, 0.0, 0.0, S, float(k), 2.0, 0.0)
        assert pose.world_from_body.almost_equal(want, abs_tol=1e-12)
        assert _near(pose.world_from_body.apply((1.0, 0.0, 0.0)), (float(k), 3.0, 0.0))
    assert scene.agent("car2").poses[3].world_from_body == SE3(1.0, 0.0, 0.0, 0.0, 10.0, 3.0, 0.5)
    lidar, top = scene.sensor("car1", "lidar"), scene.sensor("car2", "top")
    assert (lidar.modality, lidar.body_from_sensor.tz) == (Modality.LIDAR, 1.8)
    assert top.body_from_sensor == SE3.identity()
    assert len(scene.point_clouds) == 10
    for cloud in scene.point_clouds:
        points = POINTS if cloud.agent_id == "car1" else POINTS[:2]
        assert cloud.time_us in times and cloud.count == len(points)
        assert cloud.xyz_i_f32 == b"".join(struct.pack("<4f", *point) for point in points)
    assert (scene.annotations, scene.objects, scene.images) == ((), (), ())
    marker = json.loads((out / "COMPLETE.json").read_text(encoding="utf-8"))
    assert (marker["scene_id"], marker["schema_version"]) == ("yard-run", 1)
    assert marker["adapter"] == "ros2-recording"
    _balanced(report)
    assert [(row.read, row.converted) for row in report.topics.values()] == [(5, 5)] * 4
    assert report.topics["/car1/odom"].frame_ids == {"map"}
    assert report.topics["/car1/points"].frame_ids == {"lidar"}
    assert (report.poses, report.sweeps, report.points, report.unposed) == (10, 10, 25, 0)
    assert report.unread == {
        "type 'tf2_msgs/msg/TFMessage' (type not read by this converter)": 1,
        "type 'sensor_msgs/msg/Image' (not in the configuration)": 1,
        "type 'nav_msgs/msg/Odometry' (not in the configuration)": 1,
    }
    assert report.unread_messages == report.unread  # one message on each of the three
    checked = validate_root(out)
    aggregate: Any = checked["aggregate"]
    assert (aggregate["scenes_read"], aggregate["hard_failure_count"]) == (1, 0)
    reports = (str(tmp_path / "validate.json"), str(tmp_path / "validate.md"))
    main(["validate", str(out), "--json", reports[0], "--markdown", reports[1], "--strict"])


def _own_stamp_rows() -> list[Row]:
    rows: list[Row] = [
        _odom(0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)),
        _odom(100, (1.0, 0.0, 0.0), YAW90),
        _odom(200, (2.0, 0.0, 0.0), YAW90),
        _odom(300, (3.0, 0.0, 0.0), YAW90),
        _pose2(0, (10.0, 0.0, 0.0)),
        _pose2(100, (10.0, 1.0, 0.0)),
        _pose2(300, (10.0, 3.0, 0.0)),
    ]
    rows += [_cloud("/car1/points", ms) for ms in (50, 150, 250, 350)]
    rows += [_cloud("/car2/points", ms, POINTS[:1]) for ms in (60, 190, 245, 255)]
    return rows


def test_each_message_keeps_its_own_time_and_unposed_sweeps_are_counted(tmp_path: Path) -> None:
    folder, config, out = _run(tmp_path, _own_stamp_rows())
    report = convert(folder, config, out)
    scene = read_scene(out)
    assert scene.pose_times("car1") == tuple(_us(ms) for ms in (0, 100, 200, 300))
    kept = sorted(cloud.time_us for cloud in scene.point_clouds if cloud.agent_id == "car2")
    assert kept == [_us(ms) for ms in (60, 190, 245, 255)]
    assert report.unposed == 8
    text = format_report(report)
    assert "warning: 8 point sweeps are at a time where their agent has no pose" in text
    assert "Every message keeps its own time: this fits a recording whose poses" in text
    _balanced(report)


def test_time_frames_put_poses_and_sweeps_on_one_topics_stamps(tmp_path: Path) -> None:
    raw = _config()
    raw["time"] = _frames("/car1/points", 20, 150)
    folder, config, out = _run(tmp_path, _own_stamp_rows(), raw)
    report = convert(folder, config, out)
    scene = read_scene(out)
    car1 = scene.agent("car1").poses
    assert [pose.time_us for pose in car1] == [_us(50), _us(150), _us(250)]  # 350: after the last
    half_turn = SE3.from_rpy_deg(0.0, 0.0, 45.0).translation(0.5, 0.0, 0.0)
    assert car1[0].world_from_body.almost_equal(half_turn, abs_tol=1e-12)  # the format's slerp
    assert car1[1].world_from_body.almost_equal(SE3(S, 0.0, 0.0, S, 1.5, 0.0, 0.0), abs_tol=1e-12)
    car2 = scene.agent("car2").poses
    assert [pose.time_us for pose in car2] == [_us(50)]  # 150 and 250 lie in the wide gap
    assert car2[0].world_from_body.almost_equal(SE3(1.0, 0.0, 0.0, 0.0, 10.0, 0.5, 0.0))
    moved = sorted(cloud.time_us for cloud in scene.point_clouds if cloud.agent_id == "car2")
    assert moved == [_us(50), _us(250)]  # 60 -> 50; 245 and 255 -> 250, the earlier one kept
    assert report.topics["/car2/points"].skipped == {
        "no time step within time.frames.tolerance_ms": 1,
        "another message of this topic is at, or nearer to, the same time step": 1,
    }
    gap_note = "time steps without a pose (outside the recorded poses, or in too wide a gap)"
    written = "poses written at the time steps (recorded, or interpolated between two recorded)"
    assert report.topics["/car1/odom"].notes == {written: 3, gap_note: 1}
    assert report.topics["/car2/pose"].notes == {written: 1, gap_note: 3}
    assert (report.poses, report.sweeps, report.unposed) == (4, 6, 2)
    text = format_report(report)  # "converted" counts recorded poses; the scene holds 3 and 1
    assert "pose /car1/odom (nav_msgs/msg/Odometry): read 4, converted 4, skipped 0" in text
    assert f"  {written}: 3" in text and f"  {written}: 1" in text
    assert "no pose, and the viewer shows a sweep only where it has one. See the counts" in text
    assert "sweeps and images moved to the nearest stamp of /car1/points" in scene.clock.scale_note
    _balanced(report)


def test_the_nearest_step_and_the_tolerance_hold_at_their_exact_values(tmp_path: Path) -> None:
    rows = [_odom(ms, (float(ms), 0.0, 0.0)) for ms in (0, 100, 200)]
    rows += [_cloud("/car1/points", ms) for ms in (0, 100, 200)]
    rows += [_cloud("/car2/points", ms, POINTS[:1]) for ms in (50, 119, 121, 180)]
    rows += [_pose2(ms, (10.0, 0.0, 0.0)) for ms in (0, 200)]
    raw = _config()
    raw["time"] = _frames("/car1/points", 20, 200)
    folder, config, out = _run(tmp_path, rows, raw)
    report = convert(folder, config, out)
    scene = read_scene(out)
    car2 = sorted(cloud.time_us for cloud in scene.point_clouds if cloud.agent_id == "car2")
    assert car2 == [_us(100), _us(200)]  # 119 -> 100 (121 is outside), 180 -> 200 (exactly 20)
    assert report.topics["/car2/points"].skipped == {
        "no time step within time.frames.tolerance_ms": 2  # 50 is 50 from both; 121 is 21 off
    }
    poses = scene.agent("car2").poses  # a gap of exactly max_pose_gap_ms is interpolated
    assert [pose.time_us for pose in poses] == [_us(0), _us(100), _us(200)]
    assert poses[1].world_from_body.almost_equal(SE3(1.0, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0))
    raw["time"] = _frames("/car1/points", 20, 199.999)
    convert(folder, parse_config(raw), tmp_path / "narrower")
    narrower = read_scene(tmp_path / "narrower").agent("car2").poses
    assert [pose.time_us for pose in narrower] == [_us(0), _us(200)]
    raw["time"] = _frames("/car1/points", 50, 200)  # 50 is as near to 0 as to 100: the earlier
    convert(folder, parse_config(raw), tmp_path / "wider")
    wider = read_scene(tmp_path / "wider").point_clouds
    assert sorted(c.time_us for c in wider if c.agent_id == "car2") == [_us(0), _us(100), _us(200)]


def test_an_agent_with_a_fixed_pose_gets_it_at_its_own_sweep_times(tmp_path: Path) -> None:
    raw = _config()
    raw["agents"][1] = {
        "id": "rsu-1",
        "type": "infrastructure",
        "pose": {
            "fixed": {"translation": [5.0, 6.0, 7.0], "rotation_xyzw": list(YAW90)},
            "frame": "world",
        },
        "point_clouds": [{"topic": "/rsu/points", "sensor": "lidar", "frame": "body"}],
    }
    rows = [_odom(100 * k, (float(k), 0.0, 0.0)) for k in range(3)]
    rows += [_cloud("/car1/points", 100 * k) for k in range(3)]
    rows += [_cloud("/rsu/points", ms) for ms in (0, 130, 200)]
    folder, config, out = _run(tmp_path, rows, raw)
    report = convert(folder, config, out)
    scene = read_scene(out)
    rsu = scene.agent("rsu-1")
    assert (rsu.agent_type, rsu.display_name) == (AgentType.INFRASTRUCTURE, "RSU 1")
    assert [pose.time_us for pose in rsu.poses] == [_us(0), _us(130), _us(200)]
    want = SE3(S, 0.0, 0.0, S, 5.0, 6.0, 7.0)
    assert all(pose.world_from_body.almost_equal(want, abs_tol=1e-12) for pose in rsu.poses)
    assert report.unposed == 0
    raw["time"] = _frames("/car1/points", 10, 100)
    report = convert(folder, parse_config(raw), tmp_path / "framed")
    assert read_scene(tmp_path / "framed").scene_id == "framed"
    framed = read_scene(tmp_path / "framed").agent("rsu-1")
    assert [pose.time_us for pose in framed.poses] == [_us(0), _us(100), _us(200)]
    skipped = report.topics["/rsu/points"].skipped
    assert skipped == {"no time step within time.frames.tolerance_ms": 1}
    alone = _config()  # with time.frames, a fixed pose needs no sensor of its own
    alone["agents"][1] = {**raw["agents"][1], "point_clouds": []}
    alone["time"] = _frames("/car1/points", 10, 100)
    convert(folder, parse_config(alone), tmp_path / "alone")
    rsu = read_scene(tmp_path / "alone").agent("rsu-1")
    assert [pose.time_us for pose in rsu.poses] == [_us(0), _us(100), _us(200)]


def test_what_cannot_be_converted_is_counted_with_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _standard_rows()
    rows.append(_odom(500, (5.0, 2.0, 0.0), (0.0, 0.0, 0.0, 0.0)))  # an all-zero quaternion
    rows.append(_odom(100, (9.0, 9.0, 9.0)))  # the stamp of an earlier message
    rows.append(_pose2(600, (10.0, 6.0, 0.5), "car2/odom"))  # not the world frame
    late = pose_stamped(T0, 1_000_000_000, "map", (0.0, 0.0, 0.0))  # nanosec is one second
    rows.append(("/car2/pose", POSE_STAMPED, _receive(700), late))
    rows.append(("/car2/pose", POSE_STAMPED, _receive(800), b"\x00\x01\x00\x00\x07"))
    with_nan = (*POINTS, (math.nan, 0.0, 0.0, 0.0))
    rows.append(_cloud("/car1/points", 500, with_nan))
    no_x = point_cloud2_writer(*_stamp(600), "lidar", bytes(12), width=1, fields=XYZ[1:])
    rows.append(("/car1/points", POINT_CLOUD2, _receive(600), no_x.done()))
    rows.append(_cloud("/car2/points", 500, [POINTS[0]] * 100))  # 1600 bytes of points
    folder = write_bag(tmp_path / "recording", rows)
    connection = sqlite3.connect(folder / "recording_0.db3")
    connection.execute(
        "INSERT INTO messages(topic_id, timestamp, data) "
        "SELECT id, 9, 'text, not a blob' FROM topics WHERE name = '/car2/points'"
    )
    # The same topic name once more, under another type.
    connection.execute(
        "INSERT INTO topics VALUES (0, '/car2/points', 'geometry_msgs/msg/PoseStamped', 'cdr', '')"
    )
    stray = pose_stamped(T0, 0, "map", (0.0, 0.0, 0.0))
    query = "INSERT INTO messages(topic_id, timestamp, data) VALUES (0, 10, ?)"
    connection.execute(query, (stray,))
    connection.commit()
    connection.close()
    monkeypatch.setattr("coperceive.ros2.bag.MAX_MESSAGE_BYTES", 1000)
    report = convert(folder, parse_config(_config()), tmp_path / "yard-run")
    _balanced(report)
    assert report.topics["/car1/odom"].skipped == {
        "orientation is not a unit quaternion": 1,
        "another message of this topic is at the same time": 1,
    }
    car2 = report.topics["/car2/pose"]
    assert car2.skipped["frame_id is not the world_frame of the configuration"] == 1
    assert car2.skipped["the header stamp's nanosec is a second or more"] == 1
    assert car2.skipped["not decoded: header.stamp.sec needs 4 bytes, 1 remain"] == 1
    assert car2.frame_ids == {"map", "car2/odom"}
    points = report.topics["/car1/points"]
    assert points.skipped == {"the field table has 0 fields named x": 1}
    assert points.notes == {"points left out because x, y or z is not finite": 1}
    assert (points.read, points.converted) == (7, 6)
    too_large = f"larger than {256 * 1024 * 1024} bytes, or not a blob"
    other_type = "the recording lists this topic with another type too"
    assert report.topics["/car2/points"].skipped == {too_large: 2, other_type: 1}
    scene = read_scene(tmp_path / "yard-run")
    assert scene.agent("car1").poses[1].world_from_body.tx == 1.0  # the first one at that time
    text = format_report(report)
    assert "pose /car1/odom (nav_msgs/msg/Odometry): read 7, converted 5, skipped 2" in text
    assert "  skipped 1: orientation is not a unit quaternion" in text
    assert "  points left out because x, y or z is not finite: 1" in text
    assert "  frame_id: 'car2/odom', 'map'" in text
    assert "topics not read: 1 (1 messages) of type 'tf2_msgs/msg/TFMessage'" in text
    assert "scene yard-run: poses 10, point sweeps 11, points 28" in text


def test_a_topics_row_of_the_same_name_and_type_in_another_format_is_not_decoded(
    tmp_path: Path,
) -> None:
    folder = write_bag(tmp_path / "recording", _standard_rows())
    connection = sqlite3.connect(folder / "recording_0.db3")
    # The same name and type once more, read first (id 0), in another serialization format.
    add_topic = "INSERT INTO topics VALUES (0, '/car2/pose', ?, 'json', '')"
    connection.execute(add_topic, (POSE_STAMPED,))
    message = pose_stamped(*_stamp(700), "map", (10.0, 7.0, 0.5))  # bytes that decode as CDR
    add_message = "INSERT INTO messages(topic_id, timestamp, data) VALUES (0, ?, ?)"
    connection.execute(add_message, (_receive(700), message))
    connection.commit()
    connection.close()
    assert open_bag(folder).topics()["/car2/pose"].serialization_format == "cdr"
    report = convert(folder, parse_config(_config()), tmp_path / "yard-run")
    _balanced(report)
    row = report.topics["/car2/pose"]
    assert (row.read, row.converted) == (6, 5)
    reason = "the recording lists this topic with another serialization format too"
    assert row.skipped == {reason: 1}
    times = tuple(_us(100 * k) for k in range(5))
    assert read_scene(tmp_path / "yard-run").pose_times("car2") == times


def test_the_output_folder_is_new_or_empty_and_outside_the_recording(tmp_path: Path) -> None:
    folder, config, out = _run(tmp_path, _standard_rows())
    out.mkdir()
    (out / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(ConvertError, match="is not empty.*Choose a new folder"):
        convert(folder, config, out)
    assert sorted(path.name for path in out.iterdir()) == ["notes.txt"]
    with pytest.raises(ConvertError, match="exists and is not a folder"):
        convert(folder, config, out / "notes.txt")
    for inside in (folder, folder / "scene", folder / "deep" / "scene"):
        with pytest.raises(ConvertError, match="inside the recording's folder|is not empty"):
            convert(folder, config, inside)
        with pytest.raises(ConvertError, match="inside the recording's folder|is not empty"):
            convert(folder / "recording_0.db3", config, inside)
    assert sorted(path.name for path in folder.iterdir()) == ["metadata.yaml", "recording_0.db3"]
    for name in ("yard-run.", "CON", "a:b"):  # the folder's name could not be a scene id
        with pytest.raises(ConvertError, match="the folder's name becomes the scene's id"):
            convert(folder, config, tmp_path / name)
        assert not (tmp_path / name).exists()
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(ConvertError, match="exists and is not a folder"):
        convert(folder, config, link)
    empty = tmp_path / "empty"
    empty.mkdir()
    convert(folder, config, empty)  # an empty folder is taken
    assert (empty / "manifest.json").is_file()
    lone = write_bag(tmp_path / "lone", _standard_rows(), metadata=False)
    convert(lone / "recording_0.db3", config, tmp_path / "beside")  # one file: no bag folder
    assert (tmp_path / "beside" / "COMPLETE.json").is_file()


def test_a_configuration_that_does_not_fit_the_recording_is_refused(tmp_path: Path) -> None:
    rows = _standard_rows()
    folder = write_bag(tmp_path / "recording", rows)
    out = tmp_path / "scene"
    absent = _changed(("agents", 0, "pose", "topic"), "/car9/odom")
    with pytest.raises(ConvertError) as missing:
        convert(folder, parse_config(absent), out)
    assert "/car9/odom is not in the recording" in str(missing.value)
    assert "Topics in the recording: '/car1/image', '/car1/odom'" in str(missing.value)
    assert "Correct the topics in the configuration" in str(missing.value)
    swapped = _changed(("agents", 0, "pose", "topic"), "/car3/odom")
    swapped["agents"][0]["point_clouds"][0]["topic"] = "/car1/odom"
    with pytest.raises(ConvertError, match="/car1/odom has type 'nav_msgs/msg/Odometry': a point"):
        convert(folder, parse_config(swapped), out)
    image = _changed(("agents", 0, "pose", "topic"), "/car1/image")
    with pytest.raises(ConvertError, match="a pose is geometry_msgs/msg/PoseStamped or nav"):
        convert(folder, parse_config(image), out)
    other = write_bag(tmp_path / "other", rows, serialization_format="json")
    with pytest.raises(ConvertError, match="is serialised as 'json', not cdr"):
        convert(other, parse_config(_config()), out)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["other", "recording"]


def test_a_failed_conversion_leaves_no_folder_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [_odom(100 * k, (float(k), 0.0, 0.0)) for k in range(3)]
    rows += [_pose2(0, (0.0, 0.0, 0.0), "odom"), _cloud("/car1/points", 0)]
    rows.append(("/car2/points", POINT_CLOUD2, 5, b"\x00\x09\x00\x00"))
    folder = write_bag(tmp_path / "recording", rows)
    wrong_world = _changed(("world_frame",), "earth")
    with pytest.raises(ConvertError) as none:
        convert(folder, parse_config(wrong_world), tmp_path / "scene")
    assert "No pose was converted" in str(none.value)
    assert "skipped 3: frame_id is not the world_frame of the configuration" in str(none.value)
    assert "not decoded: encapsulation 0x0009 is not plain CDR" in str(none.value)
    framed = _config()
    framed["time"] = _frames("/car2/points", 1, 100)
    with pytest.raises(ConvertError) as no_steps:
        convert(folder, parse_config(framed), tmp_path / "scene")
    assert "No message of time.frames.topic /car2/points was converted" in str(no_steps.value)
    assert "not decoded: encapsulation 0x0009 is not plain CDR" in str(no_steps.value)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["recording"]
    deep = tmp_path / "new" / "library" / "scene"  # neither parent exists
    with pytest.raises(ConvertError, match="No pose was converted"):
        convert(folder, parse_config(wrong_world), deep)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["recording"]
    monkeypatch.setattr("coperceive.ros2.convert.MAX_SCENE_POINT_BYTES", 47)  # one sweep is 48
    with pytest.raises(ConvertError, match="need more than 47 bytes.*Convert a shorter recording"):
        convert(folder, parse_config(_config()), deep)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["recording"]
    monkeypatch.setattr("coperceive.ros2.convert.MAX_SCENE_POINT_BYTES", 48)

    def disk_full(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("coperceive.ros2.convert.write_scene", disk_full)
    with pytest.raises(OSError, match="disk full"):  # after the folders were created
        convert(folder, parse_config(_config()), deep)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["recording"]
    (tmp_path / "new").mkdir()
    (tmp_path / "new" / "mine.txt").write_text("kept", encoding="utf-8")
    with pytest.raises(OSError, match="disk full"):
        convert(folder, parse_config(_config()), deep)
    assert sorted(path.name for path in (tmp_path / "new").iterdir()) == ["mine.txt"]


def test_a_folder_left_by_an_earlier_run_is_refused_and_kept(tmp_path: Path) -> None:
    folder, config, out = _run(tmp_path, _standard_rows())
    stale = tmp_path / f"yard-run.{os.getpid()}.partial"
    stale.mkdir()
    (stale / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ConvertError, match="is left from an earlier run. Remove it, then run"):
        convert(folder, config, out)
    assert (stale / "manifest.json").read_text(encoding="utf-8") == "{}" and not out.exists()


def test_reasons_and_unread_types_are_capped_under_a_label_that_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _standard_rows()
    rows.append(_pose2(600, (10.0, 6.0, 0.5), "car2/odom"))
    late = pose_stamped(T0, 1_000_000_000, "map", (0.0, 0.0, 0.0))
    rows.append(("/car2/pose", POSE_STAMPED, _receive(700), late))
    rows.append(("/car2/pose", POSE_STAMPED, _receive(800), b"\x00\x01\x00\x00\x07"))
    rows.append(("/car2/pose", POSE_STAMPED, _receive(900), b"\x00\x09\x00\x00"))
    folder, config, out = _run(tmp_path, rows)
    monkeypatch.setattr("coperceive.ros2.convert.MAX_REASONS", 2)
    report = convert(folder, config, out)
    _balanced(report)
    assert report.topics["/car2/pose"].skipped == {
        "frame_id is not the world_frame of the configuration": 1,
        "the header stamp's nanosec is a second or more": 1,
        "other reasons": 2,
    }
    assert list(report.unread.items())[2] == ("other types", 1) and len(report.unread) == 3
    text = format_report(report)
    assert "  skipped 2: other reasons" in text
    assert "topics not read: 1 (1 messages) of other types" in text


def test_zero_header_stamps_are_counted_and_the_summary_names_the_setting(tmp_path: Path) -> None:
    rows: list[Row] = []
    for k in range(3):  # a driver that never fills the stamp: only the receive time differs
        data = odometry(0, 0, "map", (float(k), 0.0, 0.0))
        rows.append(("/car1/odom", ODOMETRY, _receive(100 * k), data))
    rows += [_pose2(0, (10.0, 0.0, 0.0)), _cloud("/car1/points", 0), _cloud("/car2/points", 0)]
    folder, config, out = _run(tmp_path, rows)
    report = convert(folder, config, out)
    odom = report.topics["/car1/odom"]
    zero = "header stamps that are zero (time.stamp: header_or_receive uses the receive time)"
    assert (odom.read, odom.converted, odom.notes) == (3, 1, {zero: 3})
    assert f"  {zero}: 3" in format_report(report)
    assert report.topics["/car2/pose"].notes == {}
    raw = _config()
    raw["time"] = {"stamp": "header_or_receive"}
    report = convert(folder, parse_config(raw), tmp_path / "by-receive-time")
    odom = report.topics["/car1/odom"]
    assert (odom.read, odom.converted, odom.notes) == (3, 3, {})


def test_the_guides_example_configuration_is_valid() -> None:
    guide = Path(__file__).parents[1] / "docs" / "guides" / "ros2-recordings.md"
    text = guide.read_text(encoding="utf-8")
    block = text.split("```yaml\n", 1)[1].split("```", 1)[0]
    config = parse_config(yaml.safe_load(block))
    assert [agent.agent_id for agent in config.agents] == ["car1", "rsu1"]
    assert isinstance(config.agents[1].pose, SE3) and config.stamp == "header"
    assert [entry.topic for entry in config.agents[1].point_clouds] == ["/rsu1/points"]
    assert config.frames is not None and config.frames.topic == "/car1/points"
    assert (config.frames.tolerance_us, config.frames.max_pose_gap_us) == (50_000, 200_000)
    front = config.agents[0].cameras[0]
    assert (front.topic, front.sensor_id) == ("/car1/camera/image_raw", "front")
    assert _near(front.body_from_sensor.apply((0.0, 0.0, 1.0)), (2.5, 0.0, 1.5))  # depth: ahead


# --- camera images -------------------------------------------------------------------


@pytest.mark.parametrize("little", [True, False])
def test_an_image_decodes_field_by_field(little: bool) -> None:
    writer = image_writer(
        7,
        8,
        "camera_optical",
        bytes(range(30)),
        width=2,
        height=3,
        encoding="bgr8",
        step=10,
        is_bigendian=True,
        little=little,
    )
    message = cdr.decode(IMAGE, writer.done())
    assert isinstance(message, cdr.ImageMessage)
    assert message.header == cdr.Header(7, 8, "camera_optical")
    assert (message.height, message.width, message.encoding) == (3, 2, "bgr8")
    assert (message.is_bigendian, message.step, message.data) == (True, 10, bytes(range(30)))


def _picture(
    encoding: str, data: bytes, *, width: int = 2, height: int = 2, **more: Any
) -> cdr.ImageMessage:
    writer = image_writer(
        1, 2, "camera", data, width=width, height=height, encoding=encoding, **more
    )
    message = cdr.decode(IMAGE, writer.done())
    assert isinstance(message, cdr.ImageMessage)
    return message


def _pixels(png: bytes) -> tuple[str, list[Any]]:
    with Image.open(io.BytesIO(png), formats=["PNG"]) as opened:
        width, height = opened.size
        return opened.mode, [opened.getpixel((x, y)) for y in range(height) for x in range(width)]


RGB: list[tuple[int, ...]] = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (10, 20, 30)]  # row by row


def _flat(pixels: list[tuple[int, ...]]) -> bytes:
    return bytes(value for pixel in pixels for value in pixel)


@pytest.mark.parametrize(
    ("encoding", "data", "options", "mode", "want"),
    [
        ("rgb8", _flat(RGB), {}, "RGB", RGB),
        ("bgr8", _flat([pixel[::-1] for pixel in RGB]), {}, "RGB", RGB),
        ("rgba8", _flat([(*pixel, 128) for pixel in RGB]), {}, "RGBA", None),
        ("bgra8", _flat([(*pixel[::-1], 128) for pixel in RGB]), {}, "RGBA", None),
        ("mono8", bytes([0, 1, 254, 255]), {}, "L", [0, 1, 254, 255]),
        ("mono16", struct.pack("<4H", 1, 256, 4660, 65535), {}, None, [1, 256, 4660, 65535]),
        ("mono16", struct.pack(">4H", 1, 256, 4660, 65535), {"is_bigendian": True}, None, None),
    ],
)
def test_each_read_encoding_becomes_the_same_pixels_in_a_png(
    encoding: str, data: bytes, options: dict[str, Any], mode: str | None, want: list[Any] | None
) -> None:
    png, width, height = image_png(_picture(encoding, data, **options))
    assert (width, height) == (2, 2) and png.startswith(b"\x89PNG\r\n\x1a\n")
    got_mode, pixels = _pixels(png)
    if mode is not None:
        assert got_mode == mode
    if want is None:  # the alpha cases and big-endian mono16 compare with their twins
        want = [(*pixel, 128) for pixel in RGB] if mode == "RGBA" else [1, 256, 4660, 65535]
    assert pixels == want


def test_padding_after_each_row_is_left_out() -> None:
    rows = bytes([1, 2, 3, 4, 5, 6, 99, 99]) + bytes([7, 8, 9, 10, 11, 12, 99, 99])
    png, _, _ = image_png(_picture("rgb8", rows, step=8))
    assert _pixels(png) == ("RGB", [(1, 2, 3), (4, 5, 6), (7, 8, 9), (10, 11, 12)])


@pytest.mark.parametrize(
    ("encoding", "data", "options", "reason"),
    [
        ("bayer_rggb8", bytes(4), {}, "encoding 'bayer_rggb8' is not read (only rgb8, bgr8,"),
        ("yuv422", bytes(8), {}, "encoding 'yuv422' is not read"),
        ("8UC3", bytes(12), {}, "encoding '8UC3' is not read"),
        ("\x1b[31m" + "x" * 50, bytes(4), {}, "encoding '\\x1b[31m" + "x" * 27 + "' is not"),
        ("mono8", b"", {"width": 0, "step": 0}, "the image has no pixels"),
        ("mono8", b"", {"height": 0, "step": 2}, "the image has no pixels"),
        ("mono8", bytes(16_385), {"width": 16_385, "height": 1}, "larger than the limit (16384"),
        ("mono8", bytes(16_385), {"width": 1, "height": 16_385}, "larger than the limit"),
        ("rgb8", bytes(10), {"step": 5}, "step is less than width times the bytes of one pixel"),
        ("rgb8", bytes(11), {"step": 6}, "height times step is not the size of data"),
        ("rgb8", bytes(13), {"step": 6}, "height times step is not the size of data"),
        ("mono16", bytes(6), {"step": 3}, "step is less than width times the bytes of one pixel"),
    ],
)
def test_an_image_that_does_not_fit_is_refused_with_its_reason(
    encoding: str, data: bytes, options: dict[str, Any], reason: str
) -> None:
    with pytest.raises(Unconvertible) as refused:
        image_png(_picture(encoding, data, **options))
    assert reason in str(refused.value)


def test_the_image_limits_hold_at_their_exact_values(monkeypatch: pytest.MonkeyPatch) -> None:
    assert image_png(_picture("mono8", bytes(16_384), width=16_384, height=1))[1:] == (16_384, 1)
    monkeypatch.setattr("coperceive.ros2.convert.MAX_IMAGE_PIXELS", 6)
    assert image_png(_picture("mono8", bytes(6), width=3, height=2))[1:] == (3, 2)
    with pytest.raises(Unconvertible, match="larger than the limit"):
        image_png(_picture("mono8", bytes(7), width=7, height=1))


def _camera_rows(times: tuple[int, ...], size: tuple[int, int] = (2, 2)) -> list[Row]:
    width, height = size
    rows: list[Row] = []
    for ms in times:
        data = bytes([ms % 256, 0, 255 - ms % 256]) * (width * height)
        picture = image_writer(*_stamp(ms), "camera_optical", data, width=width, height=height)
        rows.append(("/car1/camera", IMAGE, _receive(ms), picture.done()))
    return rows


def _camera_config(frame: str = "optical") -> dict[str, Any]:
    raw = _config()
    mount = {"translation": [1.0, 0.0, 1.5], "rotation_xyzw": [0.0, 0.0, 0.0, 1.0]}
    camera = {"topic": "/car1/camera", "sensor": "front", "frame": frame, "body_from_sensor": mount}
    raw["agents"][0]["cameras"] = [camera]
    return raw


def test_camera_images_become_png_files_beside_the_scene(tmp_path: Path) -> None:
    rows = [row for row in _standard_rows() if row[0] != "/car1/image"]
    rows += _camera_rows((0, 100, 200, 300))
    rows += _camera_rows((400,), (3, 1))  # another size: the sensor then has none
    rows += _camera_rows((450,))  # car1 has no pose at 450 ms
    bad = image_writer(*_stamp(500), "camera_optical", bytes(4), width=2, height=2, step=6)
    rows.append(("/car1/camera", IMAGE, _receive(500), bad.done()))  # rgb8 needs 12 bytes
    folder, config, out = _run(tmp_path, rows, _camera_config())
    before = _digest(folder)
    report = convert(folder, config, out)
    assert _digest(folder) == before
    scene = read_scene(out)
    front = scene.sensor("car1", "front")
    assert front.modality is Modality.CAMERA
    assert (front.image_width_px, front.image_height_px, front.fx) == (None, None, None)
    assert front.body_from_sensor == SE3(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.5)  # optical: as given
    times = [_us(ms) for ms in (0, 100, 200, 300, 400, 450)]
    assert [image.time_us for image in scene.images] == times
    for image in scene.images:
        assert image.path == f"images/car1/front/{image.time_us}.png"
        assert image_path(scene, image.time_us, "car1", "front") == image.path
        mode, pixels = _pixels((out / image.path).read_bytes())
        ms = (image.time_us - _us(0)) // 1000
        assert mode == "RGB" and set(pixels) == {(ms % 256, 0, 255 - ms % 256)}
    row = report.topics["/car1/camera"]
    assert (row.role, row.read, row.converted) == ("camera", 7, 6)
    assert row.skipped == {"height times step is not the size of data": 1}
    assert row.frame_ids == {"camera_optical"}
    assert (report.images, report.unposed_images) == (6, 1)
    text = format_report(report)
    assert "camera /car1/camera (sensor_msgs/msg/Image): read 7, converted 6, skipped 1" in text
    assert "scene yard-run: poses 10, point sweeps 10, points 25, camera images 6" in text
    assert "warning: 1 camera images are at a time where their agent has no pose" in text
    _balanced(report)
    aggregate: Any = validate_root(out)["aggregate"]
    assert (aggregate["scenes_read"], aggregate["hard_failure_count"]) == (1, 0)
    same = tmp_path / "same-size"
    kept = [entry for entry in rows if entry[2] < _receive(400)]
    convert(write_bag(tmp_path / "second", kept), config, same)
    sized = read_scene(same).sensor("car1", "front")
    assert (sized.image_width_px, sized.image_height_px) == (2, 2)


def test_camera_folders_that_differ_only_in_case_are_refused() -> None:
    raw = _camera_config()
    raw["agents"][1]["id"] = "CAR1"
    raw["agents"][1]["cameras"] = [{**raw["agents"][0]["cameras"][0], "topic": "/car2/camera"}]
    with pytest.raises(ConfigError, match="the cameras car1/front and CAR1/front"):
        parse_config(raw)


def test_a_camera_link_frame_is_turned_into_the_optical_frame() -> None:
    link = parse_config(_camera_config("link")).agents[0].cameras[0].body_from_sensor
    assert _near(link.apply((0.0, 0.0, 1.0)), (2.0, 0.0, 1.5))  # depth: ahead of the car
    assert _near(link.apply((1.0, 0.0, 0.0)), (1.0, -1.0, 1.5))  # image right: to the right
    assert _near(link.apply((0.0, 1.0, 0.0)), (1.0, 0.0, 0.5))  # image down: down
    optical = parse_config(_camera_config()).agents[0].cameras[0].body_from_sensor
    assert _near(optical.apply((0.0, 0.0, 1.0)), (1.0, 0.0, 2.5))


def test_a_fixed_pose_agent_with_a_camera_only_and_images_on_time_steps(tmp_path: Path) -> None:
    raw = _camera_config()
    raw["agents"][0]["pose"] = {"fixed": _FIXED, "frame": "world"}
    raw["agents"][0]["point_clouds"] = []
    del raw["agents"][1]
    rows = _camera_rows((0, 130))
    folder, config, out = _run(tmp_path, rows, raw)
    convert(folder, config, out)
    assert read_scene(out).pose_times("car1") == (_us(0), _us(130))
    framed = _camera_config()
    framed["time"] = _frames("/car1/points", 20, 200)
    rows = [_odom(ms, (0.0, 0.0, 0.0)) for ms in (0, 200)] + [_pose2(0, (1.0, 0.0, 0.0))]
    rows += [_cloud("/car1/points", ms) for ms in (0, 100, 200)] + [_cloud("/car2/points", 0)]
    rows += _camera_rows((5, 15, 50, 210))
    folder = write_bag(tmp_path / "framed-recording", rows)
    report = convert(folder, parse_config(framed), tmp_path / "framed")
    scene = read_scene(tmp_path / "framed")
    assert [image.time_us for image in scene.images] == [_us(0), _us(200)]  # 5 and 210 moved
    mode, pixels = _pixels((tmp_path / "framed" / scene.images[0].path).read_bytes())
    assert (mode, set(pixels)) == ("RGB", {(5, 0, 250)})  # the nearer of 5 and 15 was kept
    assert report.topics["/car1/camera"].skipped == {
        "another message of this topic is at, or nearer to, the same time step": 1,
        "no time step within time.frames.tolerance_ms": 1,
    }
    assert "sweeps and images moved to the nearest stamp" in scene.clock.scale_note
    _balanced(report)


def test_camera_images_have_their_own_memory_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [row for row in _standard_rows() if row[0] != "/car1/image"] + _camera_rows((0,))
    folder, config, out = _run(tmp_path, rows, _camera_config())
    one = len(image_png(_picture("rgb8", bytes([0, 0, 255]) * 4))[0])  # the PNG of _camera_rows
    monkeypatch.setattr("coperceive.ros2.convert.MAX_SCENE_IMAGE_BYTES", one - 1)
    with pytest.raises(ConvertError, match="camera images of this recording need more than"):
        convert(folder, config, out)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["recording"]
    monkeypatch.setattr("coperceive.ros2.convert.MAX_SCENE_IMAGE_BYTES", one + 1000)
    assert convert(folder, config, out).images == 1


# --- time window ---------------------------------------------------------------------


def _window_rows() -> list[Row]:
    rows = [row for row in _standard_rows() if row[2] >= _receive(0)]  # the first is _receive(0)
    damaged = ("/car1/odom", ODOMETRY, _receive(450), b"\x00\x09\x00\x00")  # outside 0.1-0.3 s
    other = ("/car3/odom", ODOMETRY, _receive(450), odometry(0, 0, "map", (0.0, 0.0, 0.0)))
    return [*rows, damaged, other]


def test_a_time_window_reads_only_the_messages_received_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, config, out = _run(tmp_path, _window_rows())
    statements: list[str] = []

    def traced(file: Path) -> sqlite3.Connection:
        connection = connect(file)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr("coperceive.ros2.bag.connect", traced)
    report = convert(folder, config, out, Window(Decimal("0.1"), Decimal("0.3")))
    scene = read_scene(out)
    assert scene.pose_times("car1") == (_us(100), _us(200))  # 300 ms is the end: not included
    assert sorted({cloud.time_us for cloud in scene.point_clouds}) == [_us(100), _us(200)]
    assert [(row.read, row.converted) for row in report.topics.values()] == [(2, 2)] * 4
    assert report.topics["/car1/odom"].skipped == {}  # the damaged one is outside: not read
    assert report.unread == {"type 'nav_msgs/msg/Odometry' (not in the configuration)": 1}
    assert report.unread_messages == {"type 'nav_msgs/msg/Odometry' (not in the configuration)": 0}
    fetching = [text for text in statements if "CASE WHEN typeof(data)" in text]
    assert len(fetching) == 1 and "timestamp >= " in fetching[0] and "timestamp < " in fetching[0]
    window = (
        "time window: only messages received from 0.1 s after the recording's first message "
        f"(receive time {_receive(0)} ns) up to 0.3 s after it are read"
    )
    assert window in format_report(report)
    report = convert(folder, config, tmp_path / "open-end", Window(Decimal("0.35")))
    assert read_scene(tmp_path / "open-end").pose_times("car1") == (_us(400),)
    assert report.topics["/car1/odom"].skipped == {
        "not decoded: encapsulation 0x0009 is not plain CDR (0x0000 big-endian, 0x0001 little)": 1
    }
    assert "up to the end of the file are read" in format_report(report)


def test_a_window_without_a_pose_and_a_damaged_time_in_it_are_refused(tmp_path: Path) -> None:
    folder, config, out = _run(tmp_path, _window_rows())
    with pytest.raises(ConvertError) as empty:
        convert(folder, config, out, Window(Decimal(5), Decimal(6)))
    assert "No pose was converted" in str(empty.value) and "time window: only" in str(empty.value)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["recording"]
    _drop(
        folder,
        "INSERT INTO messages(topic_id, timestamp, data) "
        "SELECT id, 'soon', x'00010000' FROM topics WHERE name = '/car1/odom';",
    )
    with pytest.raises(BagError, match="a row of the messages table has no integer topic or time"):
        convert(folder, config, out, Window(Decimal(0), Decimal("0.2")))
    real = "SELECT id, -1.5, x'00010000' FROM topics WHERE name = '/car1/odom';"
    _drop(folder, f"INSERT INTO messages(topic_id, timestamp, data) {real}")  # the first time
    with pytest.raises(BagError, match="has no integer topic or time"):
        open_bag(folder).first_receive_ns()
    late = [(topic, kind, 2**63 - 10, data) for topic, kind, _, data in _window_rows()]
    with pytest.raises(ConvertError, match="ends after the latest receive time a recording"):
        convert(write_bag(tmp_path / "late", late), config, out, Window(end_s=Decimal(10)))
    assert not out.exists()


@pytest.mark.parametrize(
    ("start", "end", "match"),
    [
        (Decimal(2), Decimal(1), r"--end \(1 s\) is not later than --start \(2 s\)"),
        (Decimal(2), Decimal(2), "is not later than --start"),
        (Decimal(-1), None, "A time window bound of -1 s is not from 0 to 1000000000 s"),
        (Decimal(0), Decimal("NaN"), "A time window bound of NaN s"),
        (Decimal("Infinity"), None, "A time window bound of Infinity s"),
        (Decimal(0), Decimal("1000000000.1"), "is not from 0 to 1000000000 s"),
        (Decimal("0.5"), Decimal("0.5000000001"), r"later than --start \(0.5 s\), to the nano"),
        (Decimal("1e1"), Decimal(2), r"--end \(2 s\) is not later than --start \(10 s\)"),
    ],
)
def test_a_window_is_checked_before_anything_is_read(
    start: Decimal, end: Decimal | None, match: str
) -> None:
    with pytest.raises(ConvertError, match=match):
        Window(start, end)


def test_the_window_bounds_are_exact_nanoseconds() -> None:
    assert Window(Decimal("0.000000001"), Decimal("1.5")).bounds_ns(10) == (11, 1_500_000_010)
    assert Window(Decimal(10**9)).bounds_ns(0) == (10**18, None)


# --- the command ---------------------------------------------------------------------


def _command_files(tmp_path: Path) -> tuple[Path, Path]:
    folder = write_bag(tmp_path / "recording", _standard_rows())
    config = tmp_path / "topics.yaml"
    config.write_text(yaml.safe_dump(_config()), encoding="utf-8")
    return folder, config


def test_the_command_writes_the_scene_and_prints_the_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, config = _command_files(tmp_path)
    out = tmp_path / "library" / "yard-run"
    main(["ros2", "convert", str(folder), "--config", str(config), "--out", str(out)])
    printed = capsys.readouterr().out.splitlines()
    assert printed[0] == "pose /car1/odom (nav_msgs/msg/Odometry): read 5, converted 5, skipped 0"
    assert "  frame_id: 'lidar'" in printed
    assert "scene yard-run: poses 10, point sweeps 10, points 25" in printed
    assert printed[-1] == f"wrote {out}"
    assert read_scene(out).scene_id == "yard-run"


@pytest.mark.parametrize("problem", ["output", "config", "recording", "no_config", "fit"])
def test_the_command_exits_1_with_one_message_that_says_what_to_do(
    problem: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, config = _command_files(tmp_path)
    out = tmp_path / "scene"
    expected = {
        "output": "Choose a new folder for --out.",
        "config": "has the unknown key 'colour'",
        "recording": "is an MCAP file. Only the sqlite3 storage is read.",
        "no_config": "absent.yaml does not exist. Give the topic configuration file with --config.",
        "fit": "/car1/odom is not in the recording",
    }[problem]
    if problem == "output":
        out.mkdir()
        (out / "kept.txt").write_text("mine", encoding="utf-8")
    if problem == "config":
        config.write_text(yaml.safe_dump({**_config(), "colour": "red"}), encoding="utf-8")
    if problem == "recording":
        folder = tmp_path / "flight.mcap"
        folder.write_bytes(b"\x89MCAP0\r\n")
    if problem == "no_config":
        config = tmp_path / "absent.yaml"
    if problem == "fit":
        folder = write_bag(tmp_path / "small", [_cloud("/car1/points", 0)])
    with pytest.raises(SystemExit) as exit_info:
        main(["ros2", "convert", str(folder), "--config", str(config), "--out", str(out)])
    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == "" and expected in captured.err
    assert "Traceback" not in captured.err
    assert not (out / "manifest.json").exists()


def test_a_conversion_imports_nothing_of_ros(tmp_path: Path) -> None:
    folder, config = _command_files(tmp_path)
    argv = ["ros2", "convert", str(folder), "--config", str(config), "--out", str(tmp_path / "s")]
    probe = (
        "import json, sys\n"
        "from coperceive.cli import main\n"
        f"main({argv!r})\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True, timeout=120
    )
    loaded = set(json.loads(done.stdout.strip().splitlines()[-1]))
    assert {"coperceive.ros2.convert", "coperceive.ros2.cdr", "sqlite3"} <= loaded
    ros = ("rclpy", "rosbag2_py", "rosidl_runtime_py", "rosidl_parser", "rosbags", "mcap")
    assert not {name for name in loaded if name.split(".")[0] in ros}
    assert (tmp_path / "s" / "manifest.json").is_file()


def test_the_command_reads_a_time_window_and_refuses_a_bad_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = write_bag(tmp_path / "recording", _window_rows())
    config = tmp_path / "topics.yaml"
    config.write_text(yaml.safe_dump(_config()), encoding="utf-8")
    command = ["ros2", "convert", str(folder), "--config", str(config), "--out"]
    main([*command, str(tmp_path / "part"), "--start", "0.1", "--end", "0.3"])
    assert "time window: only messages received from 0.1 s" in capsys.readouterr().out
    assert read_scene(tmp_path / "part").pose_times("car1") == (_us(100), _us(200))
    main([*command, str(tmp_path / "tail"), "--start", "0.35"])
    assert read_scene(tmp_path / "tail").pose_times("car1") == (_us(400),)
    main([*command, str(tmp_path / "head"), "--end", "0.1"])
    assert read_scene(tmp_path / "head").pose_times("car1") == (_us(0),)
    capsys.readouterr()
    with pytest.raises(SystemExit) as wrong:
        main([*command, str(tmp_path / "x"), "--start", "3", "--end", "2"])
    assert wrong.value.code == 1
    assert "--end (2 s) is not later than --start (3 s)" in capsys.readouterr().err
    with pytest.raises(SystemExit) as typed:
        main([*command, str(tmp_path / "x"), "--start", "soon"])
    assert typed.value.code == 2
    assert "'soon' is not a number of seconds" in capsys.readouterr().err
    assert not (tmp_path / "x").exists()
