# SPDX-License-Identifier: Apache-2.0
"""Decoder for the CDR serialisation of a fixed list of ROS 2 message types.

Standard library only; nothing of ROS is imported. A recording is an untrusted file: every
length read from a message is checked against the bytes that remain, and against the limits
below, before anything is sliced or allocated. The layouts were compared with the public
interface definitions on 2026-12-27, not yet with a real recording; they are listed field by
field, with the sources, in ``docs/design/v02-b10-ros2-bridge.md``.

Plain CDR as ROS 2 writes it: a 4-byte encapsulation header (representation identifier,
options), then the body. A primitive is aligned to its own size, counted from the start of
the body. A string is a uint32 length that includes the terminating NUL, then the bytes. A
sequence is a uint32 count, then the elements. A fixed array has no count.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from dataclasses import dataclass

MAX_STRING_BYTES = 4096  # a frame id or a field name
MAX_POINT_FIELDS = 256  # entries of one PointCloud2 field table
MAX_TRAILING_BYTES = 3  # padding a writer may leave after the last field


class CdrError(ValueError):
    """One message could not be decoded. The message is skipped and counted."""


class Reader:
    """A cursor over one serialised message."""

    def __init__(self, data: bytes) -> None:
        if len(data) < 4:
            raise CdrError("shorter than the 4-byte encapsulation header")
        kind = (data[0] << 8) | data[1]  # the identifier itself is always big-endian
        if kind not in (0x0000, 0x0001):
            raise CdrError(
                f"encapsulation 0x{kind:04x} is not plain CDR (0x0000 big-endian, 0x0001 little)"
            )
        self._order = "<" if kind == 0x0001 else ">"
        self._data = data
        self._pos = 4

    def _need(self, size: int, what: str) -> None:
        left = max(0, len(self._data) - self._pos)
        if size > left:
            raise CdrError(f"{what} needs {size} bytes, {left} remain")

    def _number(self, code: str, size: int, what: str) -> int:
        self._pos += -(self._pos - 4) % size  # alignment counts from the start of the body
        self._need(size, what)
        (value,) = struct.unpack_from(self._order + code, self._data, self._pos)
        self._pos += size
        return int(value)

    def u8(self, what: str) -> int:
        return self._number("B", 1, what)

    def u32(self, what: str) -> int:
        return self._number("I", 4, what)

    def i32(self, what: str) -> int:
        return self._number("i", 4, what)

    def i64(self, what: str) -> int:
        return self._number("q", 8, what)

    def f64s(self, count: int, what: str, *, skip: bool = False) -> tuple[float, ...]:
        """``count`` float64 values of a struct or a fixed array (``skip``: pass over them)."""
        self._pos += -(self._pos - 4) % 8
        self._need(8 * count, what)
        start = self._pos
        self._pos += 8 * count
        return () if skip else struct.unpack_from(f"{self._order}{count}d", self._data, start)

    def string(self, what: str) -> str:
        length = self.u32(what)
        if length == 0:  # some writers leave out the NUL of an empty string
            return ""
        if length > MAX_STRING_BYTES + 1:
            raise CdrError(f"{what} is {length} bytes, more than the limit {MAX_STRING_BYTES}")
        self._need(length, what)
        raw = self._data[self._pos : self._pos + length]
        self._pos += length
        if raw[-1] != 0:
            raise CdrError(f"{what} does not end with NUL")
        try:
            return raw[:-1].decode("utf-8")
        except UnicodeDecodeError:
            raise CdrError(f"{what} is not UTF-8") from None

    def count(self, limit: int, least_bytes_each: int, what: str) -> int:
        """A sequence length, refused before any element is read or stored."""
        length = self.u32(what)
        if length > limit:
            raise CdrError(f"{what} has {length} elements, more than the limit {limit}")
        self._need(length * least_bytes_each, what)
        return length

    def octets(self, what: str) -> bytes:
        length = self.u32(what)
        self._need(length, what)
        raw = self._data[self._pos : self._pos + length]
        self._pos += length
        return raw

    def finish(self) -> None:
        left = len(self._data) - self._pos
        if left > MAX_TRAILING_BYTES:
            raise CdrError(
                f"{left} bytes follow the last field: the recording's definition of this "
                "message type is not the one this reader knows"
            )


@dataclass(frozen=True)
class Header:
    sec: int
    nanosec: int
    frame_id: str


@dataclass(frozen=True)
class PoseMessage:
    """What is read of a ``PoseStamped`` or an ``Odometry``, as ROS stores it."""

    header: Header
    position: tuple[float, float, float]
    orientation_xyzw: tuple[float, float, float, float]


@dataclass(frozen=True)
class PointField:
    name: str
    offset: int
    datatype: int
    count: int


@dataclass(frozen=True)
class PointCloud2:
    header: Header
    height: int
    width: int
    fields: tuple[PointField, ...]
    is_bigendian: bool
    point_step: int
    row_step: int
    data: bytes
    is_dense: bool


@dataclass(frozen=True)
class ImageMessage:
    """A ``sensor_msgs/msg/Image`` as stored: ``data`` is not yet checked against the sizes."""

    header: Header
    height: int
    width: int
    encoding: str
    is_bigendian: bool
    step: int  # bytes of one row in data
    data: bytes


Message = PoseMessage | PointCloud2 | ImageMessage


def read_header(reader: Reader) -> Header:
    sec = reader.i32("header.stamp.sec")
    nanosec = reader.u32("header.stamp.nanosec")
    return Header(sec, nanosec, reader.string("header.frame_id"))


def _pose(reader: Reader, header: Header, what: str) -> PoseMessage:
    x, y, z, qx, qy, qz, qw = reader.f64s(7, what)
    return PoseMessage(header, (x, y, z), (qx, qy, qz, qw))


def _pose_stamped(reader: Reader) -> PoseMessage:
    return _pose(reader, read_header(reader), "pose")


def _odometry(reader: Reader) -> PoseMessage:
    header = read_header(reader)
    reader.string("child_frame_id")
    message = _pose(reader, header, "pose.pose")
    reader.f64s(36, "pose.covariance", skip=True)
    reader.f64s(6, "twist.twist", skip=True)
    reader.f64s(36, "twist.covariance", skip=True)
    return message


def read_point_cloud2(reader: Reader) -> PointCloud2:
    header = read_header(reader)
    height = reader.u32("height")
    width = reader.u32("width")
    fields: list[PointField] = []
    for _ in range(reader.count(MAX_POINT_FIELDS, 14, "fields")):
        name = reader.string("fields.name")
        offset = reader.u32("fields.offset")
        datatype = reader.u8("fields.datatype")
        fields.append(PointField(name, offset, datatype, reader.u32("fields.count")))
    is_bigendian = reader.u8("is_bigendian") != 0
    point_step = reader.u32("point_step")
    row_step = reader.u32("row_step")
    data = reader.octets("data")
    is_dense = reader.u8("is_dense") != 0
    return PointCloud2(
        header, height, width, tuple(fields), is_bigendian, point_step, row_step, data, is_dense
    )


def _image(reader: Reader) -> ImageMessage:
    header = read_header(reader)
    height = reader.u32("height")
    width = reader.u32("width")
    encoding = reader.string("encoding")
    is_bigendian = reader.u8("is_bigendian") != 0
    step = reader.u32("step")
    return ImageMessage(header, height, width, encoding, is_bigendian, step, reader.octets("data"))


DECODERS: dict[str, Callable[[Reader], Message]] = {
    "geometry_msgs/msg/PoseStamped": _pose_stamped,
    "nav_msgs/msg/Odometry": _odometry,
    "sensor_msgs/msg/PointCloud2": read_point_cloud2,
    "sensor_msgs/msg/Image": _image,
}


def decode(type_name: str, data: bytes) -> Message:
    """One message of a type in :data:`DECODERS`. Raises :class:`CdrError` when it does not fit."""
    reader = Reader(data)
    message = DECODERS[type_name](reader)
    reader.finish()
    return message
