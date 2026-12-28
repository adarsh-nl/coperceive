# SPDX-License-Identifier: Apache-2.0
"""Convert a recorded ROS 2 bag into one schema 1 scene, written by ``store.write_scene``.

Poses: ROS axes are x forward, y left, z up, right-handed, which is the scene's body
convention, so a pose changes only its quaternion order (ROS x, y, z, w; scene qw, qx, qy,
qz). Times are integer microseconds: ``sec * 1_000_000 + nanosec // 1000``. Point clouds
are decoded by their own field table; camera images become PNG files beside the scene.
Detected boxes become a predictions run beside the scene, or annotations when the
configuration says that a topic is ground truth (``coperceive/ros2/detections.py``).
What cannot be converted is counted with its reason and left out: nothing is guessed.
Rules and limits: ``docs/design/v02-b10-ros2-bridge.md``.
"""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import sys
from array import array
from bisect import bisect_left
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import partial
from itertools import compress
from operator import add
from pathlib import Path
from typing import TypeVar

from PIL import Image

from coperceive._version import version
from coperceive.adapters.naming import display_names
from coperceive.adapters.scene_paths import ScenePathError, safe_scene_id
from coperceive.diagnostics import shared_objects
from coperceive.evaluation.predictions import PredictionBox
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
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
from coperceive.ros2 import cdr, detections
from coperceive.ros2.bag import MAX_MESSAGE_BYTES, Bag, Topic, open_bag
from coperceive.ros2.config import BridgeConfig, SensorTopic, wxyz_from_ros
from coperceive.se3 import SE3, slerp
from coperceive.store import write_scene

ADAPTER = "ros2-recording"  # the adapter name COMPLETE.json records
MAX_SCENE_POINT_BYTES = 4 * 1024**3  # converted sweeps held in memory until the scene is written
MAX_SCENE_IMAGE_BYTES = 4 * 1024**3  # PNG bytes of the converted images, held the same way
MAX_SCENE_BOXES = 1_000_000  # converted boxes, held the same way
MAX_POINT_STEP = 4096  # bytes of one point of a PointCloud2
MAX_IMAGE_SIDE = 16_384  # pixels of an image's width or height
MAX_IMAGE_PIXELS = 64 * 1024**2  # pixels of one image (width x height)
MAX_WINDOW_SECONDS = Decimal(10**9)  # --start and --end
LAST_RECEIVE_NS = 2**63 - 1  # the largest integer SQLite stores, so the largest window bound
MAX_REASONS = 12  # distinct reasons kept per table; the rest are counted under one label
POSE_TYPES = ("geometry_msgs/msg/PoseStamped", "nav_msgs/msg/Odometry")
CLOUD_TYPES = ("sensor_msgs/msg/PointCloud2",)
IMAGE_TYPES = ("sensor_msgs/msg/Image",)
DETECTION_TYPES = (detections.DETECTIONS,)
CDR = "cdr"  # the one serialization format of a topic that is decoded
# Image encoding -> (bytes of one pixel, Pillow mode, the source byte of each output byte).
ENCODINGS: dict[str, tuple[int, str, tuple[int, ...]]] = {
    "rgb8": (3, "RGB", (0, 1, 2)),
    "bgr8": (3, "RGB", (2, 1, 0)),
    "rgba8": (4, "RGBA", (0, 1, 2, 3)),
    "bgra8": (4, "RGBA", (2, 1, 0, 3)),
    "mono8": (1, "L", (0,)),
    "mono16": (2, "I;16", (0, 1)),  # Pillow's I;16 is little-endian: (1, 0) when is_bigendian
}
_SAME_TIME = "another message of this topic is at the same time"
_NEARER = "another message of this topic is at, or nearer to, the same time step"
_NO_STEP = "no time step within time.frames.tolerance_ms"
_NO_POSE = "time steps without a pose (outside the recorded poses, or in too wide a gap)"
_AT_STEPS = "poses written at the time steps (recorded, or interpolated between two recorded)"
_NO_BOX_POSE = "no pose of the agent at the time of its boxes"
_ZERO_STAMP = "header stamps that are zero (time.stamp: header_or_receive uses the receive time)"
_BAG_CLOCK = "rosbag2 receive time"
_STAMP_NOTES = {
    "header": "ROS 2 header stamp, sec * 1 000 000 + nanosec // 1000",
    "header_or_receive": f"ROS 2 header stamp; the {_BAG_CLOCK} where the stamp is 0",
    "receive": f"{_BAG_CLOCK}, nanoseconds // 1000 (header stamps not used)",
}
# PointField datatype -> an empty array of that element type (INT8 .. FLOAT64).
_COLUMNS: dict[int, Callable[[], array[int] | array[float]]] = {
    1: lambda: array("b"),
    2: lambda: array("B"),
    3: lambda: array("h"),
    4: lambda: array("H"),
    5: lambda: array("i"),
    6: lambda: array("I"),
    7: lambda: array("f"),
    8: lambda: array("d"),
}
_T = TypeVar("_T")
_Poses = dict[str, list[tuple[int, SE3]]]  # by topic: (time_us, world <- body)
_Sweeps = dict[str, list[tuple[int, tuple[bytes, int]]]]  # by topic: (time_us, (bytes, points))
_Pictures = dict[str, list[tuple[int, tuple[bytes, int, int]]]]  # (time_us, (png, width, height))
_Boxes = dict[str, list[tuple[int, tuple[detections.Box, ...]]]]  # by topic: (time_us, boxes)
_PlacedBoxes = dict[str, dict[int, tuple[detections.Box, ...]]]  # by topic, then by time written


