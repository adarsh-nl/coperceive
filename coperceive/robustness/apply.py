# SPDX-License-Identifier: Apache-2.0
"""Apply a perturbation spec to one cooperative sample.

Order, which the tests lock:

1. Agent dropout. Each non-ego agent draws one uniform and is removed when it
   is below ``agent_dropout``. The ego never draws.
2. ``max_agents``, including the ego. Survivors keep scene order, so the ego
   and the earliest remaining agents stay.
3. Latency. A remaining non-ego agent is replaced by its nearest earlier pose
   that is ``latency_frames`` steps back, or at least ``latency_ms`` earlier.
   If both are set, the earlier of the two is used. A missing earlier pose
   removes the agent. The current pose is not reused and nothing is extrapolated.
4. Packet loss. Each agent still present draws one uniform and its message is
   dropped when the draw is below ``packet_loss``.
5. Pose noise. Gaussian noise is added to x, y and yaw of each message that
   arrived. Draws use Box-Muller on ``random.Random`` so the sequence does not
   depend on the Python version's ``random.gauss``.

Every frame has its own generator, ``Random(blake2s(seed|scene_id|time_us))``,
so the result does not depend on which other frames were perturbed. Ground
truth on the scene is not written.

A version 2 spec (one with an ``agents`` block) runs steps 1 to 5 first, drawing
exactly what the same spec without the block draws. An agent whose block sets ``drop``
is then absent from the frame (its step 5 draws were made). For each other named agent:

6. Time offset. The sample becomes the latest one at or before
   ``query - time_offset_ms``, or the latency sample when that is earlier. No
   such sample removes the agent. The noise of step 5 is added to this pose.
7. Fixed pose offsets: world x, y, z added to the position, yaw as ``Rz(yaw) @ R``.
8. Sensor dropout. One uniform per frame and sensor from that sensor's own
   generator (``fault_rng``); the sensor's data is left out when it is below the value.
9. LiDAR calibration. The sweep that is sent is displaced in the body frame
   (``calibration_transform``, ``transform_sweep``).
"""

from __future__ import annotations

import array
import hashlib
import json
import math
import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from coperceive.errors import TimeQueryError
from coperceive.model import Annotation, Modality, PointCloud, Scene
from coperceive.robustness.spec import (
    CALIBRATION_AXES,
    AgentFaults,
    PerturbationError,
    PerturbationSpec,
    Six,
)
from coperceive.sample import AgentSample, CooperativeSample
from coperceive.se3 import SE3
from coperceive.transform import lookup_pose

PERTURBED_FORMAT = "coperceive-perturbed-inputs"
PERTURBED_VERSION = 1
#: ``frames.json`` of a version 2 spec: agent entries may carry ``sensor_faults``.
PERTURBED_VERSION_AGENTS = 2


def frame_rng(seed: int, scene_id: str, time_us: int) -> random.Random:
    """The generator for one scene time. The same inputs always rebuild it."""
    text = f"{seed}|{scene_id}|{time_us}".encode()
    digest = hashlib.blake2s(text, digest_size=8).digest()
    return random.Random(int.from_bytes(digest, "big"))


def fault_rng(seed: int, scene_id: str, time_us: int, fault: str, *scope: str) -> random.Random:
    """The generator of one version 2 fault at one scene time for one agent or sensor.

    Seeded by the 8-byte BLAKE2s of the compact JSON array
    ``[seed, scene_id, time_us, fault, *scope]``, read as a big-endian integer. The text is
    what ``json.dumps`` writes with ``ensure_ascii`` and no spaces: a double quote and a
    backslash get a backslash in front, a control character is a short escape such as
    ``\\n`` or ``\\u00XX``, and a character outside ASCII is a ``\\uXXXX`` escape with
    lower-case hexadecimal digits (two of them, a surrogate pair, above U+FFFF). Every fault
    and scope has its own stream, so a draw never depends on which other faults, agents
    or sensors a spec names. The version 1 fields keep sharing ``frame_rng``.
    """
    text = json.dumps(
        [seed, scene_id, time_us, fault, *scope], separators=(",", ":"), ensure_ascii=True
    )
    digest = hashlib.blake2s(text.encode("ascii"), digest_size=8).digest()
    return random.Random(int.from_bytes(digest, "big"))


def standard_normal(rng: random.Random) -> float:
    """One standard normal from two ``rng.random`` draws (Box-Muller)."""
    u1 = max(rng.random(), 1e-12)
    u2 = rng.random()
    return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)


