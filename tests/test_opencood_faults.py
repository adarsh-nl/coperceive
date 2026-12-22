# SPDX-License-Identifier: Apache-2.0
"""A fault spec across the plugin boundary, OpenCOOD plugin side.

The parent applies the faults; the plugin checks that both sides mean the same ego, passes
each CAV's applied delay on in OpenCOOD's unit and reports the faults as the run's
evaluation noise. The worker is driven in-process with a stand-in engine, except in the
last test, which runs the real chain against the fake OpenCOOD package and needs torch.
Everything before it runs without torch, the agreement of the shipped manifest's ego rule
with the worker's own choice included.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.evaluation.predictions import read_boxes, read_run_meta
from coperceive.model import Scene
from coperceive.models.batch import select_agents
from coperceive.models.faults import FaultRefused, fault_ego
from coperceive.models.inputs import pose_json
from coperceive.models.spec import ModelSpec, load_manifest, select_model
from coperceive.robustness.apply import decide
from coperceive.robustness.spec import SPEC_FORMAT, AgentFaults, PerturbationSpec
from coperceive.se3 import SE3
from coperceive.store import write_scene

from tests.fault_boundary import SCENE_ID, rsu_first_scene, sent
from tests.opencood_plugin import (
    MANIFEST,
    copy_plugin_for_tests,
    fake_config,
    load,
    torch_weights_bytes,
    write_checkpoint,
)

MODEL = "cobevt-lidar-v2xset"
AGENTS = {"rsu": "infrastructure", "car-a": "vehicle", "car-b": "vehicle"}
# Where the agents of ``rsu_first_scene`` are at 300 ms.
POSITIONS = {"rsu": (40.0, -6.0, 3.0), "car-a": (3.0, 0.0, 0.0), "car-b": (13.0, 5.0, 0.0)}
IDENTITY = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0}
RUN_FAULTS = {"format_version": 1, "ego_agent_id": "car-a"}
Emitted = list[dict[str, Any]]


class _Engine:
    """Stands in for the OpenCOOD engine: keeps the injected frames and returns one box."""

    com_range = 70.0
    max_cav = 5

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def infer(
        self, base_data: dict[str, Any], *, scene_id: str = "", time_us: int = 0
    ) -> list[dict[str, Any]]:
        self.frames.append(base_data)
        return [
            {"center": [5.0, 0.0, -1.5], "size_lwh": [4.0, 2.0, 1.5], "heading": 0.0, "score": 0.9}
        ]


def _configured(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    faults: object = None,
    ego_agent: str = "",
) -> tuple[Any, _Engine, Emitted]:
    """A worker with a stand-in engine after one ``configure`` of the three-agent scene."""
    module = load("worker")
    emitted: Emitted = []
    monkeypatch.setattr(module, "_emit", emitted.append)
    worker = module.Worker(MODEL, "")
    engine = _Engine()
    worker.engine = engine
    configure: dict[str, Any] = {
        "type": "configure",
        "protocol": 1,
        "model": MODEL,
        "scene_id": SCENE_ID,
        "agents": [{"agent_id": name, "agent_type": kind} for name, kind in AGENTS.items()],
        "source": "fused",
        "options": {"checkpoint": "checkpoint.zip", "ego_agent": ego_agent},
        "work_dir": str(tmp_path),
        "scene_dir": str(tmp_path),
        "device": "cpu",
        "sensors": [
            {
                "agent_id": name,
                "sensor_id": "lidar",
                "modality": "lidar",
                "body_from_sensor": {**IDENTITY, "tx": 0.0, "ty": 0.0, "tz": 0.0},
            }
            for name in AGENTS
        ],
        "samples": [300_000],
    }
    if faults is not None:
        configure["faults"] = faults
    worker._configure(configure)  # noqa: SLF001 - the worker's own protocol step
    return worker, engine, emitted


def _frame(tmp_path: Path, faults: object = None) -> dict[str, Any]:
    sweep = tmp_path / "sweep.bin"
    sweep.write_bytes(b"\x00" * 16)  # one point at the origin, xyzi_f32le
    frame: dict[str, Any] = {
        "type": "frame",
        "protocol": 1,
        "id": 1,
        "scene_id": SCENE_ID,
        "time_us": 300_000,
        "poses": {
            name: {**IDENTITY, "tx": x, "ty": y, "tz": z} for name, (x, y, z) in POSITIONS.items()
        },
        "images": [],
        "points": [
            {
                "agent_id": name,
                "sensor_id": "lidar",
                "path": str(sweep),
                "count": 1,
                "layout": "xyzi_f32le",
            }
            for name in AGENTS
        ],
    }
    if faults is not None:
        frame["faults"] = faults
    return frame


def _of(emitted: Emitted, kind: str) -> Emitted:
    return [payload for payload in emitted if payload.get("type") == kind]


def _delays(engine: _Engine) -> dict[str, float]:
    """``time_delay`` per OpenCOOD CAV id of the one frame the engine was given."""
    (base_data,) = engine.frames
    return {cav_id: cav["time_delay"] for cav_id, cav in base_data.items()}


def _one_point(path: str, count: int, layout: str) -> list[list[float]]:
    return [[1.0, 0.0, 0.0, 0.0]]


def _base_data(
    poses: dict[str, dict[str, float]], time_delays: dict[str, float] | None = None
) -> dict[str, Any]:
    """What the plugin's batch builder makes of one frame with these poses: OpenCOOD's
    per-CAV input, with ``car-a`` as the ego and a one-point sweep for every agent."""
    data = load("batch").build_base_data(
        agents=[{"agent_id": name, "agent_type": kind} for name, kind in AGENTS.items()],
        sensors=[
            {
                "agent_id": name,
                "sensor_id": "lidar",
                "body_from_sensor": {**IDENTITY, "tx": 0.0, "ty": 0.0, "tz": 0.0},
            }
            for name in AGENTS
        ],
        poses=poses,
        points_by_agent={name: ("unused", "lidar", 1, "xyzi_f32le") for name in AGENTS},
        com_range=70.0,
        max_cav=5,
        preferred_ego="car-a",
        point_reader=_one_point,
        time_delays=time_delays,
    )
    return cast(dict[str, Any], data)


def _still(positions: dict[str, tuple[float, float, float]]) -> dict[str, dict[str, float]]:
    return {name: {**IDENTITY, "tx": x, "ty": y, "tz": z} for name, (x, y, z) in positions.items()}


# -- the delay field -------------------------------------------------------------------------


def test_a_delay_becomes_whole_100_ms_frames() -> None:
    faults = load("opencood_faults")
    assert faults.DELAY_STEP_US == 100_000
    steps = {us: faults.time_delay_steps(us) for us in (0, 99_999, 100_000, 250_000, 1_000_000)}
    assert steps == {0: 0.0, 99_999: 0.0, 100_000: 1.0, 250_000: 2.0, 1_000_000: 10.0}
    assert all(isinstance(value, float) for value in steps.values())
    for bad in (-1, 1.5, True, "100000", None):
        with pytest.raises(faults.FaultError, match="whole number of 0 or more"):
            faults.time_delay_steps(bad)


def test_a_frame_without_faults_sends_no_delay_and_reports_noise_free(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    worker, engine, emitted = _configured(monkeypatch, tmp_path)
    (configured,) = _of(emitted, "configured")
    assert configured["eval_noise"] == "none"
    worker._frame(_frame(tmp_path))  # noqa: SLF001
    # CAV ids: the ego is "0", the other vehicle "1", the roadside unit "-1".
    assert _delays(engine) == {"0": 0.0, "1": 0.0, "-1": 0.0}
    assert len(_of(emitted, "result")) == 1


def test_the_applied_delay_reaches_each_cav_in_open_cood_units(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    worker, engine, emitted = _configured(monkeypatch, tmp_path, faults=RUN_FAULTS)
    delays_us = {"rsu": 100_000, "car-a": 0, "car-b": 250_000}
    agents = {name: {"delay_us": delay} for name, delay in delays_us.items()}
    worker._frame(_frame(tmp_path, {"format_version": 1, "agents": agents}))  # noqa: SLF001
    assert _of(emitted, "error") == []
    # 100 ms is one frame and 250 ms is two whole frames; the ego has none.
    assert _delays(engine) == {"0": 0.0, "1": 2.0, "-1": 1.0}
    (base_data,) = engine.frames
    assert base_data["0"]["ego"] is True and base_data["0"]["params"]["lidar_pose"][0] == 3.0
    # An agent the frame does not list is not delayed.
    worker._frame(_frame(tmp_path, {"format_version": 1, "agents": {}}))  # noqa: SLF001
    assert engine.frames[1]["1"]["time_delay"] == 0.0


def test_the_batch_builder_gives_each_cav_its_own_agents_delay_and_the_ego_none() -> None:
    delays = {"car-a": 3.0, "car-b": 2.0, "rsu": 1.0}
    # car-b is 11 m from the ego and the roadside unit 37 m: the batch is ego, car-b, rsu.
    near = _base_data(_still(POSITIONS), delays)
    assert list(near) == ["0", "1", "-1"]
    assert {cav_id: cav["time_delay"] for cav_id, cav in near.items()} == {
        "0": 0.0,  # the ego, whatever the map says
        "1": 2.0,
        "-1": 1.0,
    }
    # With car-b 57 m away the roadside unit comes first in the batch. The delays are
    # looked up by agent, so each stays with its own CAV whatever the order is.
    far = _base_data(_still({**POSITIONS, "car-b": (60.0, 5.0, 0.0)}), delays)
    assert list(far) == ["0", "-1", "1"]
    assert {cav_id: cav["time_delay"] for cav_id, cav in far.items()} == {
        "0": 0.0,
        "-1": 1.0,
        "1": 2.0,
    }
    assert far["1"]["params"]["lidar_pose"][0] == 60.0  # CAV "1" still is car-b
    # An agent the map does not name is not delayed, and without a map nobody is.
    partly = _base_data(_still(POSITIONS), {"rsu": 1.0})
    assert partly["1"]["time_delay"] == 0.0 and partly["-1"]["time_delay"] == 1.0
    no_delays: tuple[dict[str, float] | None, ...] = (None, {})
    for none in no_delays:
        clean = _base_data(_still(POSITIONS), none)
        assert [cav["time_delay"] for cav in clean.values()] == [0.0, 0.0, 0.0]
    assert all(isinstance(cav["time_delay"], float) for cav in near.values())


# -- what the run says it is, and whose ego it is ---------------------------------------------


def test_a_faulted_run_reports_the_fault_spec_as_its_evaluation_noise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    faults = load("opencood_faults")
    # The plugin does not import coperceive: the name is written twice and compared here.
    assert faults.EVAL_NOISE_FAULTS == SPEC_FORMAT == "coperceive-fault-spec"
    _, _, emitted = _configured(monkeypatch, tmp_path, faults={**RUN_FAULTS, "format_version": 2})
    (configured,) = _of(emitted, "configured")
    assert configured["eval_noise"] == "coperceive-fault-spec"
    # The other key of the noise record is reported as before (the stand-in engine has none).
    assert "trained_with_noise" in configured and configured["trained_with_noise"] is None
    # What a model list shows is the plugin's own noise, which stays "none" for every entry.
    for model in load_manifest(MANIFEST).models.values():
        assert model.zoo is not None and model.zoo.eval_noise == "none"


def test_a_different_ego_is_refused_with_what_to_do(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    faults = {"format_version": 1, "ego_agent_id": "rsu"}
    worker, engine, emitted = _configured(monkeypatch, tmp_path, faults=faults)
    assert _of(emitted, "configured") == []
    (error,) = _of(emitted, "error")
    assert error["code"] == "unsupported"
    message = cast(str, error["message"])
    assert "applied with agent 'rsu' as the ego" in message  # what happened
    assert "this model's ego in this scene is 'car-a'" in message
    assert "use the plugin's own model.yaml unchanged" in message  # what to do
    # Nothing is inferred for a scene that was refused.
    worker._frame(_frame(tmp_path))  # noqa: SLF001
    assert engine.frames == []
    assert _of(emitted, "error")[1]["code"] == "frame_failed"

    # The same agent on both sides is accepted, by the default rule and by the option.
    for ego_agent, ego in (("", "car-a"), ("car-b", "car-b")):
        run_faults = {"format_version": 1, "ego_agent_id": ego}
        worker, _, emitted = _configured(
            monkeypatch, tmp_path, faults=run_faults, ego_agent=ego_agent
        )
        assert len(_of(emitted, "configured")) == 1 and worker.ego == ego


def _both_sides(
    requested: tuple[str, ...] | None,
) -> tuple[Scene, ModelSpec, tuple[str, ...], list[dict[str, str]]]:
    """One run of the shipped OpenCOOD model on the roadside-unit-first scene, as the parent
    sets it up: the scene, the model of the shipped manifest, the run's agents in scene
    order, and the ``configure.agents`` list the worker is sent for them."""
    scene = rsu_first_scene()
    model = select_model(load_manifest(MANIFEST), MODEL)
    agent_ids = select_agents(scene, model, requested)
    kinds = {agent.agent_id: agent.agent_type.value for agent in scene.agents}
    return scene, model, agent_ids, [{"agent_id": a, "agent_type": kinds[a]} for a in agent_ids]


@pytest.mark.parametrize(
    ("requested", "ego_agent", "ego"),
    [
        (None, "", "car-a"),  # the roadside unit is listed first: the first vehicle
        (("car-a", "car-b"), "", "car-a"),  # two vehicles
        (("car-b", "rsu"), "", "car-b"),  # --agents without the first vehicle
        (("car-b",), "", "car-b"),
        (None, "car-b", "car-b"),  # --option ego_agent
        (None, "rsu", "rsu"),  # the option may name the roadside unit
        (("rsu", "car-b"), "car-b", "car-b"),
    ],
)
def test_the_shipped_ego_rule_and_the_worker_pick_the_same_agent(
    requested: tuple[str, ...] | None, ego_agent: str, ego: str
) -> None:
    """The parent applies the manifest's ``inputs.ego`` rule; the worker has its own code
    for the same rule. For every way of choosing the run's agents they name one agent."""
    scene, model, agent_ids, configure_agents = _both_sides(requested)
    assert model.inputs.ego is not None  # the rule comes from the shipped manifest
    assert fault_ego(scene, model, agent_ids, {"ego_agent": ego_agent}) == ego
    assert load("worker")._choose_ego(configure_agents, ego_agent) == ego  # noqa: SLF001