class ConvertError(ValueError):
    """The conversion was refused. The message says what the user can do."""


@dataclass(frozen=True)
class SceneParts:
    """What converted messages become: a scene, and what is written beside it."""

    scene: Scene
    files: dict[str, bytes]  # the image files, by their paths in the scene's folder
    predicted: list[PredictionBox] | None  # the predictions run's rows; None: no such message
    placed: _PlacedBoxes  # which message's boxes stand at each time, as they came in


class Unconvertible(ValueError):
    """One decoded message cannot become scene data; it is skipped with this reason."""


@dataclass(frozen=True)
class Window:
    """Read only the messages received from ``start_s`` up to, not including, ``end_s``
    seconds after the first message of the recording file. The query leaves the others
    out, so they are never fetched or decoded."""

    start_s: Decimal = Decimal(0)
    end_s: Decimal | None = None

    def __post_init__(self) -> None:
        for value in (self.start_s, self.end_s):
            if value is not None and not (value.is_finite() and 0 <= value <= MAX_WINDOW_SECONDS):
                raise ConvertError(
                    f"A time window bound of {value:f} s is not from 0 to {MAX_WINDOW_SECONDS} "
                    "s. Give --start and --end as seconds after the recording's first message."
                )
        if self.end_s is not None and _ns(self.end_s) <= _ns(self.start_s):
            raise ConvertError(
                f"--end ({self.end_s:f} s) is not later than --start ({self.start_s:f} s), to "
                "the nanosecond. Give an --end after the --start, or leave --end out to read "
                "to the end."
            )

    def bounds_ns(self, first_ns: int) -> tuple[int, int | None]:
        start = first_ns + _ns(self.start_s)
        return start, None if self.end_s is None else first_ns + _ns(self.end_s)


def _ns(seconds: Decimal) -> int:
    """Seconds as whole nanoseconds; finer digits are rounded to the nearest (half to even)."""
    return round(seconds * 1_000_000_000)


@dataclass
class TopicReport:
    name: str
    type: str
    role: str
    read: int = 0
    converted: int = 0
    skipped: dict[str, int] = field(default_factory=dict[str, int])  # reason -> messages
    notes: dict[str, int] = field(default_factory=dict[str, int])  # other counts, by what
    frame_ids: set[str] = field(default_factory=set[str])
    unmapped: set[str] = field(default_factory=set[str])  # class ids of boxes left out
    layout: str = ""  # of a recording's detections topic; "": the configuration's
    facts: list[str] = field(default_factory=list[str])  # said once, under the counts


@dataclass
class Report:
    scene_id: str
    topics: dict[str, TopicReport] = field(default_factory=dict[str, TopicReport])
    unread: dict[str, int] = field(default_factory=dict[str, int])  # type, reason -> topics
    unread_messages: dict[str, int] = field(default_factory=dict[str, int])  # same keys
    poses: int = 0
    sweeps: int = 0
    points: int = 0
    images: int = 0
    ground_truth: int = 0  # boxes written as annotations
    predictions: int = 0  # boxes written to the predictions run
    unposed: int = 0  # sweeps at a time where their agent has no pose
    unposed_images: int = 0  # the same for camera images
    unposed_boxes: int = 0  # the same for messages of boxes, which are not written
    window: str = ""  # the summary's line for a time window, empty without one
    framed: bool = False  # the configuration has time.frames


def _count(table: dict[str, int], reason: str, amount: int = 1, rest: str = "reasons") -> None:
    key = reason if reason in table or len(table) < MAX_REASONS else f"other {rest}"
    table[key] = table.get(key, 0) + amount


def merge_counts(row: TopicReport, scratch: TopicReport) -> None:
    """Add what ``scratch`` counted for one message (skip reasons, notes, ``frame_id``
    values) to ``row``, with the same limits as counting into ``row`` directly."""
    for reason, number in scratch.skipped.items():
        _count(row.skipped, reason, number)
    for reason, number in scratch.notes.items():
        _count(row.notes, reason, number)
    for name in sorted(scratch.frame_ids):
        if len(row.frame_ids) < 8:
            row.frame_ids.add(name)
    for name in sorted(scratch.unmapped):
        if len(row.unmapped) < 8:
            row.unmapped.add(name)