def source_time_us(
    times: Sequence[int],
    query: int,
    spec: PerturbationSpec,
    *,
    time_offset_ms: float | None = None,
) -> int | None:
    """The pose time to read, or None when the delay has no earlier sample.

    ``time_offset_ms`` is one agent's version 2 time offset; it follows the
    ``latency_ms`` rule, and the earliest of the candidates is used.
    """
    ordered = tuple(sorted(times))
    if spec.latency_frames is None and spec.latency_ms is None and time_offset_ms is None:
        return query if query in ordered else None
    chosen: list[int] = []
    if spec.latency_frames is not None:
        eligible = [time_us for time_us in ordered if time_us <= query]
        if not eligible:
            return None
        index = len(eligible) - 1 - spec.latency_frames
        if index < 0:
            return None
        chosen.append(eligible[index])
    for delay_ms in (spec.latency_ms, time_offset_ms):
        if delay_ms is None:
            continue
        limit = query - int(round(delay_ms * 1000.0))
        earlier = [time_us for time_us in ordered if time_us <= limit]
        if not earlier:
            return None
        chosen.append(earlier[-1])
    return min(chosen) if chosen else None


@dataclass(frozen=True)
class SensorFault:
    """What a version 2 spec did to one sensor of one agent at one query time.

    ``lidar_calibration`` is the six values applied to the sweep that is sent
    (``x, y, z`` in metres, ``roll, pitch, yaw`` in degrees), or None.
    """

    sensor_id: str
    dropped: bool
    lidar_calibration: Six | None = None

    def to_json(self) -> dict[str, object]:
        out: dict[str, object] = {"sensor_id": self.sensor_id, "dropped": self.dropped}
        if self.lidar_calibration is not None:
            pairs = zip(CALIBRATION_AXES, self.lidar_calibration, strict=True)
            out["lidar_calibration"] = dict(pairs)
        return out


@dataclass(frozen=True)
class AgentDecision:
    """What one agent contributes at one query time after the spec is applied."""

    agent_id: str
    present: bool
    message: bool
    source_time_us: int | None
    pose: SE3 | None
    sensor_faults: tuple[SensorFault, ...] = ()

    def dropped(self, sensor_id: str) -> bool:
        """True when sensor dropout removed this sensor's data from the frame."""
        return any(f.dropped for f in self.sensor_faults if f.sensor_id == sensor_id)

    def calibration(self, sensor_id: str) -> Six | None:
        """The LiDAR calibration values to apply to this sensor's sweep, or None."""
        for fault in self.sensor_faults:
            if fault.sensor_id == sensor_id:
                return fault.lidar_calibration
        return None

    def to_json(self) -> dict[str, object]:
        out: dict[str, object] = {
            "agent_id": self.agent_id,
            "present": self.present,
            "message": self.message,
            "source_time_us": self.source_time_us,
            "pose": None if self.pose is None else _pose_json(self.pose),
        }
        if self.sensor_faults:
            out["sensor_faults"] = [fault.to_json() for fault in self.sensor_faults]
        return out


def check_agents(scene: Scene, spec: PerturbationSpec, ego_agent_id: str) -> None:
    """Refuse a per-agent block this scene cannot honour. The message says what to change."""
    if not spec.agents:
        return
    known = [agent.agent_id for agent in scene.agents]
    for agent_id, faults in spec.agents:
        if agent_id == ego_agent_id:
            raise PerturbationError(
                f"agent {agent_id!r} is the ego of scene {scene.scene_id!r} and the ego is "
                "never faulted; remove its block from agents"
            )
        if agent_id not in known:
            raise PerturbationError(
                f"the fault spec names agent {agent_id!r}, but scene {scene.scene_id!r} has "
                f"the agents {', '.join(known)}; correct the id or leave this scene out"
            )
        sensors = {s.sensor_id: s.modality for s in scene.sensors if s.agent_id == agent_id}
        named = [sensor_id for sensor_id, _ in faults.sensor_dropout]
        named.extend(sensor_id for sensor_id, _ in faults.lidar_calibration)
        for sensor_id in named:
            if sensor_id not in sensors:
                raise PerturbationError(
                    f"the fault spec names sensor {sensor_id!r} of agent {agent_id!r}, but in "
                    f"scene {scene.scene_id!r} that agent has the sensors "
                    f"{', '.join(sorted(sensors)) or '(none)'}; correct the sensor id"
                )
        for sensor_id, _ in faults.lidar_calibration:
            if sensors[sensor_id] is not Modality.LIDAR:
                raise PerturbationError(
                    f"lidar_calibration names sensor {sensor_id!r} of agent {agent_id!r}, which "
                    f"is a {sensors[sensor_id].value}; calibration faults are for LiDAR sensors"
                )


