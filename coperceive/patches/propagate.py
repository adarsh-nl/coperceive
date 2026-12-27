# SPDX-License-Identifier: Apache-2.0
"""Propagation geometry: one box carried to another agent, or between two keyframes.

Everything here is a pure function of its arguments. Frames, units and the rotation
order are the scene format's (``docs/spec/format.md``, ADR 0012): right-handed, metres,
a pose is ``world_from_body`` with ``p_world = R p_body + t``, and Euler angles in
degrees mean ``R = Rz(yaw) @ Ry(pitch) @ Rx(roll)``.

Across agents, at one sample. A box of agent A with centre ``c_A`` and rotation ``Q_A``
in A's body frame, and the poses ``(R_A, t_A)`` and ``(R_B, t_B)`` of that sample::

    c_W = R_A c_A + t_A          Q_W = R_A Q_A
    c_B = R_B^T (c_W - t_B)      Q_B = R_B^T Q_W

The size does not change. A pose is a recorded sample, never an interpolated one.

Along a track, between keyframes at ``t0 < t1``, with ``u = (t - t0) / (t1 - t0)``:
the centre and the size are linear, ``x(t) = x0 + u (x1 - x0)``, the centre in the
world frame. Roll and yaw of the world rotation each move along their shorter arc,
``a(t) = a0 + u d`` with ``d = a1 - a0`` wrapped into (-180, 180] degrees. A difference
of half a turn is +180: the angle increases, which for yaw is counter-clockwise seen
from above. "Half a turn" is a wrapped difference within 1e-9 degrees of 180, because
angles read back from a quaternion miss 180 by a rounding step in either direction.
Pitch lies in [-90, 90] and is linear, never wrapped: from 90 to -90 it passes 0, not
180. Nothing is produced at or outside the keyframes.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, replace

from coperceive.errors import TimeQueryError
from coperceive.model import Agent, Annotation, BoxFrame, Scene, StampedPose
from coperceive.query import TimeMode, query_time
from coperceive.se3 import SE3

Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class Propagated:
    """A box carried to ``agent_id``: in the world frame and in that agent's body frame.

    Both boxes are None when ``reason`` says which pose is missing. ``pose_time_us`` is
    the pose sample of ``agent_id`` that was used; both boxes carry that time.
    """

    agent_id: str
    world: Annotation | None
    body: Annotation | None
    pose_time_us: int | None
    reason: str | None


def pose_at(agent: Agent, time_us: int, *, nearest_within_us: int = 0) -> StampedPose | None:
    """The agent's pose sample at exactly ``time_us``, or None when it has none.

    With ``nearest_within_us`` above 0 the nearest sample counts when it is at most that
    many microseconds away; a tie keeps the earlier one. Poses are never interpolated.
    """
    if type(nearest_within_us) is not int or nearest_within_us < 0:
        raise ValueError("nearest_within_us must be a whole number of microseconds, 0 or more")
    times = [pose.time_us for pose in agent.poses]
    try:
        hit = query_time(times, time_us, TimeMode.NEAREST, tolerance_us=nearest_within_us)
    except TimeQueryError:
        return None
    return agent.poses[hit.index]


def _moved(box: Annotation, transform: SE3, frame: BoxFrame) -> Annotation:
    rotation = transform.compose(box.box_from_rpy).translation(0.0, 0.0, 0.0)
    return replace(box, center=transform.apply(box.center), box_from_rpy=rotation, frame=frame)


def no_pose(agent_id: str, time_us: int, within: str = "") -> str:
    """The reason given where an agent has no pose sample at the time a box needs one."""
    return f"no pose: agent {agent_id} has no pose at exactly {time_us} us{within}"


def in_world(scene: Scene, box: Annotation) -> Annotation | None:
    """``box`` as a world-frame box. None when it is a body-frame box and its agent has
    no pose at exactly the box's time."""
    if box.frame is BoxFrame.WORLD:
        return box
    pose = pose_at(scene.agent(box.agent_id), box.time_us)
    return None if pose is None else _moved(box, pose.world_from_body, BoxFrame.WORLD)


def propagate_to_agent(
    scene: Scene, box: Annotation, agent_id: str, *, nearest_within_us: int = 0
) -> Propagated:
    """Carry ``box`` to another agent of the scene at the box's time.

    The result keeps the track id, class and size, has no visibility (the other agent
    did not record one), and is stamped with the time of the pose that placed it. When
    the box's own agent has no pose at exactly the box's time (and the box is in its
    body frame), or ``agent_id`` has none there, the result is "no pose".
    ``nearest_within_us`` lets ``agent_id`` use its nearest pose within that tolerance.
    """
    target = scene.agent(agent_id)
    world = in_world(scene, box)
    if world is None:
        why = no_pose(box.agent_id, box.time_us)
        return Propagated(agent_id, None, None, None, why)
    pose = pose_at(target, box.time_us, nearest_within_us=nearest_within_us)
    if pose is None:
        within = f" or within {nearest_within_us} us of it" if nearest_within_us else ""
        why = no_pose(agent_id, box.time_us, within)
        return Propagated(agent_id, None, None, None, why)
    placed = replace(world, agent_id=agent_id, time_us=pose.time_us, visibility=None)
    body = _moved(placed, pose.world_from_body.inverse(), BoxFrame.BODY)
    return Propagated(agent_id, placed, body, pose.time_us, None)