def convert(
    bag_path: Path,
    config: BridgeConfig,
    out: Path,
    window: Window | None = None,
    run_id: str | None = None,
) -> Report:
    """Write the scene to ``out`` (new, or an empty folder), whose name becomes the scene's
    id, and say what was converted. Nothing is created before the scene is built. A detector's
    boxes go to the predictions run ``run_id`` in the folder ``predictions`` beside ``out``."""
    bag = open_bag(bag_path)
    final = out.resolve()
    _check_output(out, final, bag)
    run = detections.plan_run(config, final, bag.folder, run_id)
    report = Report(final.name, framed=config.frames is not None)
    since: int | None = None
    until: int | None = None
    first = bag.first_receive_ns() if window is not None else None
    if window is not None and first is not None:
        since, until = window.bounds_ns(first)
        if (since if until is None else until) > LAST_RECEIVE_NS:  # until > since when set
            raise ConvertError(
                "The time window ends after the latest receive time a recording can hold: "
                f"the first message of {bag.file.name} was received at {first} ns. The file "
                "may be damaged: copy the recording again from where it was made."
            )
        start = (
            f"{window.start_s:f} s after the recording's first message (receive time {first} ns)"
        )
        end = "the end of the file" if window.end_s is None else f"{window.end_s:f} s after it"
        report.window = f"time window: only messages received from {start} up to {end} are read"
    _plan(config, bag.topics(), bag.message_counts(since, until), report)
    _choose_layouts(config, bag, report)
    poses, sweeps, pictures, boxes = _collect(bag, config, report, since, until)
    scene, files = _build(config, final.name, poses, sweeps, pictures, report, boxes)
    name = None if run is None else run.meta.run_id
    scene, predicted, _ = _with_boxes(config, scene, sweeps, boxes, report, name)
    with detections.written_run(None if predicted is None else run, predicted or ()):
        write_scene_folder(scene, files, final)
    return report


def write_scene_folder(scene: Scene, files: dict[str, bytes], final: Path) -> None:
    """Write through a sibling staging folder; a failure removes the folders this run made."""
    staging = final.with_name(f"{final.name}.{os.getpid()}.partial")  # hidden from the library
    made = [folder for folder in final.parents if not folder.exists()]  # deepest first
    try:
        final.parent.mkdir(parents=True, exist_ok=True)
        try:
            staging.mkdir()
        except FileExistsError:
            raise ConvertError(
                f"{staging} is left from an earlier run. Remove it, then run the command again."
            ) from None
        try:
            write_scene(scene, staging)
            for relative, data in files.items():  # paths made by _build from checked ids
                (staging / relative).parent.mkdir(parents=True, exist_ok=True)
                (staging / relative).write_bytes(data)
            marker = {
                "scene_id": scene.scene_id,
                "schema_version": SCHEMA_VERSION,
                "adapter": ADAPTER,
                "coperceive_version": version(),
            }
            text = json.dumps(marker, indent=2) + "\n"
            (staging / "COMPLETE.json").write_text(text, encoding="utf-8")
            if final.is_dir():
                # Found empty by _check_output before the database was opened (only
                # metadata.yaml and the file's first bytes had been read). rmdir removes
                # only an empty folder, so a file put there since then stops the rename.
                final.rmdir()
            staging.rename(final)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    except BaseException:
        for folder in made:
            with suppress(OSError):
                folder.rmdir()
        raise


def _check_output(out: Path, resolved: Path, bag: Bag) -> None:
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise ConvertError(f"{out} exists and is not a folder. Choose a new folder for --out.")
    if out.is_dir() and any(out.iterdir()):
        raise ConvertError(
            f"{out} is not empty, and the converter never writes into a folder that holds "
            "files. Choose a new folder for --out."
        )
    try:
        safe_scene_id(resolved.name)
    except ScenePathError as exc:
        why = f"the folder's name becomes the scene's id ({exc}). Choose another folder name."
        raise ConvertError(f"{out} cannot be used for --out: {why}") from None
    if bag.folder is not None:
        folder = bag.folder.resolve()
        if resolved == folder or folder in resolved.parents:
            raise ConvertError(
                f"{out} is inside the recording's folder {folder}, which is never written "
                "to. Choose a folder outside it for --out."
            )


def _plan(
    config: BridgeConfig, available: dict[str, Topic], counts: dict[str, int], report: Report
) -> None:
    """Check every configured topic against the recording and open its report row."""
    wanted: dict[str, tuple[str, tuple[str, ...]]] = {}
    for agent in config.agents:
        if isinstance(agent.pose, str):
            wanted[agent.pose] = ("pose", POSE_TYPES)
        for entry in agent.point_clouds:
            wanted[entry.topic] = ("point cloud", CLOUD_TYPES)
        for entry in agent.cameras:
            wanted[entry.topic] = ("camera", IMAGE_TYPES)
        for entry in agent.detections:
            wanted[entry.topic] = ("detections", DETECTION_TYPES)
    problems: list[str] = []
    for name, (role, types) in wanted.items():
        topic = available.get(name)
        if topic is None:
            problems.append(f"{name} is not in the recording")
        elif topic.type not in types:
            needs = "detections are" if role == "detections" else f"a {role} is"
            problems.append(f"{name} has type {topic.type!a}: {needs} {' or '.join(types)}")
        elif topic.serialization_format != CDR:
            problems.append(f"{name} is serialised as {topic.serialization_format!a}, not cdr")
        else:
            report.topics[name] = TopicReport(name, topic.type, role)
    if problems:
        names = ", ".join(sorted(ascii(name) for name in available)[:50])
        raise ConvertError(
            f"The configuration does not fit the recording: {'; '.join(problems)}. Topics in "
            f"the recording: {names}. Correct the topics in the configuration."
        )
    for name, topic in available.items():
        if name not in wanted:
            known = topic.type in cdr.DECODERS or topic.type in DETECTION_TYPES
            why = "not in the configuration" if known else "type not read by this converter"
            what = f"type {ascii(topic.type[:80])} ({why})"
            _count(report.unread, what, 1, "types")
            _count(report.unread_messages, what, counts.get(name, 0), "types")