def decide(
    scene: Scene, time_us: int, spec: PerturbationSpec, ego_agent_id: str
) -> tuple[AgentDecision, ...]:
    """Decisions for every agent that has a pose at ``time_us``, ego first in scene order."""
    check_agents(scene, spec, ego_agent_id)
    rng = frame_rng(spec.seed, scene.scene_id, time_us)
    available = [
        agent.agent_id for agent in scene.agents if _has_pose(scene, agent.agent_id, time_us)
    ]
    if ego_agent_id not in available:
        raise KeyError(ego_agent_id)
    dropped: set[str] = set()
    for agent_id in available:
        if agent_id == ego_agent_id or spec.agent_dropout is None:
            continue
        if rng.random() < spec.agent_dropout:
            dropped.add(agent_id)
    survivors = [agent_id for agent_id in available if agent_id not in dropped]
    if spec.max_agents is not None:
        kept = [ego_agent_id]
        for agent_id in survivors:
            if agent_id == ego_agent_id:
                continue
            if len(kept) >= spec.max_agents:
                break
            kept.append(agent_id)
        survivors = kept
    survivor_set = set(survivors)
    timed: dict[str, int | None] = {}
    for agent_id in survivors:
        if agent_id == ego_agent_id:
            timed[agent_id] = time_us
            continue
        times = tuple(pose.time_us for pose in scene.agent(agent_id).poses)
        timed[agent_id] = source_time_us(times, time_us, spec)
    present = [agent_id for agent_id in survivors if timed.get(agent_id) is not None]
    lost_packet: set[str] = set()
    for agent_id in present:
        if agent_id == ego_agent_id or spec.packet_loss is None:
            continue
        if rng.random() < spec.packet_loss:
            lost_packet.add(agent_id)
    decisions: list[AgentDecision] = []
    for agent_id in available:
        if agent_id not in survivor_set or timed.get(agent_id) is None:
            decisions.append(AgentDecision(agent_id, False, False, None, None))
            continue
        # Steps 1 to 5 are complete here except the noise draws; the version 2 time
        # offset is applied after them so that it never shifts a draw of the shared stream.
        faults = spec.faults_for(agent_id)
        source = timed[agent_id]
        if faults is not None and faults.time_offset_ms is not None:
            times = tuple(pose.time_us for pose in scene.agent(agent_id).poses)
            source = source_time_us(times, time_us, spec, time_offset_ms=faults.time_offset_ms)
        lost = agent_id in lost_packet
        noise = (0.0, 0.0, 0.0)
        if not lost and agent_id != ego_agent_id:
            noise = _noise_draws(spec, rng)
        if source is None or (faults is not None and faults.drop):
            # A dropped agent made its draws above, so the other agents' draws do not move.
            decisions.append(AgentDecision(agent_id, False, False, None, None))
            continue
        if lost:
            decisions.append(AgentDecision(agent_id, True, False, source, None))
            continue
        pose = _add_noise(lookup_pose(scene.agent(agent_id), source, max_gap_us=0), *noise)
        if faults is None:
            decisions.append(AgentDecision(agent_id, True, True, source, pose))
            continue
        sensor_faults = _sensor_faults(scene, spec, agent_id, time_us, source, faults)
        decisions.append(
            AgentDecision(agent_id, True, True, source, _offset(pose, faults), sensor_faults)
        )
    return tuple(decisions)


def perturb_sample(
    scene: Scene, sample: CooperativeSample, spec: PerturbationSpec, *, ego_agent_id: str
) -> CooperativeSample:
    """A new sample. ``scene`` is not modified, including its annotations."""
    decisions = {item.agent_id: item for item in decide(scene, sample.query_us, spec, ego_agent_id)}
    rows: list[AgentSample] = []
    for agent in scene.agents:
        decision = decisions.get(agent.agent_id)
        if decision is None or not decision.present or decision.source_time_us is None:
            continue
        sensors = tuple(sensor for sensor in scene.sensors if sensor.agent_id == agent.agent_id)
        if not decision.message or decision.pose is None:
            rows.append(AgentSample(agent.agent_id, False, None, None, None, sensors, (), (), ()))
            continue
        source = decision.source_time_us
        rows.append(
            AgentSample(
                agent.agent_id,
                True,
                source,
                source - sample.query_us,
                decision.pose,
                sensors,
                _at(scene.annotations, agent.agent_id, source),
                tuple(
                    image
                    for image in scene.images
                    if image.agent_id == agent.agent_id
                    and image.time_us == source
                    and not decision.dropped(image.sensor_id)
                ),
                tuple(
                    _calibrated(scene, cloud, decision)
                    for cloud in scene.point_clouds
                    if cloud.agent_id == agent.agent_id
                    and cloud.time_us == source
                    and not decision.dropped(cloud.sensor_id)
                ),
            )
        )
    return CooperativeSample(
        query_us=sample.query_us,
        tolerance_us=sample.tolerance_us,
        mode=sample.mode,
        agents=tuple(rows),
    )


