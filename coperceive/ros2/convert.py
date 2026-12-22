# SPDX-License-Identifier: Apache-2.0
"""Convert a recorded ROS 2 bag into one schema 1 scene, written by ``store.write_scene``.

Poses: ROS axes are x forward, y left, z up, right-handed, which is the scene's body
convention, so a pose changes only its quaternion order (ROS x, y, z, w; scene qw, qx, qy,
qz). Times are integer microseconds: ``sec * 1_000_000 + nanosec // 1000``. Point clouds
are decoded by their own field table. What cannot be converted is counted with its reason
and left out: nothing is guessed. Rules and limits: ``docs/design/v02-b10-ros2-bridge.md``.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import sys
from array import array
from bisect import bisect_left
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import compress
from operator import add
from pathlib import Path
from typing import TypeVar

from coperceive._version import version
from coperceive.adapters.naming import display_names
from coperceive.adapters.scene_paths import ScenePathError, safe_scene_id
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    Clock,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.ros2 import cdr
from coperceive.ros2.bag import MAX_MESSAGE_BYTES, Bag, Topic, open_bag
from coperceive.ros2.config import BridgeConfig, wxyz_from_ros
from coperceive.se3 import SE3, slerp
from coperceive.store import write_scene

ADAPTER = "ros2-recording"  # the adapter name COMPLETE.json records
MAX_SCENE_POINT_BYTES = 4 * 1024**3  # converted sweeps held in memory until the scene is written
MAX_POINT_STEP = 4096  # bytes of one point of a PointCloud2
MAX_REASONS = 12  # distinct reasons kept per table; the rest are counted under one label
POSE_TYPES = ("geometry_msgs/msg/PoseStamped", "nav_msgs/msg/Odometry")
CLOUD_TYPES = ("sensor_msgs/msg/PointCloud2",)
_SAME_TIME = "another message of this topic is at, or nearer to, the same time"
_NO_STEP = "no time step within time.frames.tolerance_ms"
_NO_POSE = "time steps without a pose (outside the recorded poses, or in too wide a gap)"
_AT_STEPS = "poses written at the time steps (recorded, or interpolated between two recorded)"
_ZERO_STAMP = "header stamps that are zero (time.stamp: header_or_receive uses the receive time)"
_STAMP_NOTES = {
    "header": "ROS 2 header stamp, sec * 1 000 000 + nanosec // 1000",
    "header_or_receive": "ROS 2 header stamp; the rosbag2 receive time where the stamp is 0",
    "receive": "rosbag2 receive time, nanoseconds // 1000 (header stamps not used)",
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


class ConvertError(ValueError):
    """The conversion was refused. The message says what the user can do."""


class Unconvertible(ValueError):
    """One decoded message cannot become scene data; it is skipped with this reason."""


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


@dataclass
class Report:
    scene_id: str
    topics: dict[str, TopicReport] = field(default_factory=dict[str, TopicReport])
    unread: dict[str, int] = field(default_factory=dict[str, int])  # type, reason -> topics
    unread_messages: dict[str, int] = field(default_factory=dict[str, int])  # same keys
    poses: int = 0
    sweeps: int = 0
    points: int = 0
    unposed: int = 0  # sweeps at a time where their agent has no pose


def _count(table: dict[str, int], reason: str, amount: int = 1, rest: str = "reasons") -> None:
    key = reason if reason in table or len(table) < MAX_REASONS else f"other {rest}"
    table[key] = table.get(key, 0) + amount


def convert(bag_path: Path, config: BridgeConfig, out: Path) -> Report:
    """Write the scene to ``out`` (new, or an empty folder), whose name becomes the scene's
    id, and say what was converted. Nothing is created before the scene is built."""
    bag = open_bag(bag_path)
    final = out.resolve()
    _check_output(out, final, bag)
    report = Report(final.name)
    _plan(config, bag.topics(), bag.message_counts(), report)
    poses, sweeps = _collect(bag, config, report)
    _write(_build(config, final.name, poses, sweeps, report), final)
    return report


def _write(scene: Scene, final: Path) -> None:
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
            marker = {
                "scene_id": scene.scene_id,
                "schema_version": SCHEMA_VERSION,
                "adapter": ADAPTER,
                "coperceive_version": version(),
            }
            text = json.dumps(marker, indent=2) + "\n"
            (staging / "COMPLETE.json").write_text(text, encoding="utf-8")
            if final.is_dir():
                final.rmdir()  # empty: checked before anything was read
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
    problems: list[str] = []
    for name, (role, types) in wanted.items():
        topic = available.get(name)
        if topic is None:
            problems.append(f"{name} is not in the recording")
        elif topic.type not in types:
            problems.append(f"{name} has type {topic.type!a}: a {role} is {' or '.join(types)}")
        elif topic.serialization_format != "cdr":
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
            known = topic.type in cdr.DECODERS
            why = "not in the configuration" if known else "type not read by this converter"
            what = f"type {ascii(topic.type[:80])} ({why})"
            _count(report.unread, what, 1, "types")
            _count(report.unread_messages, what, counts.get(name, 0), "types")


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


def _all_finite(values: array[float]) -> bool:
    try:
        return math.isfinite(math.fsum(values))  # one NaN or inf makes the sum not finite
    except (OverflowError, ValueError):  # inf and -inf together
        return False


def _collect(bag: Bag, config: BridgeConfig, report: Report) -> tuple[_Poses, _Sweeps]:
    """Decode every message of the configured topics."""
    poses: _Poses = {name: [] for name in report.topics}
    sweeps: _Sweeps = {name: [] for name in report.topics}
    held = 0
    for record in bag.messages(report.topics.keys()):
        row = report.topics[record.topic.name]
        row.read += 1
        try:
            if record.data is None:
                raise Unconvertible(f"larger than {MAX_MESSAGE_BYTES} bytes, or not a blob")
            if record.topic.type != row.type:
                raise Unconvertible("the recording lists this topic with another type too")
            message = cdr.decode(record.topic.type, record.data)
            if len(row.frame_ids) < 8:
                row.frame_ids.add(message.header.frame_id[:80])
            if config.stamp == "header" and (message.header.sec, message.header.nanosec) == (0, 0):
                _count(row.notes, _ZERO_STAMP)
            time_us = stamp_us(message.header, record.receive_ns, config.stamp)
            if time_us is None:
                raise Unconvertible("the header stamp's nanosec is a second or more")
            if isinstance(message, cdr.PoseMessage):
                if message.header.frame_id != config.world_frame:
                    raise Unconvertible("frame_id is not the world_frame of the configuration")
                poses[row.name].append((time_us, pose_from_ros(message)))
                continue
            blob, kept, dropped = points_from_cloud(message)
        except cdr.CdrError as exc:
            _count(row.skipped, f"not decoded: {exc}")
            continue
        except Unconvertible as exc:
            _count(row.skipped, str(exc))
            continue
        if dropped:
            _count(row.notes, "points left out because x, y or z is not finite", dropped)
        held += len(blob)
        if held > MAX_SCENE_POINT_BYTES:
            raise ConvertError(
                f"The point clouds of this recording need more than {MAX_SCENE_POINT_BYTES} "
                "bytes, and a scene is held in memory until it is written. Convert a "
                "shorter recording: cut this one with ROS 2's own tools first."
            )
        sweeps[row.name].append((time_us, (blob, kept)))
    return poses, sweeps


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

    One entry per time: the nearest wins, then the earlier; the other is counted as skipped.
    """
    placed: dict[int, tuple[int, _T]] = {}
    for time_us, item in sorted(entries, key=lambda entry: entry[0]):
        target = time_us if steps is None else _nearest(steps, time_us, tolerance_us)
        if target is None:
            _count(row.skipped, _NO_STEP)
            continue
        distance = abs(target - time_us)
        if target in placed:
            _count(row.skipped, _SAME_TIME)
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