def _choose_layouts(config: BridgeConfig, bag: Bag, report: Report) -> None:
    """Settle which layout of ``Detection3DArray`` each detections topic has, before a message
    is read."""
    entries = [entry for agent in config.agents for entry in agent.detections]
    definitions = bag.message_definitions(detections.DETECTIONS) if entries else []
    for entry in entries:
        layout, where = detections.choose_layout(entry, definitions)
        report.topics[entry.topic].layout = layout
        report.topics[entry.topic].facts.append(f"layout: {layout} (from {where})")


def stamp_us(header: cdr.Header, receive_ns: int, mode: str) -> int | None:
    """The message's time in microseconds, or None for a header stamp that is not a time."""
    unset = header.sec == 0 and header.nanosec == 0
    if mode == "receive" or (mode == "header_or_receive" and unset):
        return receive_ns // 1000
    if header.nanosec >= 1_000_000_000:
        return None
    return header.sec * 1_000_000 + header.nanosec // 1000


def pose_from_ros(message: cdr.PoseMessage) -> SE3:
    """``world <- body`` of one pose message; refused when it is not a rigid transform."""
    rotation = wxyz_from_ros(*message.orientation_xyzw)
    if rotation is None:
        raise Unconvertible("orientation is not a unit quaternion")
    if not all(math.isfinite(value) for value in message.position):
        raise Unconvertible("position is not finite")
    return SE3(*rotation, *message.position)


def points_from_cloud(cloud: cdr.PointCloud2) -> tuple[bytes, int, int]:
    """``(x y z intensity as little-endian float32, points kept, points left out)``.

    The fields named x, y, z (float32 or float64) and intensity (any numeric type; 0 when
    absent or not finite) are read at their offsets, whatever lies between them. A point
    whose x, y or z is not finite is left out, whether or not ``is_dense`` is set.
    """
    step, count = cloud.point_step, cloud.width * cloud.height
    if step > MAX_POINT_STEP:
        raise Unconvertible(f"point_step is more than the limit {MAX_POINT_STEP}")
    chosen: list[cdr.PointField | None] = []
    for name in ("x", "y", "z", "intensity"):
        matches = [item for item in cloud.fields if item.name == name]
        if not matches and name == "intensity":
            chosen.append(None)
            continue
        if len(matches) != 1:
            raise Unconvertible(f"the field table has {len(matches)} fields named {name}")
        make = _COLUMNS.get(matches[0].datatype)
        wrong = name != "intensity" and matches[0].datatype not in (7, 8)
        if make is None or wrong or matches[0].count != 1:
            raise Unconvertible(f"field {name} has a datatype or count that is not read")
        if matches[0].offset + make().itemsize > step:
            raise Unconvertible(f"field {name} ends after point_step")
        chosen.append(matches[0])
    row = cloud.width * step
    fits = cloud.row_step >= row and (cloud.height - 1) * cloud.row_step + row <= len(cloud.data)
    if count > 0 and not fits:
        raise Unconvertible("point_step, row_step, width and height do not fit the data")
    if count == 0:
        return b"", 0, 0
    if cloud.row_step == row:
        rows = cloud.data[: count * step]
    else:  # padding after each row
        starts = range(0, cloud.height * cloud.row_step, cloud.row_step)
        rows = b"".join(cloud.data[start : start + row] for start in starts)
    swap = cloud.is_bigendian != (sys.byteorder == "big")
    xs, ys, zs, intensity = (
        array("f", bytes(4 * count)) if item is None else _column(rows, item, step, count, swap)
        for item in chosen
    )
    # One mask byte per point, no list of points: x + y + z is finite exactly when all three are.
    if not _all_finite(intensity):
        intensity = array("f", (value if math.isfinite(value) else 0.0 for value in intensity))
    if not (_all_finite(xs) and _all_finite(ys) and _all_finite(zs)):
        keep = bytes(map(math.isfinite, map(add, map(add, xs, ys), zs)))
        xs, ys, zs, intensity = (
            array("f", compress(column, keep)) for column in (xs, ys, zs, intensity)
        )
    out = array("f", bytes(16 * len(xs)))
    out[0::4], out[1::4], out[2::4], out[3::4] = xs, ys, zs, intensity
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes(), len(xs), count - len(xs)


def _column(rows: bytes, item: cdr.PointField, step: int, count: int, swap: bool) -> array[float]:
    """One field of every point, as float32. ``rows`` holds exactly ``count`` points."""
    values = _COLUMNS[item.datatype]()
    size = values.itemsize
    packed = bytearray(size * count)
    for byte in range(size):
        packed[byte::size] = rows[item.offset + byte :: step]
    values.frombytes(packed)
    if swap:
        values.byteswap()
    return array("f", values)  # a float64 beyond the float32 range becomes inf, then left out


