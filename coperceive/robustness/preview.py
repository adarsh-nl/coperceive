# SPDX-License-Identifier: Apache-2.0
"""The fault preview of one frame: what a fault spec does to each agent, with no model run.

:func:`fault_preview` runs :func:`coperceive.robustness.apply.decide` for one scene time and
adds what a viewer needs to draw the result: each agent's recorded pose at that time, the
recorded pose of the sample its data comes from, the pose that is sent, and for each sensor
where its recorded data lies in the world and where the sent pose puts it. ``move`` is the
rigid transform from the first to the second: applied to the world points of that sweep (as
``GET /api/scenes/{id}/points`` serves them at the sample's time) it draws the sweep where the
model would see it, with the LiDAR calibration fault included.

The ego is the one a run would use: the first agent of the scene, an agent the caller names,
or the model's own ego rule (:func:`choose_ego`). Nothing is written.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from coperceive.errors import CoperceiveError, TimeQueryError
from coperceive.model import Agent, Modality, Scene, Sensor
from coperceive.models.batch import select_agents
from coperceive.models.faults import FaultRefused, fault_ego, fault_support
from coperceive.models.inputs import pose_json, selected_sensors
from coperceive.models.spec import Manifest, ModelSpecError, select_model
from coperceive.robustness.apply import AgentDecision, calibration_transform, decide
from coperceive.robustness.repair import pose_error
from coperceive.robustness.spec import CALIBRATION_AXES, PerturbationError, PerturbationSpec
from coperceive.se3 import SE3
from coperceive.transform import lookup_pose

PREVIEW_FORMAT = "coperceive-fault-preview"
PREVIEW_VERSION = 1

#: The point count of every recorded sweep, by (agent id, sensor id, time).
Sweeps = Mapping[tuple[str, str, int], int]


_OUT_OF_RANGE = "the fault spec moves a pose beyond the range of numbers; use smaller values"


class PreviewError(CoperceiveError):
    """No preview can be made for this request. The message says what to change."""


@dataclass(frozen=True)
class PreviewEgo:
    """The agent a fault never touches, and how it was chosen.

    ``model`` and ``read`` are set when the ego follows a model's rule: the plugin and model
    key, and the (agent id, sensor id) pairs whose data that model reads.
    """

    agent_id: str
    rule: str
    model: tuple[str, str] | None = None
    read: frozenset[tuple[str, str]] | None = None
    warnings: tuple[str, ...] = ()


def choose_ego(
    scene: Scene,
    *,
    manifest: Manifest | None = None,
    model_key: str | None = None,
    ego_agent: str | None = None,
) -> PreviewEgo:
    """The ego of a preview, as a run would choose it.

    Without ``manifest``: ``ego_agent`` when given, else the first agent of the scene. With
    one: the model's ``inputs.ego`` rule over the agents it runs on, with ``ego_agent`` as the
    value of the option that rule names. A model a fault cannot reach is refused.
    """
    known = [agent.agent_id for agent in scene.agents]
    listed = ", ".join(known) or "none"
    if not known:
        raise PreviewError(f"scene {scene.scene_id!r} has no agents, so it has nothing to fault")
    if manifest is None:
        if model_key is not None:
            raise PreviewError(
                f"model {model_key!r} is named without its plugin; give plugin as well, or "
                "leave model out to preview without a model"
            )
        if ego_agent is None:
            return PreviewEgo(known[0], "the first agent of the scene")
        if ego_agent not in known:
            raise PreviewError(
                f"ego_agent {ego_agent!r} is not an agent of scene {scene.scene_id!r}; its "
                f"agents are {listed}"
            )
        return PreviewEgo(ego_agent, "named in the request")
    if model_key is None and len(manifest.models) > 1 and "default" not in manifest.models:
        names = ", ".join(manifest.models)
        raise PreviewError(f"plugin {manifest.name} has the models {names}; name one in model")
    try:
        spec = select_model(manifest, model_key)
    except ModelSpecError as exc:
        raise PreviewError(str(exc)) from None
    name = f"{manifest.name} {spec.key}"
    support, reason = fault_support(spec)
    if support == "refused":
        raise PreviewError(
            f"Faults cannot be applied to model {name}. {reason} Choose a model that reads "
            "its frames (GET /api/fault-studio/models says which), or preview without a model."
        )
    agent_ids = select_agents(scene, spec, None)
    rule = spec.inputs.ego
    options: dict[str, object] = {}
    if ego_agent is not None:
        if rule is None or rule.option is None:
            raise PreviewError(
                f"model {name} has no option that names its ego, so ego_agent cannot be "
                "used with it; leave ego_agent out and the model's own rule picks the ego"
            )
        if ego_agent not in agent_ids:
            runs_on = ", ".join(agent_ids) or "none"
            raise PreviewError(
                f"ego_agent {ego_agent!r} is not one of the agents model {name} runs on in "
                f"scene {scene.scene_id!r}: {runs_on}; correct the id"
            )
        options[rule.option] = ego_agent
    elif rule is not None and rule.option is not None:
        # A run without the option uses the option's declared default, as check_options fills
        # it in, and refuses a required option that is not given.
        declared = spec.options[rule.option]
        if declared.required:
            raise PreviewError(
                f"model {name} needs option {rule.option} to name its ego, as a run of it "
                "does; give the ego's agent id in ego_agent"
            )
        if isinstance(declared.default, str) and declared.default:
            options[rule.option] = declared.default
    try:
        ego = fault_ego(scene, spec, agent_ids, options)
    except FaultRefused as exc:
        raise PreviewError(str(exc)) from None
    if ego is None:  # fault_ego gives None only for a scene without agents, refused above
        raise PreviewError(f"scene {scene.scene_id!r} has no agents, so it has nothing to fault")
    if rule is not None and rule.option is not None and ego_agent is not None:
        how = f"named in the request, as option {rule.option} of model {name}"
    elif rule is not None and rule.option is not None and options:
        how = f"the default of option {rule.option} of model {name}"
    elif rule is not None and rule.first_of_type is not None:
        how = f"the first {rule.first_of_type} of the agents model {name} runs on"
    else:
        how = f"the first agent model {name} runs on"
    read = frozenset((s.agent_id, s.sensor_id) for s in selected_sensors(scene, spec, agent_ids))
    warnings = () if reason is None else (reason,)
    return PreviewEgo(ego, how, (manifest.name, spec.key), read, warnings)


def fault_preview(
    scene: Scene, time_us: int, spec: PerturbationSpec, ego: PreviewEgo, sweeps: Sweeps
) -> dict[str, object]:
    """The preview document of ``spec`` at ``time_us``: every agent of the scene in scene
    order, with the decision of :func:`decide` and the geometry to draw it."""
    for name in ("latency_ms", "pose_noise_xy", "pose_noise_yaw"):
        value = getattr(spec, name)
        if value is not None and not _fits(value, 1.0):
            raise PreviewError(f"{name} must be a finite number for a preview")
    delays = [("latency_ms", spec.latency_ms)]
    delays += [
        (f"time_offset_ms of agent {key!r}", item.time_offset_ms) for key, item in spec.agents
    ]
    for name, value in delays:
        # decide() turns a delay into whole microseconds; beyond the float range it cannot.
        if value is not None and not _fits(value, 1000.0):
            raise PreviewError(f"{name} is too large to count in microseconds; use a smaller value")
    try:
        text = spec.canonical()
        lookup_pose(scene.agent(ego.agent_id), time_us, max_gap_us=0)
    except PerturbationError as exc:
        raise PreviewError(str(exc)) from None
    except TimeQueryError:
        raise PreviewError(
            f"the ego {ego.agent_id!r} has no pose at time_us {time_us} in scene "
            f"{scene.scene_id!r}; choose one of the scene's sample times at which it has one"
        ) from None
    try:
        decisions = {item.agent_id: item for item in decide(scene, time_us, spec, ego.agent_id)}
        agents = [
            _agent(scene, agent, time_us, spec, ego, decisions.get(agent.agent_id), sweeps)
            for agent in scene.agents
        ]
    except PerturbationError as exc:
        raise PreviewError(str(exc)) from None
    except (ValueError, OverflowError):  # a pose (SE3) refuses a value that is not finite
        raise PreviewError(_OUT_OF_RANGE) from None
    document: dict[str, object] = {
        "format": PREVIEW_FORMAT,
        "format_version": PREVIEW_VERSION,
        "scene_id": scene.scene_id,
        "time_us": time_us,
        "spec": text,
        "spec_version": spec.version,
        "ego_agent_id": ego.agent_id,
        "ego_rule": ego.rule,
        "model": None if ego.model is None else {"plugin": ego.model[0], "key": ego.model[1]},
        "warnings": list(ego.warnings),
        "agents": agents,
    }
    if not _finite(document):
        raise PreviewError(_OUT_OF_RANGE)
    return document


def _agent(
    scene: Scene,
    agent: Agent,
    time_us: int,
    spec: PerturbationSpec,
    ego: PreviewEgo,
    decision: AgentDecision | None,
    sweeps: Sweeps,
) -> dict[str, object]:
    faults = spec.faults_for(agent.agent_id)
    is_ego = agent.agent_id == ego.agent_id
    sensors = [s for s in scene.sensors if s.agent_id == agent.agent_id]
    out: dict[str, object] = {
        "agent_id": agent.agent_id,
        "agent_type": agent.agent_type.value,
        "ego": is_ego,
        "faults": None if faults is None else faults.to_json(),
    }
    if decision is None:  # decide() covers the agents with a pose at time_us
        out.update(
            state="no_pose",
            source_time_us=None,
            delay_us=None,
            true_pose=None,
            source_pose=None,
            sent_pose=None,
            pose_error=None,
            sensors=[_sensor(scene, s, None, None, None, ego, sweeps) for s in sensors],
        )
        return out
    true = lookup_pose(agent, time_us, max_gap_us=0)
    source_time = decision.source_time_us
    source = None if source_time is None else lookup_pose(agent, source_time, max_gap_us=0)
    sent = decision.pose
    if is_ego:
        state = "ego"
    elif not decision.present:
        state = "left_out"
    elif not decision.message:
        state = "packet_lost"
    else:
        state = "sent"
    out.update(
        state=state,
        source_time_us=source_time,
        delay_us=None if source_time is None else time_us - source_time,
        true_pose=pose_json(true),
        source_pose=None if source is None else pose_json(source),
        sent_pose=None if sent is None else pose_json(sent),
        pose_error=None if sent is None or source is None else _error(sent, source),
        sensors=[_sensor(scene, s, decision, source, sent, ego, sweeps) for s in sensors],
    )
    return out


def _sensor(
    scene: Scene,
    sensor: Sensor,
    decision: AgentDecision | None,
    source: SE3 | None,
    sent: SE3 | None,
    ego: PreviewEgo,
    sweeps: Sweeps,
) -> dict[str, object]:
    """Where one sensor's data of the frame lies (``world_from_sensor``: the recorded pose of
    its sample) and where the sent pose puts it (``world_from_sensor_sent``). Both are
    ``None`` when the agent sends no data for the frame (``data_time_us`` is ``None``)."""
    sensor_id = sensor.sensor_id
    dropped = decision is not None and decision.dropped(sensor_id)
    calibration = None if decision is None else decision.calibration(sensor_id)
    data_time = None
    if decision is not None and decision.message:
        data_time = decision.source_time_us
    points: int | None = None
    recorded = False
    if data_time is not None:
        if sensor.modality is Modality.LIDAR:
            points = sweeps.get((sensor.agent_id, sensor_id, data_time))
            recorded = points is not None
        else:
            recorded = any(
                image.agent_id == sensor.agent_id
                and image.sensor_id == sensor_id
                and image.time_us == data_time
                for image in scene.images
            )
    mount = sensor.body_from_sensor
    # Only data that is sent has a place: a lost message has a source sample but no data.
    world_true = None if source is None or data_time is None else source.compose(mount)
    world_sent = None
    if sent is not None and data_time is not None and not dropped:
        if calibration is not None:
            # The sent sweep is the stored one moved by inv(E) D E; the model places it with
            # the sent pose and E, so it lands at sent ∘ D ∘ E.
            mount = mount.compose(calibration_transform(sensor.body_from_sensor, calibration))
        world_sent = sent.compose(mount)
    move = None
    if world_sent is not None and world_true is not None:
        move = world_sent.compose(world_true.inverse())
    values = None if calibration is None else dict(zip(CALIBRATION_AXES, calibration, strict=True))
    return {
        "sensor_id": sensor_id,
        "modality": sensor.modality.value,
        "dropped": dropped,
        "lidar_calibration": values,
        "data_time_us": data_time,
        "points": points,
        "recorded": recorded,
        "sent": recorded and not dropped,
        "read_by_model": None if ego.read is None else (sensor.agent_id, sensor_id) in ego.read,
        "world_from_sensor": None if world_true is None else pose_json(world_true),
        "world_from_sensor_sent": None if world_sent is None else pose_json(world_sent),
        "move": None if move is None else pose_json(move),
    }


def _error(sent: SE3, source: SE3) -> dict[str, float]:
    """The sent pose minus the recorded pose of its sample: world x, y, z in metres, the
    horizontal distance and the yaw difference in degrees (as ``repair.json`` measures)."""
    plane = pose_error(sent, source)
    return {
        "x_m": sent.tx - source.tx,
        "y_m": sent.ty - source.ty,
        "z_m": sent.tz - source.tz,
        "xy_m": plane["xy_m"],
        "yaw_deg": plane["yaw_deg"],
    }


def _fits(value: float, scale: float) -> bool:
    """True when ``value`` times ``scale`` is a finite float (an int too large for a float
    is not)."""
    try:
        return math.isfinite(float(value) * scale)
    except OverflowError:
        return False


def _finite(value: object) -> bool:
    """True when every number in the document is finite (a JSON reply cannot hold others)."""
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_finite(item) for item in cast(dict[str, object], value).values())
    if isinstance(value, list):
        return all(_finite(item) for item in cast(list[object], value))
    return True


__all__ = [
    "PREVIEW_FORMAT",
    "PREVIEW_VERSION",
    "PreviewEgo",
    "PreviewError",
    "Sweeps",
    "choose_ego",
    "fault_preview",
]
