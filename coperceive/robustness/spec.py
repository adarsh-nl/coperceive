# SPDX-License-Identifier: Apache-2.0
"""The perturbation (fault) spec recorded with a run.

A spec is one JSON object. ``seed`` fixes every random draw. The eight version 1
fields are the perturbations of every agent except the ego; a null field is off.
Parsing accepts ``latency_frames=2,pose_noise_xy=0.2,seed=7``.

Version 2 adds ``agents``: faults of named agents (fixed pose offsets, a time offset,
sensor dropout, a LiDAR calibration offset and drift, or dropping the agent). A spec
without such a block is a version 1 spec and is written exactly as before; only a spec
with one carries ``format`` and ``format_version``. The definitions are in
``docs/spec/perturbations.md``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from coperceive.errors import CoperceiveError

SPEC_FORMAT = "coperceive-fault-spec"
SPEC_VERSION = 2
#: The order of the six calibration values: metres, then degrees.
CALIBRATION_AXES = ("x", "y", "z", "roll", "pitch", "yaw")

Six = tuple[float, float, float, float, float, float]

_KEYS = (
    "latency_frames",
    "latency_ms",
    "packet_loss",
    "pose_noise_xy",
    "pose_noise_yaw",
    "max_agents",
    "agent_dropout",
    "seed",
)
_FLOAT_KEYS = ("latency_ms", "packet_loss", "pose_noise_xy", "pose_noise_yaw", "agent_dropout")
_V2_KEYS = ("format", "format_version", "agents")
_OFFSET_KEYS = ("pose_offset_x", "pose_offset_y", "pose_offset_z", "pose_offset_yaw")
_AGENT_KEYS = (*_OFFSET_KEYS, "time_offset_ms", "sensor_dropout", "lidar_calibration", "drop")
_ZERO: Six = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


class PerturbationError(CoperceiveError):
    """The perturbation spec is malformed. The message names the field."""


@dataclass(frozen=True)
class LidarCalibration:
    """A rigid LiDAR calibration error: ``offset + drift_per_s * seconds``.

    Both are ``x, y, z`` in metres and ``roll, pitch, yaw`` in degrees (per second for
    the drift), in the order of ``CALIBRATION_AXES``.
    """

    offset: Six = _ZERO
    drift_per_s: Six = _ZERO

    def __post_init__(self) -> None:
        object.__setattr__(self, "offset", _six(self.offset, "offset"))
        object.__setattr__(self, "drift_per_s", _six(self.drift_per_s, "drift_per_s"))

    def is_zero(self) -> bool:
        return self.offset == _ZERO and self.drift_per_s == _ZERO

    def at(self, seconds: float) -> Six:
        """The six values ``seconds`` after the agent's first pose, value by value."""
        o, d = self.offset, self.drift_per_s
        return (
            o[0] + d[0] * seconds,
            o[1] + d[1] * seconds,
            o[2] + d[2] * seconds,
            o[3] + d[3] * seconds,
            o[4] + d[4] * seconds,
            o[5] + d[5] * seconds,
        )

    def to_json(self) -> dict[str, object]:
        out: dict[str, object] = {}
        for name, values in (("offset", self.offset), ("drift_per_s", self.drift_per_s)):
            pairs = zip(CALIBRATION_AXES, values, strict=True)
            block = {axis: value for axis, value in pairs if value != 0.0}
            if block:
                out[name] = block
        return out