def image_png(image: cdr.ImageMessage) -> tuple[bytes, int, int]:
    """``(PNG file bytes, width, height)`` of one image, or :class:`Unconvertible`.

    Every size is checked against the limits and against the bytes the message holds
    before anything is copied; ``step`` may leave padding after each row."""
    known = ENCODINGS.get(image.encoding)
    if known is None:
        read = ", ".join(ENCODINGS)
        raise Unconvertible(f"encoding {ascii(image.encoding[:32])} is not read (only {read})")
    size, mode, order = known
    width, height = image.width, image.height
    if width == 0 or height == 0:
        raise Unconvertible("the image has no pixels (width or height is 0)")
    if max(width, height) > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
        raise Unconvertible(
            f"the image is larger than the limit ({MAX_IMAGE_SIDE} pixels a side, "
            f"{MAX_IMAGE_PIXELS} pixels)"
        )
    row = width * size
    if image.step < row:
        raise Unconvertible("step is less than width times the bytes of one pixel")
    if image.step * height != len(image.data):
        raise Unconvertible("height times step is not the size of data")
    if image.step == row:
        packed = image.data
    else:  # padding after each row
        starts = range(0, height * image.step, image.step)
        packed = b"".join(image.data[start : start + row] for start in starts)
    if mode == "I;16" and image.is_bigendian:
        order = (1, 0)
    if order != tuple(range(size)):
        moved = bytearray(len(packed))
        for target, source in enumerate(order):
            moved[target::size] = packed[source::size]
        packed = bytes(moved)
    buffer = io.BytesIO()
    Image.frombytes(mode, (width, height), packed).save(buffer, format="PNG")
    return buffer.getvalue(), width, height


def _all_finite(values: array[float]) -> bool:
    try:
        return math.isfinite(math.fsum(values))  # one NaN or inf makes the sum not finite
    except (OverflowError, ValueError):  # inf and -inf together
        return False


@dataclass(frozen=True)
class Converted:
    """One message as scene data at ``time_us``: exactly one of the four is set."""

    time_us: int
    pose: SE3 | None = None  # world <- body
    sweep: tuple[bytes, int] | None = None  # little-endian float32 x y z intensity, points
    picture: tuple[bytes, int, int] | None = None  # PNG file bytes, width, height
    boxes: tuple[detections.Box, ...] | None = None  # in the frame of the topic's configuration


def convert_message(
    row: TopicReport, data: bytes, receive_ns: int, config: BridgeConfig
) -> Converted:
    """One serialised message of the topic of ``row`` (its type is ``row.type``) as scene data.

    The one conversion of a message, for a recording and for live topics alike. The
    ``frame_id`` values, zero stamps and points left out are noted in ``row``; a message
    that cannot be converted raises :class:`Unconvertible` with the reason to count.
    """
    entry = config.detection_topic(row.name)
    try:
        if entry is None:
            message = cdr.decode(row.type, data)
        else:
            message = detections.decode(row.layout or entry.layout or "", data)
    except cdr.CdrError as exc:
        raise Unconvertible(f"not decoded: {exc}") from None
    if len(row.frame_ids) < 8:
        row.frame_ids.add(message.header.frame_id[:80])
    if config.stamp == "header" and (message.header.sec, message.header.nanosec) == (0, 0):
        _count(row.notes, _ZERO_STAMP)
    time_us = stamp_us(message.header, receive_ns, config.stamp)
    if time_us is None:
        raise Unconvertible("the header stamp's nanosec is a second or more")
    in_world = entry is not None and entry.frame is BoxFrame.WORLD
    if in_world or isinstance(message, cdr.PoseMessage):
        if message.header.frame_id != config.world_frame:
            raise Unconvertible("frame_id is not the world_frame of the configuration")
    if isinstance(message, detections.DetectionArray):
        found: tuple[detections.Box, ...] = ()
        if entry is not None:  # always: only these topics are decoded as detections
            note = partial(_count, row.notes)
            found = detections.boxes_from_ros(message, entry, note, row.unmapped)
        return Converted(time_us, boxes=found)
    if isinstance(message, cdr.PoseMessage):
        return Converted(time_us, pose=pose_from_ros(message))
    if isinstance(message, cdr.ImageMessage):
        return Converted(time_us, picture=image_png(message))
    blob, kept, dropped = points_from_cloud(message)
    if dropped:
        _count(row.notes, "points left out because x, y or z is not finite", dropped)
    return Converted(time_us, sweep=(blob, kept))


def _collect(
    bag: Bag, config: BridgeConfig, report: Report, since: int | None, until: int | None
) -> tuple[_Poses, _Sweeps, _Pictures, _Boxes]:
    """Decode every message of the configured topics (in the time window, when one is set)."""
    poses: _Poses = {name: [] for name in report.topics}
    sweeps: _Sweeps = {name: [] for name in report.topics}
    pictures: _Pictures = {name: [] for name in report.topics}
    boxes: _Boxes = {name: [] for name in report.topics}
    held = held_images = held_boxes = 0
    for record in bag.messages(report.topics.keys(), since, until):
        row = report.topics[record.topic.name]
        row.read += 1
        try:
            if record.data is None:
                raise Unconvertible(f"larger than {MAX_MESSAGE_BYTES} bytes, or not a blob")
            if record.topic.type != row.type:
                raise Unconvertible("the recording lists this topic with another type too")
            if record.topic.serialization_format != CDR:
                why = "the recording lists this topic with another serialization format too"
                raise Unconvertible(why)
            item = convert_message(row, record.data, record.receive_ns, config)
        except Unconvertible as exc:
            _count(row.skipped, str(exc))
            continue
        if item.pose is not None:
            poses[row.name].append((item.time_us, item.pose))
        elif item.picture is not None:
            held_images += len(item.picture[0])
            if held_images > MAX_SCENE_IMAGE_BYTES:
                raise ConvertError(
                    f"The camera images of this recording need more than "
                    f"{MAX_SCENE_IMAGE_BYTES} bytes as PNG, and a scene is held in memory "
                    "until it is written. Convert a part of it with --start and --end."
                )
            pictures[row.name].append((item.time_us, item.picture))
        elif item.sweep is not None:
            held += len(item.sweep[0])
            if held > MAX_SCENE_POINT_BYTES:
                raise ConvertError(
                    f"The point clouds of this recording need more than {MAX_SCENE_POINT_BYTES} "
                    "bytes, and a scene is held in memory until it is written. Convert a "
                    "shorter recording: choose a part of it with --start and --end."
                )
            sweeps[row.name].append((item.time_us, item.sweep))
        elif item.boxes is not None:
            held_boxes += len(item.boxes)
            if held_boxes > MAX_SCENE_BOXES:
                raise ConvertError(
                    f"The detections of this recording hold more than {MAX_SCENE_BOXES} boxes, and "
                    "a scene is held in memory until it is written. Convert a part of it with "
                    "--start and --end, or set min_score."
                )
            boxes[row.name].append((item.time_us, item.boxes))
    return poses, sweeps, pictures, boxes