def _build(
    config: BridgeConfig, scene_id: str, poses: _Poses, sweeps: _Sweeps, report: Report
) -> Scene:
    frames = config.frames
    steps: list[int] | None = None
    if frames is not None:
        steps = sorted({time_us for time_us, _ in sweeps[frames.topic]})
        if not steps:
            raise ConvertError(
                f"No message of time.frames.topic {frames.topic} was converted, so there "
                f"are no time steps. What was read:\n{format_report(report)}\nName another "
                "point cloud topic, or correct what the skipped lines say."
            )
    tolerance_us = 0 if frames is None else frames.tolerance_us
    agents: list[Agent] = []
    sensors: list[Sensor] = []
    clouds: list[PointCloud] = []
    for agent in config.agents:
        mine: list[PointCloud] = []
        for entry in agent.point_clouds:
            mount = entry.body_from_sensor
            sensors.append(Sensor(entry.sensor_id, agent.agent_id, Modality.LIDAR, mount))
            row = report.topics[entry.topic]
            for time_us, (blob, kept) in _place(sweeps[entry.topic], steps, tolerance_us, row):
                mine.append(PointCloud(agent.agent_id, entry.sensor_id, time_us, kept, blob))
        if isinstance(agent.pose, SE3):
            wanted = steps if steps is not None else sorted({cloud.time_us for cloud in mine})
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
        report.poses += len(samples)
        report.points += sum(cloud.count for cloud in mine)
        clouds.extend(mine)
        stamped = tuple(StampedPose(time_us, pose) for time_us, pose in samples)
        agents.append(Agent(agent.agent_id, agent.agent_type, stamped))
    report.sweeps = len(clouds)
    if report.poses == 0:
        raise ConvertError(
            "No pose was converted, so the scene would have no time step. What was read:\n"
            f"{format_report(report)}\nCheck world_frame and the pose topics in the "
            "configuration."
        )
    note = _STAMP_NOTES[config.stamp]
    if frames is not None:
        note += (
            f"; sweeps moved to the nearest stamp of {frames.topic} within "
            f"{frames.tolerance_us} us, poses interpolated at those stamps"
        )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=scene_id,
        world_frame=config.world_frame,
        clock=Clock("us", note),
        agents=display_names(agents),
        sensors=tuple(sensors),
        annotations=(),
        objects=(),
        point_clouds=tuple(clouds),
    )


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
    for what, number in report.unread.items():
        messages = report.unread_messages[what]
        lines.append(f"topics not read: {number} ({messages} messages) of {what}")
    lines.append(
        f"scene {report.scene_id}: poses {report.poses}, point sweeps {report.sweeps}, "
        f"points {report.points}"
    )
    if report.unposed:
        lines.append(
            f"warning: {report.unposed} point sweeps are at a time where their agent has no "
            "pose, and the viewer shows a sweep only where it has one. Without time.frames in "
            "the configuration, add it to put poses on the sweeps' time steps; with it, see "
            "the counts of time steps without a pose above."
        )
    return "\n".join(lines)