def export_perturbed_inputs(
    scene: Scene,
    spec: PerturbationSpec,
    dest: Path,
    *,
    ego_agent_id: str | None = None,
) -> None:
    """Write ``perturbation.json`` and ``frames.json`` for an external script.

    ``ground_truth`` is a copy of the scene annotations. It is not perturbed.
    ``frames.json`` is format version 1 for a version 1 spec and 2 for a spec with
    per-agent faults, whose agent entries may carry ``sensor_faults``.
    """
    ego = ego_agent_id or scene.agents[0].agent_id
    check_agents(scene, spec, ego)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "perturbation.json").write_text(
        json.dumps(spec.to_json(), indent=2) + "\n", encoding="utf-8"
    )
    frames: list[dict[str, object]] = []
    for time_us in scene.pose_times(ego):
        if not _has_pose(scene, ego, time_us):
            continue
        decisions = decide(scene, time_us, spec, ego)
        frames.append(
            {"time_us": time_us, "agents": [decision.to_json() for decision in decisions]}
        )
    document = {
        "format": PERTURBED_FORMAT,
        "format_version": PERTURBED_VERSION_AGENTS if spec.agents else PERTURBED_VERSION,
        "scene_id": scene.scene_id,
        "ego_agent_id": ego,
        "perturbation": spec.to_json(),
        "ground_truth": [_annotation_json(ann) for ann in scene.annotations],
        "frames": frames,
    }
    (dest / "frames.json").write_text(
        json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def calibration_transform(body_from_sensor: SE3, values: Six) -> SE3:
    """``inv(E) ∘ D ∘ E``: where a stored sensor-frame point is sent under a calibration fault.

    ``E`` is ``body_from_sensor``. ``D = T(x, y, z) ∘ Rz(yaw) ∘ Ry(pitch) ∘ Rx(roll)``
    displaces the sweep in the agent's body frame: metres, degrees, roll applied first.
    A consumer that applies ``E`` to the sent point gets ``D ∘ E`` of the stored point.
    """
    x, y, z, roll, pitch, yaw = values
    displacement = SE3.from_rpy_deg(roll, pitch, yaw).translation(x, y, z)
    return body_from_sensor.inverse().compose(displacement.compose(body_from_sensor))


def transform_sweep(xyz_i_f32: bytes, transform: SE3) -> bytes:
    """Every point of a little-endian float32 ``x, y, z, intensity`` sweep moved by ``transform``.

    The arithmetic is fixed so that results are reproducible: 64-bit floats,
    ``x' = r00*x + r01*y + r02*z + tx`` summed left to right (the same for y and z), one
    rounding to float32 at the end. Intensity is copied. Input and output are
    little-endian on every host.
    """
    rotation = SE3(transform.qw, transform.qx, transform.qy, transform.qz, 0.0, 0.0, 0.0)
    c0 = rotation.apply((1.0, 0.0, 0.0))
    c1 = rotation.apply((0.0, 1.0, 0.0))
    c2 = rotation.apply((0.0, 0.0, 1.0))
    shift = (transform.tx, transform.ty, transform.tz)
    stored = array.array("f")
    stored.frombytes(xyz_i_f32)
    # ``array.array`` reads native floats; the sweep is little-endian, so on a big-endian
    # host the values are swapped to get the true numbers.
    if sys.byteorder == "big":
        stored.byteswap()
    points = np.asarray(stored, dtype=np.float32).reshape(-1, 4)
    x = points[:, 0].astype(np.float64)
    y = points[:, 1].astype(np.float64)
    z = points[:, 2].astype(np.float64)
    # The copy is little-endian on every host, so ``tobytes()`` is the file format and the
    # intensity column is bit-identical to the input.
    out = points.astype("<f4")
    for row in range(3):
        out[:, row] = c0[row] * x + c1[row] * y + c2[row] * z + shift[row]
    return out.tobytes()


def _noise_draws(spec: PerturbationSpec, rng: random.Random) -> tuple[float, float, float]:
    """Step 5's draws for one agent: x and y in metres, then yaw in degrees."""
    dx = dy = yaw = 0.0
    if spec.pose_noise_xy is not None:
        dx = standard_normal(rng) * spec.pose_noise_xy
        dy = standard_normal(rng) * spec.pose_noise_xy
    if spec.pose_noise_yaw is not None:
        yaw = standard_normal(rng) * spec.pose_noise_yaw
    return dx, dy, yaw


def _add_noise(pose: SE3, dx: float, dy: float, yaw: float) -> SE3:
    if dx == 0.0 and dy == 0.0 and yaw == 0.0:
        return pose
    rotated = SE3.from_rpy_deg(0.0, 0.0, yaw).compose(
        SE3(pose.qw, pose.qx, pose.qy, pose.qz, 0.0, 0.0, 0.0)
    )
    return rotated.translation(pose.tx + dx, pose.ty + dy, pose.tz)


def _offset(pose: SE3, faults: AgentFaults) -> SE3:
    """Step 7: world x, y, z added to the position; yaw as ``Rz(yaw) @ R``, position kept."""
    turned = pose
    if faults.pose_offset_yaw is not None:
        turned = SE3.from_rpy_deg(0.0, 0.0, faults.pose_offset_yaw).compose(
            SE3(pose.qw, pose.qx, pose.qy, pose.qz, 0.0, 0.0, 0.0)
        )
    return turned.translation(
        pose.tx if faults.pose_offset_x is None else pose.tx + faults.pose_offset_x,
        pose.ty if faults.pose_offset_y is None else pose.ty + faults.pose_offset_y,
        pose.tz if faults.pose_offset_z is None else pose.tz + faults.pose_offset_z,
    )


def _sensor_faults(
    scene: Scene,
    spec: PerturbationSpec,
    agent_id: str,
    time_us: int,
    source: int,
    faults: AgentFaults,
) -> tuple[SensorFault, ...]:
    """Steps 8 and 9 for the sensors the block names, sorted by sensor id."""
    dropout = dict(faults.sensor_dropout)
    calibration = dict(faults.lidar_calibration)
    seconds = (source - scene.agent(agent_id).poses[0].time_us) / 1_000_000
    out: list[SensorFault] = []
    for sensor_id in sorted({*dropout, *calibration}):
        probability = dropout.get(sensor_id)
        gone = False
        if probability is not None:
            rng = fault_rng(
                spec.seed, scene.scene_id, time_us, "sensor_dropout", agent_id, sensor_id
            )
            gone = rng.random() < probability
        error = calibration.get(sensor_id)
        values = None if gone or error is None else error.at(seconds)
        out.append(SensorFault(sensor_id, gone, values))
    return tuple(out)


def _calibrated(scene: Scene, cloud: PointCloud, decision: AgentDecision) -> PointCloud:
    values = decision.calibration(cloud.sensor_id)
    if values is None:
        return cloud
    mount = scene.sensor(cloud.agent_id, cloud.sensor_id).body_from_sensor
    moved = transform_sweep(cloud.xyz_i_f32, calibration_transform(mount, values))
    return replace(cloud, xyz_i_f32=moved)


def _has_pose(scene: Scene, agent_id: str, time_us: int) -> bool:
    try:
        lookup_pose(scene.agent(agent_id), time_us, max_gap_us=0)
    except TimeQueryError:
        return False
    return True


def _at(annotations: tuple[Annotation, ...], agent_id: str, time_us: int) -> tuple[Annotation, ...]:
    return tuple(ann for ann in annotations if ann.agent_id == agent_id and ann.time_us == time_us)


def _pose_json(pose: SE3) -> dict[str, float]:
    return {
        "qw": pose.qw,
        "qx": pose.qx,
        "qy": pose.qy,
        "qz": pose.qz,
        "tx": pose.tx,
        "ty": pose.ty,
        "tz": pose.tz,
    }


def _annotation_json(ann: Annotation) -> dict[str, object]:
    return {
        "agent_id": ann.agent_id,
        "time_us": ann.time_us,
        "track_id": ann.track_id,
        "category": ann.category,
        "center": list(ann.center),
        "size_lwh": list(ann.size_lwh),
        "frame": ann.frame.value,
    }