def _nearest(steps: list[int], time_us: int, tolerance_us: int) -> int | None:
    """The step nearest to ``time_us`` within the tolerance; of two equally near, the earlier."""
    at = bisect_left(steps, time_us)
    best: int | None = None
    for step in steps[max(0, at - 1) : at + 1]:
        near = abs(step - time_us) <= tolerance_us
        if near and (best is None or abs(step - time_us) < abs(best - time_us)):
            best = step
    return best


def _place(
    entries: list[tuple[int, _T]], steps: list[int] | None, tolerance_us: int, row: TopicReport
) -> list[tuple[int, _T]]:
    """Each entry at its final time: its own, or the nearest time step within the tolerance.

    One entry per time. At its own time the first recorded is kept; at a time step the
    nearest is kept, then the earlier. The other is counted as skipped.
    """
    placed: dict[int, tuple[int, _T]] = {}
    ordered = entries if steps is None else sorted(entries, key=lambda entry: entry[0])
    for time_us, item in ordered:
        target = time_us if steps is None else _nearest(steps, time_us, tolerance_us)
        if target is None:
            _count(row.skipped, _NO_STEP)
            continue
        distance = abs(target - time_us)
        if target in placed:
            _count(row.skipped, _SAME_TIME if steps is None else _NEARER)
            if distance >= placed[target][0]:
                continue
        placed[target] = (distance, item)
    row.converted = len(placed)
    return [(time_us, placed[time_us][1]) for time_us in sorted(placed)]


def _pose_at(times: list[int], poses: list[SE3], time_us: int, max_gap_us: int) -> SE3 | None:
    """The recorded pose at ``time_us``, or the scene format's own interpolation between
    its two neighbours when they are at most ``max_gap_us`` apart. Never extrapolated."""
    at = bisect_left(times, time_us)
    if at < len(times) and times[at] == time_us:
        return poses[at]
    if at == 0 or at == len(times) or times[at] - times[at - 1] > max_gap_us:
        return None
    fraction = (time_us - times[at - 1]) / (times[at] - times[at - 1])
    return slerp(poses[at - 1], poses[at], fraction)


def _pictures(
    agent_id: str,
    entry: SensorTopic,
    found: list[tuple[int, tuple[bytes, int, int]]],
    files: dict[str, bytes],
) -> tuple[Sensor, list[ImageRef]]:
    """The camera sensor and its image rows; each PNG goes into ``files`` under its path.
    The image size is written to the sensor when every image of the topic has the same."""
    refs: list[ImageRef] = []
    sizes = {(width, height) for _, (_, width, height) in found}
    for time_us, (png, _, _) in found:
        path = f"images/{agent_id}/{entry.sensor_id}/{time_us}.png"
        files[path] = png
        refs.append(ImageRef(agent_id, entry.sensor_id, time_us, path))
    width, height = next(iter(sizes)) if len(sizes) == 1 else (None, None)
    mount = entry.body_from_sensor
    sensor = Sensor(entry.sensor_id, agent_id, Modality.CAMERA, mount, width, height)
    return sensor, refs