@pytest.mark.parametrize(
    ("requested", "ego_agent", "parent_says", "worker_says"),
    [
        # No vehicle among the run's agents.
        (("rsu",), "", "takes the first vehicle of a scene as its ego", "needs a vehicle ego"),
        # The option names an agent that is not in the scene's run, or not in this run.
        (None, "truck", "--option ego_agent=truck names the ego", "ego_agent 'truck' is not"),
        (("rsu", "car-b"), "car-a", "--option ego_agent=car-a names", "ego_agent 'car-a' is not"),
    ],
)
def test_both_sides_refuse_a_run_without_an_ego(
    requested: tuple[str, ...] | None, ego_agent: str, parent_says: str, worker_says: str
) -> None:
    scene, model, agent_ids, configure_agents = _both_sides(requested)
    with pytest.raises(FaultRefused, match=parent_says):
        fault_ego(scene, model, agent_ids, {"ego_agent": ego_agent})
    with pytest.raises(ValueError, match=worker_says):
        load("worker")._choose_ego(configure_agents, ego_agent)  # noqa: SLF001


@pytest.mark.parametrize(
    ("faults", "message"),
    [
        ("yes", "configure.faults must be an object"),
        ({"format_version": 1}, "configure.faults.ego_agent_id must be an agent id"),
        ({"format_version": 1, "ego_agent_id": ""}, "ego_agent_id must be an agent id"),
        ({"ego_agent_id": "car-a"}, "configure.faults.format_version must be a whole number"),
        ({"format_version": 0, "ego_agent_id": "car-a"}, "whole number of 1 or more"),
    ],
)
def test_a_malformed_configure_faults_object_refuses_the_scene(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, faults: object, message: str
) -> None:
    _, _, emitted = _configured(monkeypatch, tmp_path, faults=faults)
    (error,) = _of(emitted, "error")
    assert error["code"] == "unsupported" and message in cast(str, error["message"])
    assert _of(emitted, "configured") == []