def rpy_deg(rotation: SE3) -> Vec3:
    """Roll, pitch and yaw in degrees of ``R = Rz(yaw) @ Ry(pitch) @ Rx(roll)``.

    Roll and yaw lie in (-180, 180], pitch in [-90, 90]. At a pitch of 90 degrees up or
    down, where roll and yaw turn about one axis, roll is 0 and yaw carries the turn.
    """
    w, x, y, z = rotation.qw, rotation.qx, rotation.qy, rotation.qz
    sin_pitch = max(-1.0, min(1.0, 2.0 * (w * y - x * z)))
    pitch = math.degrees(math.asin(sin_pitch))
    if abs(sin_pitch) > 1.0 - 1e-12:
        yaw = math.atan2(2.0 * (w * z - x * y), 1.0 - 2.0 * (x * x + z * z))
        return (0.0, pitch, math.degrees(yaw))
    roll = math.atan2(2.0 * (y * z + w * x), 1.0 - 2.0 * (x * x + y * y))
    yaw = math.atan2(2.0 * (x * y + w * z), 1.0 - 2.0 * (y * y + z * z))
    return (math.degrees(roll), pitch, math.degrees(yaw))


#: Two angles this close to half a turn apart, in degrees, are taken as half a turn apart.
HALF_TURN_TOLERANCE_DEG = 1e-9


def _arc(start_deg: float, end_deg: float, u: float) -> float:
    """From ``start_deg`` a fraction ``u`` of the shorter way to ``end_deg``; half a turn
    (within the tolerance, so rounding never picks the side) goes the increasing way."""
    delta = (end_deg - start_deg) % 360.0
    if abs(delta - 180.0) <= HALF_TURN_TOLERANCE_DEG:
        delta = 180.0
    elif delta > 180.0:
        delta -= 360.0
    return start_deg + u * delta


def _mix(start: Vec3, end: Vec3, u: float) -> Vec3:
    return (
        start[0] + u * (end[0] - start[0]),
        start[1] + u * (end[1] - start[1]),
        start[2] + u * (end[2] - start[2]),
    )


def interpolate_world(
    first: Annotation, second: Annotation, times_us: Iterable[int]
) -> tuple[Annotation, ...]:
    """The box between two world-frame keyframes at each of ``times_us`` that lies
    strictly between them, in time order.

    Agent, track id and class are the first keyframe's; visibility is absent. Times at
    or outside the keyframes give nothing: there is no extrapolation.
    """
    if first.frame is not BoxFrame.WORLD or second.frame is not BoxFrame.WORLD:
        raise ValueError("interpolate_world needs both keyframes in the world frame")
    span = second.time_us - first.time_us
    if span <= 0:
        raise ValueError("the second keyframe must be later than the first")
    start, end = rpy_deg(first.box_from_rpy), rpy_deg(second.box_from_rpy)
    boxes: list[Annotation] = []
    for time_us in sorted(set(times_us)):
        if not first.time_us < time_us < second.time_us:
            continue
        u = (time_us - first.time_us) / span
        roll, yaw = _arc(start[0], end[0], u), _arc(start[2], end[2], u)
        pitch = start[1] + u * (end[1] - start[1])  # within [-90, 90]: no wrap to choose
        boxes.append(
            replace(
                first,
                time_us=time_us,
                center=_mix(first.center, second.center, u),
                size_lwh=_mix(first.size_lwh, second.size_lwh, u),
                box_from_rpy=SE3.from_rpy_deg(roll, pitch, yaw),
                visibility=None,
            )
        )
    return tuple(boxes)


def interpolate_track(
    scene: Scene, first: Annotation, second: Annotation
) -> tuple[Annotation, ...]:
    """The boxes of one agent's track between two keyframes: one at each pose time of
    that agent strictly between them, in the frame the first keyframe is stored in.

    The interpolation runs in the world frame. A body-frame keyframe is placed with its
    agent's pose at exactly its time; without that pose this raises ``ValueError``.
    """
    if first.agent_id != second.agent_id or first.track_id is None:
        raise ValueError("keyframes are two boxes of one agent that carry one track id")
    if first.track_id != second.track_id or first.frame is not second.frame:
        raise ValueError("keyframes of one track carry the same track id and the same frame")
    start, end = in_world(scene, first), in_world(scene, second)
    if start is None or end is None:
        raise ValueError(f"no pose: agent {first.agent_id} has no pose at a keyframe's time")
    poses = {pose.time_us: pose.world_from_body for pose in scene.agent(first.agent_id).poses}
    boxes = interpolate_world(start, end, poses)
    if first.frame is BoxFrame.WORLD:
        return boxes
    return tuple(_moved(box, poses[box.time_us].inverse(), BoxFrame.BODY) for box in boxes)
