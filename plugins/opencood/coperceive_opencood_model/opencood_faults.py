# SPDX-License-Identifier: Apache-2.0
"""What the worker does with a fault spec the parent applied to its frames.

Standard library only, and no import of coperceive or OpenCOOD. The parent applies every
fault before a frame is sent: the poses and sweeps of a frame already are the faulted ones.
Three things are left for this plugin, and this module holds them:

- **One ego.** ``configure.faults.ego_agent_id`` is the agent the parent left untouched.
  The worker's own ego (the ``ego_agent`` option, else the first vehicle) must be that
  agent, or the faults would land on the model's ego. A different one is refused.
- **The delay field.** ``frame.faults.agents.<id>.delay_us`` is how old the sample is that
  was sent for an agent, in microseconds. OpenCOOD's data pipeline keeps a per-CAV
  ``time_delay`` counted in whole data frames of 100 ms (its datasets are 10 Hz), 0 for the
  ego. That unit was read in an OpenCOOD installation (the commit the model zoo design
  note names); nothing is copied from it. ``time_delay_steps`` converts, and
  ``frame_time_delays`` gives the value of every agent of a frame to
  ``opencood_batch.build_base_data``, which writes it into that agent's CAV.
- **What the run says it is.** A run with faults reports ``eval_noise`` as the name of the
  fault spec format, in place of ``none``. The spec itself is recorded by the parent.

Poses need nothing here: a faulted schema pose goes through the same conversion as a clean
one (``opencood_convert.carla_pose_from_schema``), which negates y and yaw for OpenCOOD's
left-handed frame. Worked example, pinned by ``tests/test_opencood_faults.py``: a CAV at
schema ``(10, 5, 0)`` with yaw 0 gets a fault of ``pose_offset_y = +2`` (two metres to the
left) and ``pose_offset_yaw = +10`` (counter-clockwise seen from above). The frame carries
the schema pose ``(10, 7, 0)`` with yaw 10 degrees, and OpenCOOD receives
``[10, -7, 0, 0, -10, 0]``: y went from -5 to -7 and yaw from 0 to -10. With the ego at the
origin, a point one metre ahead of that CAV lands at OpenCOOD-ego
``(10 + cos 10°, -7 - sin 10°, 0) = (10.9848, -7.1736, 0)``, the mirror image of the schema
point ``(10.9848, 7.1736, 0)``.

Second example, for the order of rotations (pinned by the same test file): the same CAV at
``(10, 5, 0)`` is stored with yaw 30 and pitch 20 degrees (``Rz(30) @ Ry(20)``, nose down)
and gets ``pose_offset_yaw = +10``. The offset turns the pose about the world's vertical
axis, ``Rz(10) @ R``, so the frame carries yaw 40 and pitch 20 with no roll, and OpenCOOD
receives ``[10, -5, 0, 0, -40, -20]`` (``[x, y, z, roll, yaw, pitch]``). A point one metre
ahead of the CAV lands at OpenCOOD-ego
``(10 + cos 40° cos 20°, -5 - sin 40° cos 20°, -sin 20°) = (10.7198, -5.6040, -0.3420)``.
Had the offset been applied about the CAV's own tilted axis (``R @ Rz(10)``), OpenCOOD
would receive a roll of about 3.6 degrees and the point would land elsewhere.
"""

from __future__ import annotations

from typing import Any, cast

EVAL_NOISE_NONE = "none"
# The ``format`` of a recorded fault spec (``provenance.perturbation`` holds the spec).
EVAL_NOISE_FAULTS = "coperceive-fault-spec"
# One step of OpenCOOD's ``time_delay``: a data frame at 10 Hz, in microseconds.
DELAY_STEP_US = 100000


class FaultError(ValueError):
    """The ``faults`` object of a message is malformed, or names another ego."""


def _object(value: object) -> dict[str, Any] | None:
    """``value`` as a JSON object (str keys), or None."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


def _whole(value: object, where: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise FaultError(f"{where} must be a whole number of {minimum} or more, got {value!r}")
    return value


def run_faults(message: dict[str, Any]) -> dict[str, Any] | None:
    """``configure.faults`` as ``{"format_version", "ego_agent_id"}``, or None when absent."""
    raw: object = message.get("faults")
    if raw is None:
        return None
    block = _object(raw)
    if block is None:
        raise FaultError("configure.faults must be an object")
    ego: object = block.get("ego_agent_id")
    if not isinstance(ego, str) or not ego:
        raise FaultError("configure.faults.ego_agent_id must be an agent id")
    version = _whole(block.get("format_version"), "configure.faults.format_version", 1)
    return {"format_version": version, "ego_agent_id": ego}


def check_ego(faults: dict[str, Any] | None, ego: str) -> None:
    """Refuse a run whose fault spec was applied around another ego than the worker's."""
    if faults is None or faults["ego_agent_id"] == ego:
        return
    raise FaultError(
        f"the fault spec of this run was applied with agent {faults['ego_agent_id']!r} as "
        f"the ego, but this model's ego in this scene is {ego!r} (the ego_agent option, "
        "else the first vehicle), so the faults would change the model's own ego. Nothing "
        "was inferred for this scene. This happens when the manifest in use lacks the "
        "inputs.ego rule this plugin ships with: use the plugin's own model.yaml unchanged, "
        f"or pass --agents so that {ego!r} is the first agent of the run."
    )


def eval_noise(faults: dict[str, Any] | None) -> str:
    """What ``configured.eval_noise`` says: ``none``, or the fault spec's format name."""
    return EVAL_NOISE_NONE if faults is None else EVAL_NOISE_FAULTS


def time_delay_steps(delay_us: object) -> float:
    """A delay in microseconds as OpenCOOD's ``time_delay``: whole steps of 100 ms.

    A remainder below one step is dropped, because the field holds whole frames:
    100 ms is 1.0, 250 ms is 2.0 and 99 ms is 0.0.
    """
    return float(_whole(delay_us, "delay_us", 0) // DELAY_STEP_US)


def frame_time_delays(message: dict[str, Any], ego: str) -> dict[str, float]:
    """``time_delay`` per agent id from ``frame.faults``; empty for a frame without faults.

    The result is the ``time_delays`` argument of ``opencood_batch.build_base_data``. The
    ego is never delayed, so a delay reported for it is an error of the sender.
    """
    raw: object = message.get("faults")
    if raw is None:
        return {}
    block = _object(raw)
    agents = _object(block.get("agents")) if block is not None else None
    if agents is None:
        raise FaultError("frame.faults.agents must be an object keyed by agent id")
    delays: dict[str, float] = {}
    for agent_id, value in agents.items():
        entry = _object(value)
        where = f"frame.faults.agents.{agent_id}.delay_us"
        delay_us = _whole(entry.get("delay_us") if entry is not None else None, where, 0)
        if agent_id == ego and delay_us != 0:
            raise FaultError(
                f"{where} is {delay_us} for the ego; the ego is never delayed, so the "
                "program that sent this frame applied its faults around another agent"
            )
        delays[agent_id] = time_delay_steps(delay_us)
    return delays