@pytest.mark.parametrize(
    ("faults", "message"),
    [
        ({"format_version": 1}, "frame.faults.agents must be an object"),
        ({"agents": {"car-b": {"delay_us": -5}}}, "car-b.delay_us must be a whole number of 0"),
        ({"agents": {"car-b": {}}}, "car-b.delay_us must be a whole number of 0"),
        ({"agents": {"car-b": 100_000}}, "car-b.delay_us must be a whole number of 0"),
        ({"agents": {"car-a": {"delay_us": 100_000}}}, "the ego is never delayed"),
    ],
)
def test_a_malformed_frame_faults_object_fails_the_frame(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, faults: object, message: str
) -> None:
    worker, engine, emitted = _configured(monkeypatch, tmp_path, faults=RUN_FAULTS)
    worker._frame(_frame(tmp_path, faults))  # noqa: SLF001
    (error,) = _of(emitted, "error")
    assert error["code"] == "frame_failed" and message in cast(str, error["message"])
    assert engine.frames == [] and _of(emitted, "result") == []


# -- signs: the scene is right-handed, OpenCOOD's pose is left-handed --------------------------


def _faulted_poses(scene: Scene, fault: AgentFaults) -> tuple[dict[str, dict[str, float]], SE3]:
    """The poses a frame at 0 ms carries when ``car-b`` gets ``fault`` and ``car-a`` is the
    ego, as the parent builds them, and the faulted pose of ``car-b`` itself."""
    spec = PerturbationSpec(agents=(("car-b", fault),))
    poses: dict[str, dict[str, float]] = {}
    faulted: SE3 | None = None
    for decision in decide(scene, 0, spec, "car-a"):
        assert decision.pose is not None
        poses[decision.agent_id] = pose_json(decision.pose)
        if decision.agent_id == "car-b":
            faulted = decision.pose
    assert faulted is not None
    return poses, faulted