def _build(
    config: BridgeConfig,
    scene_id: str,
    poses: _Poses,
    sweeps: _Sweeps,
    pictures: _Pictures,
    report: Report,
    boxes: _Boxes,
) -> tuple[Scene, dict[str, bytes]]:
    """The scene, and the image files to write beside it by their scene-relative paths. Of
    ``boxes`` only the times are used, for a fixed pose: :func:`_with_boxes` writes them."""
    frames = config.frames
    steps: list[int] | None = None
    if frames is not None:
        steps = sorted({time_us for time_us, _ in sweeps[frames.topic]})
        if not steps:
            raise ConvertError(
                f"No message of time.frames.topic {frames.topic} was converted, so there "
                f"are no time steps. What was read:\n{format_report(report)}\nName another "
                "point cloud topic, or correct what the skipped lines say." + _wider(report)
            )
    tolerance_us = 0 if frames is None else frames.tolerance_us
    agents: list[Agent] = []
    sensors: list[Sensor] = []
    clouds: list[PointCloud] = []
    images: list[ImageRef] = []
    files: dict[str, bytes] = {}
    for agent in config.agents:
        mine: list[PointCloud] = []
        for entry in agent.point_clouds:
            mount = entry.body_from_sensor
            sensors.append(Sensor(entry.sensor_id, agent.agent_id, Modality.LIDAR, mount))
            row = report.topics[entry.topic]
            for time_us, (blob, kept) in _place(sweeps[entry.topic], steps, tolerance_us, row):
                mine.append(PointCloud(agent.agent_id, entry.sensor_id, time_us, kept, blob))
        seen: list[ImageRef] = []
        for entry in agent.cameras:
            row = report.topics[entry.topic]
            found = _place(pictures[entry.topic], steps, tolerance_us, row)
            sensor, refs = _pictures(agent.agent_id, entry, found, files)
            sensors.append(sensor)
            seen.extend(refs)
        if isinstance(agent.pose, SE3):
            own = {cloud.time_us for cloud in mine} | {image.time_us for image in seen}
            own.update(when for entry in agent.detections for when, _ in boxes[entry.topic])
            wanted = steps if steps is not None else sorted(own)
            samples = [(time_us, agent.pose) for time_us in wanted]
        else:
            row = report.topics[agent.pose]
            samples = _place(poses[agent.pose], None, 0, row)
            if frames is not None and steps is not None:
                times = [time_us for time_us, _ in samples]
                recorded = [pose for _, pose in samples]
                at_steps: list[tuple[int, SE3]] = []
                for step in steps:
                    pose = _pose_at(times, recorded, step, frames.max_pose_gap_us)
                    if pose is not None:
                        at_steps.append((step, pose))
                _count(row.notes, _AT_STEPS, len(at_steps))
                if len(at_steps) < len(steps):
                    _count(row.notes, _NO_POSE, len(steps) - len(at_steps))
                samples = at_steps
        posed = {time_us for time_us, _ in samples}
        report.unposed += sum(1 for cloud in mine if cloud.time_us not in posed)
        report.unposed_images += sum(1 for image in seen if image.time_us not in posed)
        report.poses += len(samples)
        report.points += sum(cloud.count for cloud in mine)
        clouds.extend(mine)
        images.extend(seen)
        stamped = tuple(StampedPose(time_us, pose) for time_us, pose in samples)
        agents.append(Agent(agent.agent_id, agent.agent_type, stamped))
    report.sweeps = len(clouds)
    report.images = len(images)
    if report.poses == 0:
        raise ConvertError(
            "No pose was converted, so the scene would have no time step. What was read:\n"
            f"{format_report(report)}\nCheck world_frame and the pose topics in the "
            "configuration." + _wider(report)
        )
    note = _STAMP_NOTES[config.stamp]
    if frames is not None:
        boxed = any(agent.detections for agent in config.agents)
        note += (
            f"; sweeps{', images and boxes' if boxed else ' and images'} moved to the nearest "
            f"stamp of {frames.topic} within "
            f"{frames.tolerance_us} us, poses interpolated at those stamps"
        )
    scene = Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=scene_id,
        world_frame=config.world_frame,
        clock=Clock("us", note),
        agents=display_names(agents),
        sensors=tuple(sensors),
        annotations=(),
        objects=(),
        point_clouds=tuple(clouds),
        images=tuple(images),
    )
    return scene, files


def scene_from_messages(
    config: BridgeConfig,
    scene_id: str,
    messages: Iterable[tuple[str, Converted]],
    report: Report,
    run_id: str | None = None,
) -> SceneParts:
    """The scene and the predictions :func:`convert` would write for these converted messages
    of a live session, each with its topic, in the order they came. ``report`` has a row for
    every configured topic, and ``run_id`` names the predictions run in it. One thing differs:
    a live receive time is this computer's, which the clock's note says."""
    poses: _Poses = {name: [] for name in report.topics}
    sweeps: _Sweeps = {name: [] for name in report.topics}
    pictures: _Pictures = {name: [] for name in report.topics}
    boxes: _Boxes = {name: [] for name in report.topics}
    for name, item in messages:
        if item.pose is not None:
            poses[name].append((item.time_us, item.pose))
        elif item.sweep is not None:
            sweeps[name].append((item.time_us, item.sweep))
        elif item.picture is not None:
            pictures[name].append((item.time_us, item.picture))
        elif item.boxes is not None:
            boxes[name].append((item.time_us, item.boxes))
    scene, files = _build(config, scene_id, poses, sweeps, pictures, report, boxes)
    note = scene.clock.scale_note.replace(_BAG_CLOCK, "live receive time of this computer")
    scene = replace(scene, clock=Clock(scene.clock.unit, note))
    scene, predicted, placed = _with_boxes(config, scene, sweeps, boxes, report, run_id)
    return SceneParts(scene, files, predicted, placed)


