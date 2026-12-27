# SPDX-License-Identifier: Apache-2.0
"""The topic configuration of ``coperceive ros2 convert`` (YAML, version 1).

It says which topic is which agent's pose, point cloud, camera stream or detected boxes, the
frame each topic's data is in, which timestamp is used and, optionally, common time steps. Every key
is checked: an unknown key is an error, never ignored. The scene's id is not a key: it is
the name of the output folder. The field table is in ``docs/guides/ros2-recordings.md``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from coperceive.adapters.scene_paths import ScenePathError, safe_scene_id
from coperceive.model import AgentType, BoxFrame
from coperceive.se3 import SE3

CONFIG_VERSION = 1
STAMP_MODES = ("header", "header_or_receive", "receive")
# The major versions of the vision_msgs package. 3 and 4 have the same Detection3DArray.
LAYOUTS = ("vision_msgs_1", "vision_msgs_2", "vision_msgs_3", "vision_msgs_4")
QUATERNION_TOLERANCE = 1e-3  # how far from length 1 a quaternion may be before it is refused
# A camera's link frame (x forward, y left, z up, as ROS names body-like frames) <- its
# optical frame (x right, y down, z forward), which is the scene format's camera frame.
LINK_FROM_OPTICAL = SE3.from_matrix(((0.0, 0.0, 1.0), (-1.0, 0.0, 0.0), (0.0, -1.0, 0.0)))
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class ConfigError(ValueError):
    """The configuration is not valid. The message names the key and what to write."""


@dataclass(frozen=True)
class SensorTopic:
    topic: str
    sensor_id: str
    body_from_sensor: SE3


@dataclass(frozen=True)
class DetectionTopic:
    """A ``Detection3DArray`` topic. Its boxes are a detector's output, written as predictions
    under ``source``, unless the configuration says that they are ground truth."""

    topic: str
    frame: BoxFrame  # of the boxes once ``body_from_sensor`` is applied
    body_from_sensor: SE3  # identity for the frames body and world
    classes: dict[str, str]  # the detector's class id -> the scene's category
    source: str | None  # None: ground_truth: true
    min_score: float | None = None
    layout: str | None = None  # one of LAYOUTS, for data that carries no message definition
    shared_ids: bool = False  # ground truth only: one id is one object, whichever agent names it

    @property
    def ground_truth(self) -> bool:
        return self.source is None


@dataclass(frozen=True)
class AgentConfig:
    agent_id: str
    agent_type: AgentType
    pose: str | SE3  # a pose topic, or the pose of an agent that never moves
    point_clouds: tuple[SensorTopic, ...] = ()
    cameras: tuple[SensorTopic, ...] = ()  # body_from_sensor: body <- optical frame
    detections: tuple[DetectionTopic, ...] = ()


@dataclass(frozen=True)
class Frames:
    """Common time steps: the stamps of one topic, with the two limits that go with them."""

    topic: str
    tolerance_us: int
    max_pose_gap_us: int


@dataclass(frozen=True)
class BridgeConfig:
    world_frame: str
    agents: tuple[AgentConfig, ...]
    stamp: str = "header"
    frames: Frames | None = None

    def detection_topic(self, topic: str) -> DetectionTopic | None:
        """The ``detections`` entry of ``topic``; None for a topic with another role."""
        entries = (entry for agent in self.agents for entry in agent.detections)
        return next((entry for entry in entries if entry.topic == topic), None)


def wxyz_from_ros(
    x: float, y: float, z: float, w: float
) -> tuple[float, float, float, float] | None:
    """A ROS quaternion (stored x, y, z, w) as the scene's unit ``(qw, qx, qy, qz)``.

    Both describe the same right-handed rotation, so only the order changes. None when the
    four numbers are not a unit quaternion within :data:`QUATERNION_TOLERANCE` (for example
    all zeros): the caller refuses it instead of guessing a rotation.
    """
    norm = math.sqrt(x * x + y * y + z * z + w * w)
    if not math.isfinite(norm) or abs(norm - 1.0) > QUATERNION_TOLERANCE:
        return None
    return (w / norm, x / norm, y / norm, z / norm)


def load_config(path: Path) -> BridgeConfig:
    """The checked configuration in the file at ``path``. Whatever goes wrong, reading the
    file or loading its YAML, is a :class:`ConfigError` that says what to do."""
    import yaml

    if path.is_dir():
        raise ConfigError(
            f"{path} is a folder. Give the topic configuration file itself with --config."
        )
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            f"{path} does not exist. Give the topic configuration file with --config."
        ) from None
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} is not readable YAML. Fix the file: {exc}") from None
    except OSError as exc:
        why = exc.strerror or type(exc).__name__
        raise ConfigError(
            f"{path} cannot be read ({why}). Check that it is a file you may read, then "
            "give it with --config again."
        ) from None
    try:
        loaded: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not readable YAML. Fix the file: {exc}") from None
    except Exception as exc:  # on a tagged value the loader also raises IndexError, KeyError, ...
        raise ConfigError(
            f"{path} is not readable YAML: the loader stopped with {type(exc).__name__}. Fix "
            "the file: a value written with a tag such as !!int, or lists and mappings "
            "nested very deeply, can cause this."
        ) from None
    return parse_config(loaded)


def parse_config(loaded: object) -> BridgeConfig:
    """The checked configuration, or a :class:`ConfigError` that names the first problem."""
    top = _keys(loaded, "the file", ("version", "world_frame", "agents"), ("time",))
    if top["version"] != CONFIG_VERSION or isinstance(top["version"], bool):
        raise ConfigError(f"version must be {CONFIG_VERSION}: this build reads no other.")
    world_frame = _text(top["world_frame"], "world_frame")
    used: set[str] = set()
    agents = tuple(
        _agent(item, index, used) for index, item in enumerate(_items(top["agents"], "agents"))
    )
    if not agents:
        raise ConfigError("agents must list at least one agent.")
    ids = [agent.agent_id for agent in agents]
    for agent_id in ids:
        if ids.count(agent_id) > 1:
            raise ConfigError(f"agent id {agent_id} is used twice. Give each agent its own id.")
    folders: dict[str, str] = {}  # a camera's images go to images/<agent>/<sensor>/
    for folder in (f"{a.agent_id}/{c.sensor_id}" for a in agents for c in a.cameras):
        other = folders.setdefault(folder.casefold(), folder)
        if other != folder:
            raise ConfigError(
                f"the cameras {other} and {folder} (agent/sensor) differ only in upper and lower "
                "case, so their image folders would be one folder on macOS and Windows. Give "
                "one of them another id."
            )
    time = _keys(top.get("time", {}), "time", (), ("stamp", "frames"))
    stamp = _choice(time.get("stamp", "header"), "time.stamp", STAMP_MODES)
    frames: Frames | None = None
    if "frames" in time:
        keys = _keys(time["frames"], "time.frames", ("topic", "tolerance_ms", "max_pose_gap_ms"))
        topic = _text(keys["topic"], "time.frames.topic")
        if topic not in {entry.topic for agent in agents for entry in agent.point_clouds}:
            raise ConfigError(
                f"time.frames.topic {topic!a} is not one of the point cloud topics of this "
                "file. Name one of them: its stamps become the scene's time steps."
            )
        tolerance = _number(keys["tolerance_ms"], "time.frames.tolerance_ms", 0.0)
        gap = _number(keys["max_pose_gap_ms"], "time.frames.max_pose_gap_ms", 0.0)
        frames = Frames(topic, round(tolerance * 1000), round(gap * 1000))
    for agent in agents:
        sensed = agent.point_clouds or agent.cameras or agent.detections
        if frames is None and isinstance(agent.pose, SE3) and not sensed:
            raise ConfigError(
                f"agent {agent.agent_id}: a fixed pose is written at the times of the agent's "
                "point clouds, camera images and detections, or of time.frames. Give it a point "
                "cloud, camera or detections topic, or add time.frames."
            )
    return BridgeConfig(world_frame, agents, stamp, frames)


def _agent(value: object, index: int, used: set[str]) -> AgentConfig:
    where = f"agents[{index}]"
    keys = _keys(value, where, ("id", "type", "pose"), ("point_clouds", "cameras", "detections"))
    agent_id = _name(keys["id"], f"{where}.id")
    where = f"agent {agent_id}"
    kinds = tuple(kind.value for kind in AgentType)
    agent_type = AgentType(_choice(keys["type"], f"{where}: type", kinds))
    pose = _keys(keys["pose"], f"{where}: pose", ("frame",), ("topic", "fixed"))
    _choice(pose["frame"], f"{where}: pose.frame", ("world",))
    if ("topic" in pose) == ("fixed" in pose):
        raise ConfigError(
            f"{where}: pose needs exactly one of topic (a PoseStamped or Odometry topic) "
            "and fixed (a pose that never changes, for a roadside unit)."
        )
    placed: str | SE3
    if "topic" in pose:
        placed = _topic(pose["topic"], f"{where}: pose", used)
    else:
        placed = _rigid(pose["fixed"], f"{where}: pose.fixed")
    sensors: set[str] = set()
    clouds: list[SensorTopic] = []
    for number, item in enumerate(_items(keys.get("point_clouds", []), f"{where}: point_clouds")):
        clouds.append(_sensor(item, f"{where}: point_clouds[{number}]", used, sensors))
    cameras: list[SensorTopic] = []
    for number, item in enumerate(_items(keys.get("cameras", []), f"{where}: cameras")):
        cameras.append(_camera(item, f"{where}: cameras[{number}]", used, sensors))
    detections: list[DetectionTopic] = []
    for number, item in enumerate(_items(keys.get("detections", []), f"{where}: detections")):
        entry = _detections(item, f"{where}: detections[{number}]", used)
        if entry.source in [other.source for other in detections]:
            what = "ground truth" if entry.source is None else f"source {entry.source}"
            raise ConfigError(
                f"{where}: detections[{number}]: this agent already has a topic for the {what}. "
                "Give each detections topic its own source, and at most one ground_truth: true."
            )
        detections.append(entry)
    return AgentConfig(
        agent_id, agent_type, placed, tuple(clouds), tuple(cameras), tuple(detections)
    )


def _sensor_id(value: object, where: str, sensors: set[str]) -> str:
    sensor_id = _name(value, f"{where}.sensor")
    if sensor_id in sensors:
        raise ConfigError(
            f"{where}: the sensor id {sensor_id} is used twice on this agent. Give each "
            "topic its own sensor id."
        )
    sensors.add(sensor_id)
    return sensor_id


def _camera(value: object, where: str, used: set[str], sensors: set[str]) -> SensorTopic:
    """A camera topic. ``frame`` says which frame ``body_from_sensor`` places: ``optical``
    (x right, y down, z forward: the scene's camera frame, kept as given) or ``link`` (x
    forward, y left, z up: turned into the optical frame by :data:`LINK_FROM_OPTICAL`)."""
    keys = _keys(value, where, ("topic", "sensor", "frame", "body_from_sensor"))
    topic = _topic(keys["topic"], where, used)
    sensor_id = _sensor_id(keys["sensor"], where, sensors)
    frame = _choice(keys["frame"], f"{where}.frame", ("optical", "link"))
    mount = _rigid(keys["body_from_sensor"], f"{where}.body_from_sensor")
    if frame == "link":
        mount = mount.compose(LINK_FROM_OPTICAL)
    return SensorTopic(topic, sensor_id, mount)


def _sensor(value: object, where: str, used: set[str], sensors: set[str]) -> SensorTopic:
    keys = _keys(value, where, ("topic", "sensor", "frame"), ("body_from_sensor",))
    topic = _topic(keys["topic"], where, used)
    sensor_id = _sensor_id(keys["sensor"], where, sensors)
    frame = _choice(keys["frame"], f"{where}.frame", ("sensor", "body"))
    if (frame == "sensor") != ("body_from_sensor" in keys):
        raise ConfigError(
            f"{where}: frame sensor needs body_from_sensor (where the sensor sits on the "
            "agent), and frame body takes none."
        )
    if frame == "body":
        return SensorTopic(topic, sensor_id, SE3.identity())
    mount = _rigid(keys["body_from_sensor"], f"{where}.body_from_sensor")
    return SensorTopic(topic, sensor_id, mount)


def _detections(value: object, where: str, used: set[str]) -> DetectionTopic:
    """A ``Detection3DArray`` topic. Whether it is a detector's output (``source``) or ground
    truth (``ground_truth: true``) has to be said, and the keys of one do not fit the other."""
    optional = ("body_from_sensor", "source", "min_score", "ground_truth", "shared_ids", "layout")
    keys = _keys(value, where, ("topic", "frame", "classes"), optional)
    topic = _topic(keys["topic"], where, used)
    frame = _choice(keys["frame"], f"{where}.frame", ("sensor", "body", "world"))
    if (frame == "sensor") != ("body_from_sensor" in keys):
        raise ConfigError(
            f"{where}: frame sensor needs body_from_sensor (where the sensor sits on the "
            "agent), and the frames body and world take none."
        )
    mount = SE3.identity()
    if frame == "sensor":
        mount = _rigid(keys["body_from_sensor"], f"{where}.body_from_sensor")
    ground_truth = _flag(keys.get("ground_truth", False), f"{where}.ground_truth")
    if ground_truth and ("source" in keys or "min_score" in keys):
        raise ConfigError(
            f"{where}: ground_truth: true takes no source and no min_score: those belong to a "
            "detector's output. Leave them out, or leave ground_truth out."
        )
    if not ground_truth and "source" not in keys:
        raise ConfigError(
            f"{where} needs the key source: the name its boxes get in the predictions run, for "
            "example single for the agent's own detector or fused for a cooperative one. Only "
            "when the topic is ground truth (for example from a simulator), write "
            "ground_truth: true instead."
        )
    if not ground_truth and "shared_ids" in keys:
        raise ConfigError(f"{where}: shared_ids is only for a topic with ground_truth: true.")
    why = "it names the boxes in the predictions run"
    return DetectionTopic(
        topic,
        BoxFrame.WORLD if frame == "world" else BoxFrame.BODY,
        mount,
        _classes(keys["classes"], f"{where}.classes"),
        None if ground_truth else _name(keys["source"], f"{where}.source", why),
        _number(keys["min_score"], f"{where}.min_score", -1e12) if "min_score" in keys else None,
        _choice(keys["layout"], f"{where}.layout", LAYOUTS) if "layout" in keys else None,
        _flag(keys.get("shared_ids", False), f"{where}.shared_ids"),
    )


def _classes(value: object, where: str) -> dict[str, str]:
    """Class id -> category. YAML reads an unquoted ``0`` as a number: it is the id "0"."""
    if not isinstance(value, dict) or not value:
        raise ConfigError(
            f"{where} must be a mapping from the detector's class ids to the scene's classes, "
            'for example {"0": car, "1": pedestrian}.'
        )
    classes: dict[str, str] = {}
    for key, category in cast(dict[object, object], value).items():
        name = str(key) if type(key) is int else key
        class_id = _text(name, f"{where}: the class id {ascii(key)[:80]} (quote it if needed)")
        if class_id in classes:
            raise ConfigError(f"{where} lists the class id {class_id!a} twice. Keep one.")
        classes[class_id] = _text(category, f"{where}[{class_id!a}]")
    return classes


def _flag(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} must be true or false.")
    return value


def _rigid(value: object, where: str) -> SE3:
    keys = _keys(value, where, ("translation", "rotation_xyzw"))
    tx, ty, tz = _numbers(keys["translation"], f"{where}.translation", 3)
    qx, qy, qz, qw = _numbers(keys["rotation_xyzw"], f"{where}.rotation_xyzw", 4)
    rotation = wxyz_from_ros(qx, qy, qz, qw)
    if rotation is None:
        raise ConfigError(
            f"{where}.rotation_xyzw must be a unit quaternion in the order x, y, z, w (no "
            "rotation is [0, 0, 0, 1])."
        )
    return SE3(*rotation, tx, ty, tz)


def _keys(
    value: object, where: str, required: tuple[str, ...], optional: tuple[str, ...] = ()
) -> dict[str, object]:
    allowed = required + optional
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping with the keys {', '.join(allowed)}.")
    found = cast(dict[object, object], value)
    for key in found:
        if key not in allowed:
            raise ConfigError(
                f"{where} has the unknown key {key!a}. Its keys are {', '.join(allowed)}."
            )
    for key in required:
        if key not in found:
            raise ConfigError(f"{where} needs the key {key}.")
    return {key: found[key] for key in allowed if key in found}


def _items(value: object, where: str) -> list[object]:
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be a list.")
    return cast(list[object], value)


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or value == "" or len(value) > 256:
        raise ConfigError(f"{where} must be a non-empty text of at most 256 characters.")
    return value


def _name(value: object, where: str, why: str = "it becomes a folder name") -> str:
    try:
        if not isinstance(value, str) or _NAME.fullmatch(value) is None:
            raise ScenePathError("not a plain name")
        return safe_scene_id(value)
    except ScenePathError:
        raise ConfigError(
            f"{where} must be a name of letters, digits, dot, dash and underscore that "
            f"starts with a letter or digit ({why})."
        ) from None


def _topic(value: object, where: str, used: set[str]) -> str:
    topic = _text(value, f"{where}.topic")
    if not topic.startswith("/"):
        raise ConfigError(f"{where}.topic must be a full topic name that starts with /.")
    if topic in used:
        raise ConfigError(
            f"{where}.topic {topic!a} is already used in this file. A topic has one role "
            "on one agent."
        )
    used.add(topic)
    return topic


def _choice(value: object, where: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ConfigError(f"{where} must be one of: {', '.join(choices)}.")
    return value


def _number(value: object, where: str, minimum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where} must be a number.")
    number = float(value)
    if not math.isfinite(number) or number < minimum or number > 1e12:
        raise ConfigError(f"{where} must be a number from {minimum:g} to 1e12.")
    return number


def _numbers(value: object, where: str, count: int) -> tuple[float, ...]:
    items = _items(value, where)
    if len(items) != count:
        raise ConfigError(f"{where} must be a list of {count} numbers.")
    return tuple(_number(item, where, -1e12) for item in items)