def _moved(matrix: list[list[float]], point: tuple[float, float, float]) -> list[float]:
    """``point`` through the first three rows of a 4x4 transformation matrix."""
    homogeneous = (*point, 1.0)
    return [sum(row[k] * value for k, value in enumerate(homogeneous)) for row in matrix[:3]]


def test_a_schema_offset_reaches_open_cood_with_the_left_handed_sign() -> None:
    """The worked example of ``opencood_faults``: +y and +yaw arrive as -y and -yaw.

    At 0 ms ``car-a`` (the ego) is at the origin and ``car-b`` at ``(10, 5, 0)``, both
    without rotation. The fault moves ``car-b`` two metres to the left (schema +y) and turns
    it 10 degrees counter-clockwise seen from above (schema +yaw).
    """
    convert = load("convert")
    scene = rsu_first_scene()
    poses, faulted = _faulted_poses(scene, AgentFaults(pose_offset_y=2.0, pose_offset_yaw=10.0))
    stored = pose_json(scene.agent("car-b").poses[0].world_from_body)

    assert convert.carla_pose_from_schema(stored) == pytest.approx([10.0, -5.0, 0.0, 0.0, 0.0, 0.0])
    sent = convert.carla_pose_from_schema(poses["car-b"])  # [x, y, z, roll, yaw, pitch]
    assert sent == pytest.approx([10.0, -7.0, 0.0, 0.0, -10.0, 0.0], abs=1e-12)
    assert sent[1] - (-5.0) == pytest.approx(-2.0)  # schema +2 m in y is -2 m here
    assert sent[4] == pytest.approx(-10.0)  # schema +10 degrees of yaw is -10 degrees here

    # The same through the function that builds what OpenCOOD's dataset is given.
    params = _base_data(poses)["1"]["params"]  # car-b is the nearest other CAV
    assert params["lidar_pose"] == pytest.approx(sent, abs=1e-12)
    # car-b's frame to the ego's, OpenCOOD axes.
    ahead = _moved(params["transformation_matrix"], (1.0, 0.0, 0.0))
    cos10, sin10 = math.cos(math.radians(10.0)), math.sin(math.radians(10.0))
    # One metre ahead of car-b: (10.9848, -7.1736, 0) for OpenCOOD's ego ...
    assert ahead == pytest.approx([10.0 + cos10, -7.0 - sin10, 0.0], abs=1e-12)
    # ... which is the mirror image of where the faulted schema pose puts that point.
    assert faulted.apply((1.0, 0.0, 0.0)) == pytest.approx((10.0 + cos10, 7.0 + sin10, 0.0))
    # A sign error in either value would land elsewhere: y at -3, or the turn going the other way.
    assert ahead[1] != pytest.approx(-3.0 - sin10) and ahead[1] != pytest.approx(-7.0 + sin10)