def _with_boxes(
    config: BridgeConfig,
    scene: Scene,
    sweeps: _Sweeps,
    boxes: _Boxes,
    report: Report,
    run_id: str | None,
) -> tuple[Scene, list[PredictionBox] | None, _PlacedBoxes]:
    """The scene with the ground truth boxes as annotations, and a detector's boxes as rows of
    the predictions run ``run_id``: None when no message of a detector was converted, because an
    empty run would say that it looked and found nothing. Messages find their time as sweeps do;
    one at a time where its agent has no pose is counted: its boxes have no place there."""
    steps: list[int] | None = None
    if config.frames is not None:
        steps = sorted({time_us for time_us, _ in sweeps[config.frames.topic]})
    tolerance_us = 0 if config.frames is None else config.frames.tolerance_us
    annotations: list[Annotation] = []
    predicted: list[PredictionBox] = []
    placed: _PlacedBoxes = {}
    looked = False  # a detector's message was converted
    agents: list[Agent] = []
    for agent, written in zip(config.agents, scene.agents, strict=True):
        posed = {pose.time_us for pose in written.poses}
        said = dict(written.platform)
        for entry in agent.detections:
            row = report.topics[entry.topic]
            number = 0
            for time_us, found in _place(boxes[entry.topic], steps, tolerance_us, row):
                if time_us not in posed:
                    row.converted -= 1
                    _count(row.skipped, _NO_BOX_POSE)
                    report.unposed_boxes += 1
                    continue
                number += len(found)
                placed.setdefault(entry.topic, {})[time_us] = found
                for box in found:
                    if entry.ground_truth:
                        annotations.append(
                            detections.annotation(written.agent_id, entry, time_us, box)
                        )
                    else:
                        predicted.append(
                            detections.prediction(
                                scene.scene_id, written.agent_id, entry, time_us, box
                            )
                        )
            if row.converted == 0:
                row.facts.append("no message was converted, so nothing is written for this topic")
            elif entry.ground_truth:
                row.facts.append(
                    f"boxes {number}: written as ground truth, into the scene's annotations, "
                    "because the configuration says ground_truth: true"
                )
                said["ros2_ground_truth"] = entry.topic
                report.ground_truth += number
            else:
                looked = True
                where = f"predictions run {run_id}, source {entry.source}"
                row.facts.append(
                    f"boxes {number}: written as a detector's output, not as ground truth, into "
                    f"the {where}"
                )
                said[f"ros2_predictions_{entry.source}"] = f"{entry.topic} ({where})"
                report.predictions += number
        agents.append(replace(written, platform=tuple(said.items())))
    for entry in (entry for agent in config.agents for entry in agent.detections):
        row = report.topics[entry.topic]
        if looked and row.converted == 0 and not entry.ground_truth:
            row.facts.append(
                "another detections topic was written, so the predictions run covers this scene: "
                f"if source {entry.source} of this agent has boxes in another scene of the run, "
                "evaluation counts this agent's ground truth here as missed by it"
            )
    objects = shared_objects(annotations)
    return (
        replace(scene, agents=tuple(agents), annotations=tuple(annotations), objects=objects),
        predicted if looked else None,
        placed,
    )


def _wider(report: Report) -> str:
    """The last sentence of a refusal for a whole conversion when a time window is set."""
    return " Or widen the time window: --start and --end." if report.window else ""


def format_report(report: Report) -> str:
    """The summary the command prints: per topic read, converted and skipped, then totals."""
    lines: list[str] = []
    for row in report.topics.values():
        skipped = sum(row.skipped.values())
        lines.append(
            f"{row.role} {row.name} ({row.type}): read {row.read}, converted {row.converted}, "
            f"skipped {skipped}"
        )
        lines.extend(f"  skipped {number}: {reason}" for reason, number in row.skipped.items())
        lines.extend(f"  {reason}: {number}" for reason, number in row.notes.items())
        if row.frame_ids:
            names = ", ".join(sorted(ascii(name) for name in row.frame_ids))
            lines.append(f"  frame_id: {names}")
        if row.unmapped:
            names = ", ".join(sorted(ascii(name) for name in row.unmapped))
            lines.append(f"  class ids not in classes: {names}")
        lines.extend(f"  {fact}" for fact in row.facts)
    for what, number in report.unread.items():
        messages = report.unread_messages[what]
        lines.append(f"topics not read: {number} ({messages} messages) of {what}")
    if report.window:
        lines.append(report.window)
    images = f", camera images {report.images}" if report.images else ""
    if any(row.role == "detections" for row in report.topics.values()):
        images += (
            f", ground truth boxes {report.ground_truth}, predicted boxes {report.predictions}"
        )
    lines.append(
        f"scene {report.scene_id}: poses {report.poses}, point sweeps {report.sweeps}, "
        f"points {report.points}{images}"
    )
    advice = (
        "See the counts of time steps without a pose above."
        if report.framed
        else "Every message keeps its own time: this fits a recording whose poses are "
        "stamped with the scan times. For another recording, add time.frames to the "
        "configuration."
    )
    if report.unposed:
        lines.append(
            f"warning: {report.unposed} point sweeps are at a time where their agent has no "
            f"pose, and the viewer shows a sweep only where it has one. {advice}"
        )
    if report.unposed_images:
        lines.append(
            f"warning: {report.unposed_images} camera images are at a time where their agent "
            "has no pose, and the viewer shows an image only where it has one."
        )
    if report.unposed_boxes:
        steps = "" if report.framed else " Its time steps are the stamps of a point cloud topic."
        lines.append(
            f"warning: {report.unposed_boxes} messages of boxes are at a time where their agent "
            f"has no pose, so their boxes are not written. {advice}{steps}"
        )
    return "\n".join(lines)