@dataclass(frozen=True)
class AgentFaults:
    """Version 2 faults of one named agent. A zero value is stored as an absent field.

    ``sensor_dropout`` and ``lidar_calibration`` are pairs of sensor id and value, kept
    sorted by sensor id. ``drop`` leaves the agent out of every frame the spec is applied to
    (no pose, no sensor data), as agent dropout does; it stands alone, since no other fault
    has an effect then.
    """

    pose_offset_x: float | None = None
    pose_offset_y: float | None = None
    pose_offset_z: float | None = None
    pose_offset_yaw: float | None = None
    time_offset_ms: float | None = None
    sensor_dropout: tuple[tuple[str, float], ...] = ()
    lidar_calibration: tuple[tuple[str, LidarCalibration], ...] = ()
    drop: bool = False

    def __post_init__(self) -> None:
        for name in _OFFSET_KEYS:
            object.__setattr__(self, name, _nonzero(getattr(self, name), name))
        delay = _nonzero(self.time_offset_ms, "time_offset_ms")
        if delay is not None and delay < 0.0:
            raise PerturbationError(
                "time_offset_ms must be >= 0; data can be older than the query, not newer"
            )
        object.__setattr__(self, "time_offset_ms", delay)
        dropout: dict[str, float] = {}
        for sensor_id, probability in self.sensor_dropout:
            _new_sensor(sensor_id, dropout, "sensor_dropout")
            value = _finite(probability, f"sensor_dropout {sensor_id!r}") + 0.0
            if value < 0.0 or value > 1.0:
                raise PerturbationError(f"sensor_dropout {sensor_id!r} must be >= 0.0 <= 1.0")
            dropout[sensor_id] = value
        kept = sorted((key, value) for key, value in dropout.items() if value != 0.0)
        object.__setattr__(self, "sensor_dropout", tuple(kept))
        calibration: dict[str, LidarCalibration] = {}
        for sensor_id, error in self.lidar_calibration:
            _new_sensor(sensor_id, calibration, "lidar_calibration")
            calibration[sensor_id] = error
        errors = sorted(
            ((key, value) for key, value in calibration.items() if not value.is_zero()),
            key=lambda item: item[0],
        )
        object.__setattr__(self, "lidar_calibration", tuple(errors))
        if self.drop and len(self.to_json()) > 1:
            raise PerturbationError(
                "drop leaves the agent out of the frame, so its other faults would have no "
                "effect; keep drop alone in the agent's block or remove it"
            )

    def is_empty(self) -> bool:
        return self.to_json() == {}

    def to_json(self) -> dict[str, object]:
        """Only the fields that are set, so an unset field never reaches a recorded spec."""
        out: dict[str, object] = {}
        for name in (*_OFFSET_KEYS, "time_offset_ms"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        if self.sensor_dropout:
            out["sensor_dropout"] = dict(self.sensor_dropout)
        if self.lidar_calibration:
            out["lidar_calibration"] = {
                sensor_id: error.to_json() for sensor_id, error in self.lidar_calibration
            }
        if self.drop:
            out["drop"] = True
        return out


@dataclass(frozen=True)
class PerturbationSpec:
    """One seeded perturbation of the cooperating agents. The ego is never changed.

    ``agents`` holds the version 2 faults as pairs of agent id and block, sorted by agent
    id; blocks without any fault are dropped, and without a block the spec is version 1.
    A version 2 spec stores its five number fields as floats without a negative zero, so
    equal specs have one recorded object; a version 1 spec keeps the values it was given.
    """

    seed: int = 0
    latency_frames: int | None = None
    latency_ms: float | None = None
    packet_loss: float | None = None
    pose_noise_xy: float | None = None
    pose_noise_yaw: float | None = None
    max_agents: int | None = None
    agent_dropout: float | None = None
    agents: tuple[tuple[str, AgentFaults], ...] = ()

    def __post_init__(self) -> None:
        _seed(self.seed)
        _optional_int(self.latency_frames, "latency_frames", minimum=0)
        _optional_number(self.latency_ms, "latency_ms", minimum=0.0)
        _optional_number(self.packet_loss, "packet_loss", minimum=0.0, maximum=1.0)
        _optional_number(self.pose_noise_xy, "pose_noise_xy", minimum=0.0)
        _optional_number(self.pose_noise_yaw, "pose_noise_yaw", minimum=0.0)
        _optional_int(self.max_agents, "max_agents", minimum=1)
        _optional_number(self.agent_dropout, "agent_dropout", minimum=0.0, maximum=1.0)
        blocks: dict[str, AgentFaults] = {}
        for agent_id, faults in self.agents:
            if agent_id == "":
                raise PerturbationError("agents has an empty agent id; use the id from the scene")
            if agent_id in blocks:
                raise PerturbationError(f"agents names {agent_id!r} twice; merge the two blocks")
            blocks[agent_id] = faults
        kept = sorted(
            ((key, value) for key, value in blocks.items() if not value.is_empty()),
            key=lambda item: item[0],
        )
        object.__setattr__(self, "agents", tuple(kept))
        if kept:
            for name in _FLOAT_KEYS:
                value = getattr(self, name)
                if value is not None:
                    object.__setattr__(self, name, float(value) + 0.0)

    @property
    def version(self) -> int:
        """2 when the spec has a per-agent fault, otherwise 1."""
        return SPEC_VERSION if self.agents else 1

    def faults_for(self, agent_id: str) -> AgentFaults | None:
        """The version 2 block of ``agent_id``, or None."""
        for name, faults in self.agents:
            if name == agent_id:
                return faults
        return None

    def to_json(self) -> dict[str, object]:
        """The recorded object. Version 1 is the flat eight keys, with no version key."""
        body: dict[str, object] = {
            "seed": self.seed,
            "latency_frames": self.latency_frames,
            "latency_ms": self.latency_ms,
            "packet_loss": self.packet_loss,
            "pose_noise_xy": self.pose_noise_xy,
            "pose_noise_yaw": self.pose_noise_yaw,
            "max_agents": self.max_agents,
            "agent_dropout": self.agent_dropout,
        }
        if not self.agents:
            return body
        return {
            "format": SPEC_FORMAT,
            "format_version": SPEC_VERSION,
            **body,
            "agents": {agent_id: faults.to_json() for agent_id, faults in self.agents},
        }

    def canonical(self) -> str:
        """The one stable text of a spec; nothing else may produce it.

        Version 1: ``key=value`` pairs, null fields omitted, ``seed`` always present.
        Version 2: one line of compact JSON with sorted keys and ASCII escapes, null
        fields omitted, whole-number fields as integers and every other number as a
        float. ``load_perturbation`` reads both back to an equal spec.
        """
        if self.agents:
            return self._canonical_json()
        parts: list[str] = []
        for key in _KEYS:
            value = self.to_json()[key]
            if value is None:
                continue
            parts.append(f"{key}={_format(value)}")
        return ",".join(parts)

    def _canonical_json(self) -> str:
        body: dict[str, object] = {
            "format": SPEC_FORMAT,
            "format_version": SPEC_VERSION,
            "seed": self.seed,
            "agents": {agent_id: faults.to_json() for agent_id, faults in self.agents},
        }
        if self.latency_frames is not None:
            body["latency_frames"] = self.latency_frames
        if self.max_agents is not None:
            body["max_agents"] = self.max_agents
        for key, number in (
            ("latency_ms", self.latency_ms),
            ("packet_loss", self.packet_loss),
            ("pose_noise_xy", self.pose_noise_xy),
            ("pose_noise_yaw", self.pose_noise_yaw),
            ("agent_dropout", self.agent_dropout),
        ):
            if number is not None:
                body[key] = float(number) + 0.0  # never "-0.0" in the text
        try:
            return json.dumps(
                body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
            )
        except ValueError:
            raise PerturbationError(
                "a fault spec with an infinite value has no canonical text; use finite numbers"
            ) from None

    @staticmethod
    def parse(text: str) -> PerturbationSpec:
        """``key=value`` pairs separated by commas. An unknown key is an error."""
        if text.strip() == "":
            raise PerturbationError("perturbation spec is empty")
        raw: dict[str, str] = {}
        for part in text.split(","):
            key, sep, value = part.strip().partition("=")
            if sep == "" or key == "" or value == "":
                raise PerturbationError(f"perturbation entry {part!r} is not key=value")
            if key in raw:
                raise PerturbationError(f"perturbation key {key!r} is repeated")
            if key == "agents" or key in _AGENT_KEYS:
                raise PerturbationError(
                    f"{key!r} is a per-agent fault; write the spec as a JSON object "
                    "with an agents block"
                )
            if key not in _KEYS:
                raise PerturbationError(f"unknown perturbation key {key!r}")
            raw[key] = value
        return PerturbationSpec(
            seed=_int_text(raw, "seed", 0),
            latency_frames=_optional_int_text(raw, "latency_frames"),
            latency_ms=_optional_float_text(raw, "latency_ms"),
            packet_loss=_optional_float_text(raw, "packet_loss"),
            pose_noise_xy=_optional_float_text(raw, "pose_noise_xy"),
            pose_noise_yaw=_optional_float_text(raw, "pose_noise_yaw"),
            max_agents=_optional_int_text(raw, "max_agents"),
            agent_dropout=_optional_float_text(raw, "agent_dropout"),
        )

    @staticmethod
    def from_json(payload: Mapping[str, object]) -> PerturbationSpec:
        """A version 1 or version 2 object. Keys may be left out; unknown keys are errors."""
        unexpected = sorted(set(payload) - set(_KEYS) - set(_V2_KEYS))
        if unexpected:
            raise PerturbationError(f"unknown perturbation key {unexpected[0]!r}")
        _check_format(payload)
        return PerturbationSpec(
            seed=_int_value(payload.get("seed", 0), "seed"),
            latency_frames=_optional_int_value(payload.get("latency_frames"), "latency_frames"),
            latency_ms=_optional_float_value(payload.get("latency_ms"), "latency_ms"),
            packet_loss=_optional_float_value(payload.get("packet_loss"), "packet_loss"),
            pose_noise_xy=_optional_float_value(payload.get("pose_noise_xy"), "pose_noise_xy"),
            pose_noise_yaw=_optional_float_value(payload.get("pose_noise_yaw"), "pose_noise_yaw"),
            max_agents=_optional_int_value(payload.get("max_agents"), "max_agents"),
            agent_dropout=_optional_float_value(payload.get("agent_dropout"), "agent_dropout"),
            agents=_agents_value(payload.get("agents")),
        )


def load_perturbation(text: str) -> PerturbationSpec:
    """JSON object or ``key=value`` text. A key written twice is an error in both forms."""
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            loaded: object = json.loads(stripped, object_pairs_hook=_no_repeats)
        except ValueError as error:
            raise PerturbationError(f"perturbation JSON: {error}") from error
        if not isinstance(loaded, dict):
            raise PerturbationError("perturbation JSON must be an object")
        return PerturbationSpec.from_json(cast(dict[str, object], loaded))
    return PerturbationSpec.parse(stripped)


def _no_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """``json.loads`` hook: a key written twice in one object is refused, not overwritten."""
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise PerturbationError(
                f"perturbation JSON has the key {key!r} twice in one object; keep one of them"
            )
        out[key] = value
    return out


def _format(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if number == int(number):
        return str(int(number))
    return format(number, "g")


def _seed(value: int) -> None:
    if isinstance(value, bool) or type(value) is not int or value < 0:
        raise PerturbationError("seed must be an integer >= 0")


def _optional_int(value: int | None, name: str, *, minimum: int) -> None:
    if value is None:
        return
    if isinstance(value, bool) or type(value) is not int or value < minimum:
        raise PerturbationError(f"{name} must be an integer >= {minimum}")


def _optional_number(
    value: float | None, name: str, *, minimum: float, maximum: float | None = None
) -> None:
    if value is None:
        return
    number = float(value)
    if number != number or number < minimum or (maximum is not None and number > maximum):
        limit = f" <= {maximum}" if maximum is not None else ""
        raise PerturbationError(f"{name} must be >= {minimum}{limit}")


def _int_text(raw: Mapping[str, str], name: str, default: int) -> int:
    if name not in raw:
        return default
    return _int_value(raw[name], name)


def _optional_int_text(raw: Mapping[str, str], name: str) -> int | None:
    if name not in raw:
        return None
    return _int_value(raw[name], name)


def _optional_float_text(raw: Mapping[str, str], name: str) -> float | None:
    if name not in raw:
        return None
    return _float_value(raw[name], name)


def _int_value(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise PerturbationError(f"{name} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    raise PerturbationError(f"{name} must be an integer")


def _optional_int_value(value: object, name: str) -> int | None:
    if value is None:
        return None
    return _int_value(value, name)


def _optional_float_value(value: object, name: str) -> float | None:
    if value is None:
        return None
    return _float_value(value, name)


def _float_value(value: object, name: str) -> float:
    if isinstance(value, bool):
        raise PerturbationError(f"{name} must be a number")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            pass
    raise PerturbationError(f"{name} must be a number")


def _check_format(payload: Mapping[str, object]) -> None:
    if "format" in payload and payload["format"] != SPEC_FORMAT:
        raise PerturbationError(
            f"format must be {SPEC_FORMAT!r}, not {payload['format']!r}; "
            "this object is not a fault spec"
        )
    if "format_version" not in payload:
        return
    version = payload["format_version"]
    if isinstance(version, bool) or not isinstance(version, int):
        raise PerturbationError(f"format_version must be the integer {SPEC_VERSION}")
    if version > SPEC_VERSION:
        raise PerturbationError(
            f"fault spec format_version {version} is newer than this coperceive reads "
            f"({SPEC_VERSION}); update coperceive or write the spec at version {SPEC_VERSION}"
        )
    if version != SPEC_VERSION:
        raise PerturbationError(
            f"format_version must be {SPEC_VERSION}; a version 1 spec has no format_version "
            "key, so remove it"
        )


def _agents_value(raw: object) -> tuple[tuple[str, AgentFaults], ...]:
    if raw is None:
        return ()
    out: list[tuple[str, AgentFaults]] = []
    for agent_id, value in _object(raw, "agents").items():
        where = f"agents[{agent_id!r}]"
        block = _object(value, where)
        unexpected = sorted(set(block) - set(_AGENT_KEYS))
        if unexpected:
            names = ", ".join(_AGENT_KEYS)
            raise PerturbationError(
                f"{where}: unknown fault {unexpected[0]!r}; the per-agent faults are {names}"
            )
        try:
            dropout = _sensor_map(block, "sensor_dropout")
            errors = _sensor_map(block, "lidar_calibration")
            faults = AgentFaults(
                pose_offset_x=_optional_finite(block.get("pose_offset_x"), "pose_offset_x"),
                pose_offset_y=_optional_finite(block.get("pose_offset_y"), "pose_offset_y"),
                pose_offset_z=_optional_finite(block.get("pose_offset_z"), "pose_offset_z"),
                pose_offset_yaw=_optional_finite(block.get("pose_offset_yaw"), "pose_offset_yaw"),
                time_offset_ms=_optional_finite(block.get("time_offset_ms"), "time_offset_ms"),
                sensor_dropout=tuple(
                    (sensor_id, _finite(item, f"sensor_dropout {sensor_id!r}"))
                    for sensor_id, item in dropout.items()
                ),
                lidar_calibration=tuple(
                    (sensor_id, _calibration_value(item, sensor_id))
                    for sensor_id, item in errors.items()
                ),
                drop=_drop_value(block.get("drop")),
            )
        except PerturbationError as error:
            raise PerturbationError(f"{where}: {error}") from None
        out.append((agent_id, faults))
    return tuple(out)


def _drop_value(raw: object) -> bool:
    """``drop`` as read: null or absent is false, like a zero value of the other faults."""
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise PerturbationError("drop must be true or false")
    return raw


def _calibration_value(raw: object, sensor_id: str) -> LidarCalibration:
    where = f"lidar_calibration {sensor_id!r}"
    block = _object(raw, where)
    unexpected = sorted(set(block) - {"offset", "drift_per_s"})
    if unexpected:
        raise PerturbationError(
            f"{where}: unknown key {unexpected[0]!r}; use offset and drift_per_s"
        )
    return LidarCalibration(
        offset=_six_value(block.get("offset"), f"{where} offset"),
        drift_per_s=_six_value(block.get("drift_per_s"), f"{where} drift_per_s"),
    )


def _six_value(raw: object, where: str) -> Six:
    if raw is None:
        return _ZERO
    block = _object(raw, where)
    unexpected = sorted(set(block) - set(CALIBRATION_AXES))
    if unexpected:
        raise PerturbationError(
            f"{where}: unknown key {unexpected[0]!r}; use x, y, z (metres) and "
            "roll, pitch, yaw (degrees)"
        )
    x, y, z, roll, pitch, yaw = (
        _finite(block.get(axis, 0.0), f"{where} {axis}") for axis in CALIBRATION_AXES
    )
    return (x, y, z, roll, pitch, yaw)


def _sensor_map(block: Mapping[str, object], key: str) -> dict[str, object]:
    raw = block.get(key)
    return {} if raw is None else _object(raw, key)


def _object(raw: object, name: str) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise PerturbationError(f"{name} must be a JSON object")
    out: dict[str, object] = {}
    for key, value in cast(dict[object, object], raw).items():
        if not isinstance(key, str) or key == "":
            raise PerturbationError(f"{name} has a key that is not a non-empty string")
        out[key] = value
    return out


def _finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PerturbationError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise PerturbationError(f"{name} must be a finite number")
    return number


def _optional_finite(value: object, name: str) -> float | None:
    if value is None:
        return None
    return _finite(value, name)


def _nonzero(value: object, name: str) -> float | None:
    """The finite value, or None for an absent or zero one (zero is the same as off)."""
    if value is None:
        return None
    number = _finite(value, name) + 0.0
    return None if number == 0.0 else number


def _six(values: Sequence[float], name: str) -> Six:
    if len(values) != 6:
        raise PerturbationError(
            f"lidar_calibration {name} needs six values: x, y, z, roll, pitch, yaw"
        )
    x, y, z, roll, pitch, yaw = (
        _finite(value, f"lidar_calibration {name}") + 0.0 for value in values
    )
    return (x, y, z, roll, pitch, yaw)


def _new_sensor(sensor_id: str, seen: Mapping[str, object], name: str) -> None:
    if sensor_id == "":
        raise PerturbationError(f"{name} has an empty sensor id; use the id from the scene")
    if sensor_id in seen:
        raise PerturbationError(f"{name} names sensor {sensor_id!r} twice")