def test_a_yaw_offset_turns_a_tilted_pose_about_the_vertical_axis() -> None:
    """The second worked example of ``opencood_faults``: the order of rotations.

    ``car-b`` is stored at ``(10, 5, 0)`` with yaw 30 and pitch 20 degrees, which is
    ``R = Rz(30) @ Ry(20)`` (nose down), and gets ``pose_offset_yaw = +10``. The offset is
    ``Rz(10) @ R``: a turn about the world's vertical axis. By hand:

    - the faulted pose is ``Rz(40) @ Ry(20)``: yaw 40, pitch 20, no roll;
    - OpenCOOD's ``[x, y, z, roll, yaw, pitch]`` negates y, yaw and pitch:
      ``[10, -5, 0, 0, -40, -20]`` (stored: ``[10, -5, 0, 0, -30, -20]``);
    - a point one metre ahead of the CAV is, for an ego at the origin,
      ``(10 + cos 40 cos 20, -5 - sin 40 cos 20, -sin 20) = (10.7198, -5.6040, -0.3420)``;
    - a point one metre to its left, which OpenCOOD's left-handed sweep holds at
      ``(0, -1, 0)``, is ``(10 - sin 40, -5 - cos 40, 0) = (9.3572, -5.7660, 0)``.

    Turning about the CAV's own tilted axis instead (``R @ Rz(10)``) gives a roll of
    ``atan(sin 20 sin 10 / cos 20) = 3.6164`` degrees, so the order is visible in the pose.
    """
    convert = load("convert")
    tilted = SE3.from_rpy_deg(0.0, 20.0, 30.0)
    scene = rsu_first_scene(car_b=tilted)
    poses, faulted = _faulted_poses(scene, AgentFaults(pose_offset_yaw=10.0))
    stored = scene.agent("car-b").poses[0].world_from_body

    before = convert.carla_pose_from_schema(pose_json(stored))
    assert before == pytest.approx([10.0, -5.0, 0.0, 0.0, -30.0, -20.0], abs=1e-9)
    sent = convert.carla_pose_from_schema(poses["car-b"])  # [x, y, z, roll, yaw, pitch]
    assert sent == pytest.approx([10.0, -5.0, 0.0, 0.0, -40.0, -20.0], abs=1e-9)

    params = _base_data(poses)["1"]["params"]
    assert params["lidar_pose"] == pytest.approx(sent, abs=1e-12)
    matrix = params["transformation_matrix"]
    ahead, left = _moved(matrix, (1.0, 0.0, 0.0)), _moved(matrix, (0.0, -1.0, 0.0))
    assert ahead == pytest.approx([10.7198, -5.6040, -0.3420], abs=1e-4)  # the hand values
    assert left == pytest.approx([9.3572, -5.7660, 0.0], abs=1e-4)
    cos20, sin20 = math.cos(math.radians(20.0)), math.sin(math.radians(20.0))
    cos40, sin40 = math.cos(math.radians(40.0)), math.sin(math.radians(40.0))
    assert ahead == pytest.approx([10.0 + cos40 * cos20, -5.0 - sin40 * cos20, -sin20], abs=1e-12)
    assert left == pytest.approx([10.0 - sin40, -5.0 - cos40, 0.0], abs=1e-12)
    # The mirror image of where the faulted schema pose puts the same two points.
    assert faulted.apply((1.0, 0.0, 0.0)) == pytest.approx(
        (10.0 + cos40 * cos20, 5.0 + sin40 * cos20, -sin20)
    )
    assert faulted.apply((0.0, 1.0, 0.0)) == pytest.approx((10.0 - sin40, 5.0 + cos40, 0.0))

    # The other order of the two rotations is a different pose: it has a roll.
    other = stored.compose(SE3.from_rpy_deg(0.0, 0.0, 10.0))
    roll = convert.carla_pose_from_schema(pose_json(other))[3]
    assert roll == pytest.approx(3.6164, abs=1e-4)
    assert sent[3] == pytest.approx(0.0, abs=1e-9)


# -- the full chain with the fake OpenCOOD ---------------------------------------------------


def test_a_faulted_model_run_through_the_fake_open_cood(tmp_path: Path) -> None:
    """Roadside unit first, latency and pose noise: the ego stays clean, the delay arrives."""
    pytest.importorskip("torch")
    plugin_manifest = copy_plugin_for_tests(tmp_path)
    # The fake dataset fails the frame unless every non-ego CAV arrives one frame late.
    checkpoint = write_checkpoint(
        tmp_path / "checkpoint.zip",
        config={**fake_config(), "fake_non_ego_time_delay": 1.0},
        weights=torch_weights_bytes(),
    )
    scenes = tmp_path / "scenes"
    write_scene(rsu_first_scene(), scenes / SCENE_ID)
    predictions = tmp_path / "predictions"
    main(
        [
            "model",
            "run",
            "--manifest",
            str(plugin_manifest),
            "--scenes",
            str(scenes),
            "--out",
            str(predictions),
            "--run-id",
            "faulted",
            "--model",
            MODEL,
            "--option",
            f"checkpoint={checkpoint}",
            "--perturb",
            "latency_frames=1,pose_noise_xy=0.5,seed=3",
        ]
    )
    provenance = read_run_meta(predictions, "faulted").provenance
    assert provenance is not None and provenance["status"] == "complete"
    assert provenance["eval_noise"] == "coperceive-fault-spec"
    assert "trained_with_noise" in provenance and provenance["trained_with_noise"] is None
    assert cast(dict[str, object], provenance["perturbation"])["latency_frames"] == 1
    rows = read_boxes(predictions, "faulted", SCENE_ID)
    # One fused box per frame, attributed to the first vehicle. The fake predicts a box 8 m
    # ahead and 2 m to the right of the ego, so its world x is the ego's own x plus 8: the
    # ego's pose was the stored one in every frame, although the roadside unit is listed first.
    assert [row.agent_id for row in rows] == ["car-a"] * 4
    assert sorted(row.center[0] for row in rows) == pytest.approx([8.0, 9.0, 10.0, 11.0])
    assert all(row.center[1] == pytest.approx(-2.0) for row in rows)
    # After the first frame the worker was sent the sweeps of both cooperating agents, one
    # sample late: the stand-in dataset saw a delayed CAV in each of those frames, and it
    # fails a frame whose delay is not the stated one.
    for frame in sent(predictions, "frame", "faulted")[1:]:
        assert {entry["agent_id"] for entry in frame["points"]} == {"rsu", "car-a", "car-b"}
        delays = {name: entry["delay_us"] for name, entry in frame["faults"]["agents"].items()}
        assert delays == {"rsu": 100_000, "car-a": 0, "car-b": 100_000}
