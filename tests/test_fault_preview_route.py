# SPDX-License-Identifier: Apache-2.0
"""The fault studio's routes: the fault preview of one frame and the list of models a fault
can reach.

The scene is synthetic and every number in it is made up. Expected poses are written out
here from the definitions in docs/spec/perturbations.md (world offsets added to the position,
a yaw offset as Rz(yaw) applied before the recorded rotation), or taken from
``decide()`` and ``perturb_sample()``, the fault application a run uses.
"""

from __future__ import annotations

import json
import math
import struct
import sys
from collections.abc import Iterator
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.app.fault_preview_models import FaultModels, FaultPreview
from coperceive.app.jobs import CSRF_HEADER
from coperceive.app.server import create_app
from coperceive.diagnostics import shared_objects
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Clock,
    ImageRef,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.models import registry
from coperceive.models.faults import fault_models
from coperceive.models.spec import load_manifest
from coperceive.remote_view.client import StreamClient
from coperceive.remote_view.scenes import DiskCache, RemoteScenes
from coperceive.robustness import repair
from coperceive.robustness.apply import decide, perturb_sample
from coperceive.robustness.preview import PreviewEgo, PreviewError, choose_ego, fault_preview
from coperceive.robustness.repair import RepairError, RepairSelection, activate
from coperceive.robustness.spec import load_perturbation
from coperceive.se3 import SE3
from coperceive.store import read_scene, write_scene
from coperceive.viewdata import frame_points
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[1]
OPENCOOD = REPO / "plugins" / "opencood" / "coperceive_opencood_model" / "model.yaml"
GRIFFIN = REPO / "plugins" / "griffin" / "coperceive_griffin_model" / "model.yaml"
FAKE = REPO / "tests" / "fake_model_plugin" / "model.yaml"

SCENE = "studio-000"
TIMES = (0, 100_000, 200_000)
URL = f"/api/scenes/{SCENE}/fault-preview"
MODELS_URL = "/api/fault-studio/models"
POST = {"X-Coperceive-Request": "1"}


def _pose(x: float, y: float, z: float, yaw_deg: float) -> SE3:
    return SE3.from_rpy_deg(0.0, 0.0, yaw_deg).translation(x, y, z)


def _cloud(agent: str, sensor: str, time_us: int, count: int) -> PointCloud:
    values: list[float] = []
    for i in range(count):
        values += [1.0 + i + time_us / 1e6, -2.0 + 0.5 * i, 0.25 * i, 0.1 * i]
    return PointCloud(agent, sensor, time_us, count, struct.pack(f"<{count * 4}f", *values))


def _scene(scene_id: str = SCENE) -> Scene:
    """rsu-1 is listed first (an OpenCOOD model's ego is then ego-2, the first vehicle); car-3
    turns at 30 degrees and has a turned and raised LiDAR and a camera; late-4 has no pose
    at the last sample."""
    agents = (
        Agent(
            "rsu-1",
            AgentType.INFRASTRUCTURE,
            tuple(StampedPose(t, _pose(40.0, 0.0, 5.0, 90.0)) for t in TIMES),
        ),
        Agent(
            "ego-2",
            AgentType.VEHICLE,
            tuple(StampedPose(t, _pose(t / 1e4, 0.0, 0.0, 0.0)) for t in TIMES),
        ),
        Agent(
            "car-3",
            AgentType.VEHICLE,
            tuple(StampedPose(t, _pose(5.0 + t / 1e5, 8.0, 0.0, 30.0)) for t in TIMES),
        ),
        Agent(
            "late-4",
            AgentType.VEHICLE,
            tuple(StampedPose(t, _pose(-10.0, 3.0, 0.0, 180.0)) for t in TIMES[:2]),
        ),
    )
    sensors = (
        Sensor("mast", "rsu-1", Modality.LIDAR, SE3.identity()),
        Sensor("top", "ego-2", Modality.LIDAR, SE3.identity().translation(0.0, 0.0, 1.8)),
        Sensor("top", "car-3", Modality.LIDAR, _pose(0.5, 0.0, 1.7, 10.0)),
        Sensor("front", "car-3", Modality.CAMERA, _pose(1.0, 0.0, 1.5, 0.0)),
        Sensor("top", "late-4", Modality.LIDAR, SE3.identity()),
    )
    clouds = [
        _cloud(agent, sensor, t, count)
        for agent, sensor, count in (("rsu-1", "mast", 2), ("ego-2", "top", 3), ("car-3", "top", 4))
        for t in TIMES
    ]
    clouds.append(_cloud("late-4", "top", 0, 1))
    images = tuple(ImageRef("car-3", "front", t, f"camera/front/{t}.png") for t in TIMES[:2])
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=scene_id,
        world_frame="ENU",
        clock=Clock("us", "synthetic fault preview fixture"),
        agents=agents,
        sensors=sensors,
        annotations=(),
        objects=shared_objects(()),
        point_clouds=tuple(clouds),
        images=images,
    )


def _write(folder: Path, scene_id: str = SCENE) -> Path:
    write_scene(_scene(scene_id), folder)
    (folder / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    return folder


@pytest.fixture
def root(tmp_path: Path) -> Path:
    scenes = tmp_path / "scenes"
    _write(scenes / SCENE)
    return scenes


def _client(root: Path, token: str | None = None, remote: RemoteScenes | None = None) -> Any:
    # Any on purpose: without httpx's types the client's methods are unknown to the type
    # checker, and the tests below only read status and JSON.
    return TestClient(create_app(root=root, token=token, remote=remote))


def _sweeps(scene: Scene) -> dict[tuple[str, str, int], int]:
    return {(c.agent_id, c.sensor_id, c.time_us): c.count for c in scene.point_clouds}


def _preview(spec_text: str, time_us: int, ego: str = "ego-2") -> dict[str, Any]:
    scene = _scene()
    document = fault_preview(
        scene, time_us, load_perturbation(spec_text), PreviewEgo(ego, "test"), _sweeps(scene)
    )
    return cast(dict[str, Any], document)


def _agent(document: dict[str, Any], agent_id: str) -> dict[str, Any]:
    (row,) = [row for row in document["agents"] if row["agent_id"] == agent_id]
    return cast(dict[str, Any], row)


def _sensor(row: dict[str, Any], sensor_id: str) -> dict[str, Any]:
    (found,) = [item for item in row["sensors"] if item["sensor_id"] == sensor_id]
    return cast(dict[str, Any], found)


def _se3(values: dict[str, float]) -> SE3:
    keys = ("qw", "qx", "qy", "qz", "tx", "ty", "tz")
    qw, qx, qy, qz, tx, ty, tz = (values[key] for key in keys)
    return SE3(qw, qx, qy, qz, tx, ty, tz)


def _json(pose: SE3) -> dict[str, float]:
    return {
        "qw": pose.qw,
        "qx": pose.qx,
        "qy": pose.qy,
        "qz": pose.qz,
        "tx": pose.tx,
        "ty": pose.ty,
        "tz": pose.tz,
    }


OFFSET = json.dumps(
    {
        "seed": 3,
        "agents": {"car-3": {"pose_offset_x": 1.5, "pose_offset_y": -0.5, "pose_offset_yaw": 2.0}},
    }
)


# -- the preview document ---------------------------------------------------------------


def test_a_pose_offset_moves_the_sent_pose_as_the_spec_defines() -> None:
    document = _preview(OFFSET, 100_000)
    assert document["spec"] == load_perturbation(OFFSET).canonical()
    assert document["spec_version"] == 2
    assert document["ego_agent_id"] == "ego-2"
    row = _agent(document, "car-3")
    assert row["state"] == "sent"
    assert row["faults"] == {"pose_offset_x": 1.5, "pose_offset_y": -0.5, "pose_offset_yaw": 2.0}
    assert (row["source_time_us"], row["delay_us"]) == (100_000, 0)
    recorded = _pose(6.0, 8.0, 0.0, 30.0)  # 5 + t / 1e5 along x, yaw 30
    assert _se3(row["true_pose"]).almost_equal(recorded)
    assert _se3(row["source_pose"]).almost_equal(recorded)
    # x and y added in the world, the yaw turned in front of the recorded rotation: 30 + 2.
    assert _se3(row["sent_pose"]).almost_equal(_pose(7.5, 7.5, 0.0, 32.0))
    error = row["pose_error"]
    assert error["x_m"] == pytest.approx(1.5)
    assert error["y_m"] == pytest.approx(-0.5)
    assert error["z_m"] == pytest.approx(0.0)
    assert error["xy_m"] == pytest.approx(math.hypot(1.5, 0.5))
    assert error["yaw_deg"] == pytest.approx(2.0)
    ego = _agent(document, "ego-2")
    assert (ego["state"], ego["ego"]) == ("ego", True)
    assert ego["sent_pose"] == ego["true_pose"] == ego["source_pose"]
    rsu = _agent(document, "rsu-1")
    assert rsu["state"] == "sent" and rsu["faults"] is None
    assert rsu["sent_pose"] == rsu["true_pose"]
    assert rsu["pose_error"] == {"x_m": 0.0, "y_m": 0.0, "z_m": 0.0, "xy_m": 0.0, "yaw_deg": 0.0}


def test_the_preview_holds_decide_output_for_every_agent_and_sample() -> None:
    specs = [
        "seed=11,pose_noise_xy=0.4,pose_noise_yaw=1.5,packet_loss=0.3,agent_dropout=0.2",
        "seed=2,latency_frames=1",
        OFFSET,
        json.dumps(
            {
                "seed": 5,
                "pose_noise_xy": 0.2,
                "agents": {
                    "car-3": {"time_offset_ms": 100, "sensor_dropout": {"top": 0.5}},
                    "rsu-1": {"drop": True},
                    "late-4": {"pose_offset_z": 0.3},
                },
            }
        ),
    ]
    scene = _scene()
    for text in specs:
        spec = load_perturbation(text)
        for time_us in TIMES:
            document = _preview(text, time_us)
            decisions = {d.agent_id: d for d in decide(scene, time_us, spec, "ego-2")}
            assert [row["agent_id"] for row in document["agents"]] == [
                a.agent_id for a in scene.agents
            ]
            for row in document["agents"]:
                decision = decisions.get(row["agent_id"])
                if decision is None:
                    assert row["state"] == "no_pose"
                    continue
                assert row["source_time_us"] == decision.source_time_us
                expected = None if decision.pose is None else _json(decision.pose)
                assert row["sent_pose"] == expected
                if row["agent_id"] != "ego-2":
                    state = "sent" if decision.message else "packet_lost"
                    assert row["state"] == (state if decision.present else "left_out")
                for sensor in row["sensors"]:
                    assert sensor["dropped"] == decision.dropped(sensor["sensor_id"])


def test_sweeps_are_placed_where_the_model_would_see_them() -> None:
    """``move`` applied to the recorded sweep's world points (the points route at the
    sample's time) gives the sweep the fault application sends, placed with the sent pose."""
    text = json.dumps(
        {
            "seed": 1,
            "agents": {
                "car-3": {
                    "pose_offset_x": -0.7,
                    "pose_offset_yaw": -3.0,
                    "time_offset_ms": 100,
                    "lidar_calibration": {
                        "top": {"offset": {"x": 0.2, "yaw": 1.5, "pitch": 0.5}},
                    },
                },
            },
        }
    )
    scene = _scene()
    document = _preview(text, 200_000)
    row = _agent(document, "car-3")
    assert (row["source_time_us"], row["delay_us"]) == (100_000, 100_000)
    top = _sensor(row, "top")
    assert top["lidar_calibration"] == {
        "x": 0.2,
        "y": 0.0,
        "z": 0.0,
        "roll": 0.0,
        "pitch": 0.5,
        "yaw": 1.5,
    }
    assert (top["data_time_us"], top["points"], top["sent"]) == (100_000, 4, True)
    sample = perturb_sample(
        scene, scene.at(200_000, tolerance=0), load_perturbation(text), ego_agent_id="ego-2"
    )
    sent = sample.agent("car-3")
    assert sent.pose is not None
    (cloud,) = [c for c in sent.point_clouds if c.sensor_id == "top"]
    mount = scene.sensor("car-3", "top").body_from_sensor
    stored = struct.unpack(f"<{cloud.count * 4}f", cloud.xyz_i_f32)
    expected = [
        sent.pose.compose(mount).apply((stored[4 * i], stored[4 * i + 1], stored[4 * i + 2]))
        for i in range(cloud.count)
    ]
    world = frame_points(scene, 100_000, "car-3", "top")
    recorded = struct.unpack(f"<{cloud.count * 3}f", world)
    move = _se3(top["move"])
    world_sent = _se3(top["world_from_sensor_sent"])
    for i in range(cloud.count):
        point = (recorded[3 * i], recorded[3 * i + 1], recorded[3 * i + 2])
        assert move.apply(point) == pytest.approx(expected[i], abs=1e-4)
    # world_from_sensor_sent places the stored sweep where the model sees it, too.
    raw = struct.unpack(f"<{cloud.count * 4}f", _cloud("car-3", "top", 100_000, 4).xyz_i_f32)
    for i in range(cloud.count):
        point = (raw[4 * i], raw[4 * i + 1], raw[4 * i + 2])
        assert world_sent.apply(point) == pytest.approx(expected[i], abs=1e-4)
    camera = _sensor(row, "front")
    assert (camera["recorded"], camera["sent"], camera["points"]) == (True, True, None)
    assert camera["lidar_calibration"] is None


def test_left_out_packet_lost_no_pose_and_dropped_sensors() -> None:
    text = json.dumps(
        {"seed": 0, "agents": {"car-3": {"drop": True}, "rsu-1": {"sensor_dropout": {"mast": 1}}}}
    )
    document = _preview(text, 200_000)
    car = _agent(document, "car-3")
    assert (car["state"], car["sent_pose"], car["source_time_us"]) == ("left_out", None, None)
    assert all(not s["sent"] and s["world_from_sensor_sent"] is None for s in car["sensors"])
    rsu = _agent(document, "rsu-1")
    mast = _sensor(rsu, "mast")
    assert rsu["state"] == "sent"
    assert (mast["dropped"], mast["recorded"], mast["sent"]) == (True, True, False)
    assert mast["world_from_sensor_sent"] is None and mast["move"] is None
    late = _agent(document, "late-4")
    assert late["state"] == "no_pose" and late["true_pose"] is None
    assert _sensor(late, "top")["recorded"] is False
    lost = _preview("seed=0,packet_loss=1", 100_000)
    for agent_id in ("rsu-1", "car-3", "late-4"):
        row = _agent(lost, agent_id)
        found = (row["state"], row["sent_pose"], row["source_time_us"])
        assert found == ("packet_lost", None, 100_000)
        assert all(s["data_time_us"] is None and not s["sent"] for s in row["sensors"])
        # No data is sent, so no sweep has a place to be drawn.
        for sensor in row["sensors"]:
            placed = (sensor["world_from_sensor"], sensor["world_from_sensor_sent"])
            assert placed == (None, None) and sensor["move"] is None
    assert _agent(lost, "ego-2")["state"] == "ego"


def test_a_time_offset_sends_the_earlier_sample() -> None:
    text = json.dumps({"seed": 0, "agents": {"car-3": {"time_offset_ms": 100}}})
    row = _agent(_preview(text, 200_000), "car-3")
    assert (row["source_time_us"], row["delay_us"]) == (100_000, 100_000)
    assert _se3(row["true_pose"]).almost_equal(_pose(7.0, 8.0, 0.0, 30.0))
    assert _se3(row["sent_pose"]).almost_equal(_pose(6.0, 8.0, 0.0, 30.0))
    assert row["sent_pose"] == row["source_pose"]
    top = _sensor(row, "top")
    assert (top["data_time_us"], top["points"]) == (100_000, 4)
    assert _se3(top["move"]).almost_equal(SE3.identity())
    # 100 ms before the first sample there is none: the agent is left out.
    assert _agent(_preview(text, 0), "car-3")["state"] == "left_out"


@pytest.mark.parametrize(
    ("text", "time_us", "fragment"),
    [
        ('{"seed": 0, "agents": {"ego-2": {"pose_offset_x": 1}}}', 0, "the ego is never"),
        ('{"seed": 0, "agents": {"car-9": {"pose_offset_x": 1}}}', 0, "names agent 'car-9'"),
        ('{"agents": {"car-3": {"sensor_dropout": {"rear": 1}}}}', 0, "names sensor 'rear'"),
        ("seed=0", 50_000, "has no pose at time_us 50000"),
        ("pose_noise_xy=inf", 0, "pose_noise_xy must be a finite number"),
        ("latency_ms=inf", 0, "latency_ms must be a finite number"),
        (
            '{"agents": {"car-3": {"pose_offset_x": 1.7e308, "pose_offset_y": 1.7e308}}}',
            0,
            "beyond the range of numbers",
        ),
        # Finite, but too large to turn into microseconds.
        ("latency_ms=1e306", 0, "latency_ms is too large to count in microseconds"),
        (
            '{"agents": {"car-3": {"time_offset_ms": 1e306}}}',
            0,
            "time_offset_ms of agent 'car-3' is too large to count in microseconds",
        ),
    ],
)
def test_the_preview_refuses_what_it_cannot_show(text: str, time_us: int, fragment: str) -> None:
    with pytest.raises(PreviewError, match=fragment):
        _preview(text, time_us)


def test_a_pose_beyond_the_range_of_numbers_is_refused() -> None:
    scene = _scene()
    far = Agent(
        "far-5",
        AgentType.VEHICLE,
        tuple(StampedPose(t, _pose(1e308, 0.0, 0.0, 0.0)) for t in TIMES),
    )
    scene = replace(scene, agents=(*scene.agents, far))
    spec = load_perturbation('{"agents": {"far-5": {"pose_offset_x": 1e308}}}')
    with pytest.raises(PreviewError, match="beyond the range of numbers"):
        fault_preview(scene, 0, spec, PreviewEgo("ego-2", "test"), _sweeps(scene))


def test_the_ego_follows_the_model_rule() -> None:
    scene = _scene()
    assert choose_ego(scene).agent_id == "rsu-1"
    assert choose_ego(scene, ego_agent="car-3").agent_id == "car-3"
    with pytest.raises(PreviewError, match="not an agent of scene"):
        choose_ego(scene, ego_agent="car-9")
    with pytest.raises(PreviewError, match="without its plugin"):
        choose_ego(scene, model_key="cobevt-lidar-v2xset")
    opencood = load_manifest(OPENCOOD)
    key = next(iter(opencood.models))
    ego = choose_ego(scene, manifest=opencood, model_key=key)
    assert ego.agent_id == "ego-2"  # the first vehicle, though rsu-1 is listed first
    assert ego.model == ("opencood", key)
    assert ego.rule == f"the first vehicle of the agents model opencood {key} runs on"
    assert ego.read == {("rsu-1", "mast"), ("ego-2", "top"), ("car-3", "top"), ("late-4", "top")}
    assert ego.warnings == ()
    pinned = choose_ego(scene, manifest=opencood, model_key=key, ego_agent="car-3")
    assert pinned.agent_id == "car-3"
    assert pinned.rule == f"named in the request, as option ego_agent of model opencood {key}"
    with pytest.raises(PreviewError, match="not one of the agents model opencood"):
        choose_ego(scene, manifest=opencood, model_key=key, ego_agent="car-9")
    with pytest.raises(PreviewError, match="name one in model"):
        choose_ego(scene, manifest=opencood)
    with pytest.raises(PreviewError, match="has no model 'nope'"):
        choose_ego(scene, manifest=opencood, model_key="nope")
    griffin = load_manifest(GRIFFIN)
    with pytest.raises(PreviewError, match="Faults cannot be applied to model griffin"):
        choose_ego(scene, manifest=griffin, model_key=next(iter(griffin.models)))
    fake = load_manifest(FAKE)
    plain = choose_ego(scene, manifest=fake)
    assert (plain.agent_id, plain.rule) == ("rsu-1", "the first agent model fake default runs on")
    assert len(plain.warnings) == 1 and "inputs.frame_inputs" in plain.warnings[0]
    with pytest.raises(PreviewError, match="no option that names its ego"):
        choose_ego(scene, manifest=fake, ego_agent="car-3")
    document = fault_preview(scene, 0, load_perturbation(OFFSET), ego, _sweeps(scene))
    assert document["model"] == {"plugin": "opencood", "key": key}
    front = _sensor(_agent(cast(dict[str, Any], document), "car-3"), "front")
    assert front["read_by_model"] is False  # the OpenCOOD models read LiDAR only
    assert _sensor(_agent(_preview(OFFSET, 0), "car-3"), "front")["read_by_model"] is None


def test_the_ego_option_default_and_a_required_ego_option_apply_as_in_a_run() -> None:
    """A run without the ego option uses its declared default and refuses a required one, so
    the preview does the same."""
    scene = _scene()
    opencood = load_manifest(OPENCOOD)
    key = next(iter(opencood.models))
    spec = opencood.models[key]
    option = spec.options["ego_agent"]

    def with_option(**changes: object) -> Any:
        changed = replace(spec, options={**spec.options, "ego_agent": replace(option, **changes)})
        return replace(opencood, models={key: changed})

    manifest = with_option(default="car-3")
    defaulted = choose_ego(scene, manifest=manifest, model_key=key)
    assert defaulted.agent_id == "car-3"
    assert defaulted.rule == f"the default of option ego_agent of model opencood {key}"
    named = choose_ego(scene, manifest=manifest, model_key=key, ego_agent="rsu-1")
    assert named.agent_id == "rsu-1"
    with pytest.raises(PreviewError, match="needs option ego_agent to name its ego"):
        choose_ego(scene, manifest=with_option(default=None, required=True), model_key=key)


# -- the model list ------------------------------------------------------------------------


class _Entry:
    """An installed plugin as importlib.metadata lists it; ``load`` gives its manifest."""

    def __init__(
        self, name: str, manifest: Path | None, error: BaseException | None = None
    ) -> None:
        self.name = name
        self.group = "coperceive.models"
        self.value = f"{name}_plugin:MANIFEST"
        self.manifest = manifest
        self.error = error

    def load(self) -> object:
        if self.error is not None:
            raise self.error
        if self.manifest is None:
            raise ImportError(f"No module named '{self.name}_plugin'")
        return self.manifest


@pytest.fixture
def plugins(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    entries = [
        _Entry("opencood", OPENCOOD),
        _Entry("griffin", GRIFFIN),
        _Entry("fake", FAKE),
        _Entry("broken", None),
    ]

    def entry_points(**kwargs: object) -> list[_Entry]:
        group = kwargs.get("group")
        return [entry for entry in entries if group is None or entry.group == group]

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    registry.clear_cache()
    yield
    registry.clear_cache()


@pytest.mark.usefixtures("plugins")
def test_the_model_list_is_read_from_the_manifests() -> None:
    document = cast(dict[str, Any], fault_models())
    assert FaultModels.model_validate(document).model_dump() == document
    plugins = {row["name"]: row for row in document["plugins"]}
    assert list(plugins) == ["broken", "fake", "griffin", "opencood"]
    assert plugins["broken"]["models"] == []
    assert "could not be loaded" in plugins["broken"]["error"]
    for name, path in (("opencood", OPENCOOD), ("griffin", GRIFFIN), ("fake", FAKE)):
        manifest = load_manifest(path)
        rows = plugins[name]["models"]
        assert [row["key"] for row in rows] == list(manifest.models)
        for row in rows:
            spec = manifest.models[row["key"]]
            assert row["gpu"] is spec.resources.gpu
            declared = spec.inputs.frame_inputs
            assert row["frame_inputs"] == (None if declared is None else list(declared))
    for row in plugins["opencood"]["models"]:
        assert (row["faults"], row["reason"]) == ("applied", None)
        assert (row["summary"], row["recompute"]) == ("Runs as a cluster job", "cluster_job")
        assert row["ego"] == {"option": "ego_agent", "first_of_type": "vehicle"}
        assert row["title"] is not None
    for row in plugins["griffin"]["models"]:
        assert (row["faults"], row["recompute"]) == ("refused", None)
        assert row["summary"] == "Faults cannot be applied to this model"
        assert "inputs.frame_inputs is empty" in row["reason"]
    for row in plugins["fake"]["models"]:
        assert (row["faults"], row["recompute"]) == ("not_declared", "cluster_job")
        assert "does not say what the model reads" in row["reason"]


@pytest.mark.usefixtures("plugins")
def test_the_model_route_returns_the_list_and_declares_its_model(root: Path) -> None:
    client = _client(root)
    response = client.get(MODELS_URL)
    assert response.status_code == 200, response.text
    assert response.json() == fault_models()
    api = create_app(root=root, token=None).openapi()
    content = api["paths"][MODELS_URL]["get"]["responses"]["200"]["content"]
    assert content["application/json"]["schema"] == {"$ref": "#/components/schemas/FaultModels"}


class _RepairEntry:
    """A repair method that an installed package registers; listing must never import it."""

    name = "zz-package-fix"
    group = repair.GROUP
    value = "zz_package_fix:METHOD"

    def load(self) -> object:
        raise AssertionError("the model list imported a repair package")


@pytest.fixture
def repair_package(plugins: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    listed = metadata.entry_points  # the plugins fixture's stand-in

    def entry_points(**kwargs: object) -> object:
        return [_RepairEntry()] if kwargs.get("group") == repair.GROUP else listed(**kwargs)

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    repair.clear_cache()
    yield
    repair.clear_cache()


@pytest.mark.usefixtures("repair_package")
def test_the_model_list_names_the_repairs_each_model_can_take(root: Path) -> None:
    """Every name --repair accepts, a package's by name only; per model the ones model run
    --repair accepts for what it reads (activate's rule), and none where faults are refused."""
    document = cast(dict[str, Any], fault_models())
    assert FaultModels.model_validate(document).model_dump() == document
    # The options a run records when none is given: a run repaired with others is told apart.
    recorded = activate(RepairSelection("bev-grid-search"), perturbed=True, modalities=("lidar",))
    assert recorded is not None
    options = recorded.record()["options"]
    assert isinstance(options, dict) and options["cell_m"] == "0.4"
    known = {"name": "bev-grid-search", "source": "builtin", "version": "1"}
    unread = {"version": None, "modalities": None, "options": None}
    assert document["repairs"] == [
        {**known, "modalities": ["lidar"], "options": options},
        {"name": "zz-package-fix", "source": "package", **unread},
    ]
    plugins = {row["name"]: row for row in document["plugins"]}
    named = {
        (name, row["key"]): row["repairs"] for name in plugins for row in plugins[name]["models"]
    }
    assert named[("fake", "default")] == ["bev-grid-search", "zz-package-fix"]
    assert named[("fake", "known-answer")] == ["zz-package-fix"]  # camera only: no LiDAR
    for name, path in (("opencood", OPENCOOD), ("griffin", GRIFFIN), ("fake", FAKE)):
        for key, spec in load_manifest(path).models.items():
            listed = named[(name, key)]
            if name == "griffin":
                assert listed == [], key
                continue
            try:
                activate(
                    RepairSelection("bev-grid-search"),
                    perturbed=True,
                    modalities=spec.inputs.modalities,
                )
            except RepairError:
                assert "bev-grid-search" not in listed, key
            else:
                assert "bev-grid-search" in listed, key
    assert _client(root).get(MODELS_URL).json() == document


# -- the preview route ---------------------------------------------------------------------


def test_the_preview_route_returns_the_document_and_declares_its_model(root: Path) -> None:
    client = _client(root)
    response = client.post(URL, json={"time_us": 100_000, "spec": OFFSET}, headers=POST)
    assert response.status_code == 200, response.text
    scene = read_scene(root / SCENE)
    ego = PreviewEgo("rsu-1", "the first agent of the scene")
    expected = fault_preview(scene, 100_000, load_perturbation(OFFSET), ego, _sweeps(scene))
    assert response.json() == expected
    assert FaultPreview.model_validate(expected).model_dump() == expected
    api = create_app(root=root, token=None).openapi()
    operation = api["paths"][URL.replace(SCENE, "{scene_id}")]["post"]
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema == {"$ref": "#/components/schemas/FaultPreview"}
    request = operation["requestBody"]["content"]["application/json"]["schema"]
    assert request == {"$ref": "#/components/schemas/FaultPreviewRequest"}


@pytest.mark.usefixtures("plugins")
def test_the_preview_route_applies_a_model_ego_rule(root: Path) -> None:
    key = next(iter(load_manifest(OPENCOOD).models))
    client = _client(root)
    body = {"time_us": 0, "spec": OFFSET, "plugin": "opencood", "model": key}
    answer = client.post(URL, json=body, headers=POST)
    assert answer.status_code == 200, answer.text
    document = answer.json()
    assert document["ego_agent_id"] == "ego-2"
    assert document["model"] == {"plugin": "opencood", "key": key}
    pinned = client.post(URL, json={**body, "ego_agent": "car-3"}, headers=POST)
    assert pinned.status_code == 400, pinned.text  # the spec faults car-3, now the ego
    assert "is the ego of scene" in pinned.json()["detail"]
    griffin = next(iter(load_manifest(GRIFFIN).models))
    refused = client.post(URL, json={**body, "plugin": "griffin", "model": griffin}, headers=POST)
    assert refused.status_code == 400
    detail = refused.json()["detail"]
    assert detail.startswith(f"Faults cannot be applied to model griffin {griffin}.")
    unknown = client.post(URL, json={**body, "plugin": "nope"}, headers=POST)
    assert unknown.status_code == 400
    assert "no model plugin named 'nope'" in unknown.json()["detail"]
    broken = client.post(URL, json={**body, "plugin": "broken", "model": None}, headers=POST)
    assert broken.status_code == 400
    assert broken.json()["detail"].startswith("plugin 'broken' cannot be read: entry point")


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RuntimeError("the plugin needs a GPU driver"), "the plugin needs a GPU driver"),
        (SyntaxError("invalid syntax"), "invalid syntax"),
        (SystemExit("no CUDA"), "no CUDA (the plugin exited while it was imported)"),
    ],
)
def test_a_plugin_that_fails_while_it_is_imported_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException, reason: str
) -> None:
    """The preview reads a named plugin as the model list does: whatever the plugin raises
    while it is imported is the reason of a 400, never a server error."""
    entry = _Entry("exploding", OPENCOOD, error)

    def entry_points(**kwargs: object) -> list[_Entry]:
        return [entry]

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    registry.clear_cache()
    try:
        body = {"time_us": 0, "spec": OFFSET, "plugin": "exploding"}
        response = _client(root).post(URL, json=body, headers=POST)
        assert response.status_code == 400, response.text
        detail = response.json()["detail"]
        assert detail == (
            f"plugin 'exploding' cannot be read: {reason}. Reinstall it, or leave plugin out "
            "to preview without a model."
        )
        (row,) = cast(list[dict[str, Any]], fault_models()["plugins"])
        assert (row["name"], row["error"], row["models"]) == ("exploding", reason, [])
    finally:
        registry.clear_cache()


@pytest.mark.parametrize(
    ("body", "status", "fragment"),
    [
        ({"time_us": 0, "spec": "seed=0,bogus=1"}, 400, "unknown perturbation key 'bogus'"),
        ({"time_us": 0, "spec": "{not json"}, 400, "perturbation JSON"),
        ({"time_us": 0, "spec": '{"seed": 0, "agents": {"rsu-1": {"drop": 1}}}'}, 400, "drop"),
        # Too deep for the JSON reader on some Python versions; never a server error.
        ({"time_us": 0, "spec": '{"a":' + "[" * 32_000 + "]" * 32_000 + "}"}, 400, None),
        ({"time_us": 0, "spec": "seed=0", "ego_agent": "car-9"}, 400, "not an agent"),
        ({"time_us": 0, "spec": "seed=0", "model": "x"}, 400, "without its plugin"),
        ({"time_us": 7, "spec": "seed=0"}, 400, "has no pose at time_us 7"),
        ({"time_us": 0, "spec": "latency_ms=1e306"}, 400, "too large to count in microseconds"),
        (
            {"time_us": 0, "spec": '{"agents": {"car-3": {"time_offset_ms": 1e306}}}'},
            400,
            "time_offset_ms of agent 'car-3' is too large",
        ),
        # An integer too large for a float: the spec loader itself cannot read it.
        ({"time_us": 0, "spec": '{"latency_ms": 1' + "0" * 400 + "}"}, 400, "too large to use"),
        ({"time_us": 0, "spec": "seed=0", "extra": 1}, 422, None),
        ({"time_us": 0, "spec": ""}, 422, None),
        ({"time_us": 0, "spec": "x" * 65_537}, 422, None),
        ({"time_us": True, "spec": "seed=0"}, 422, None),
        ({"time_us": 2**63, "spec": "seed=0"}, 422, None),
        ({"spec": "seed=0"}, 422, None),
    ],
)
def test_the_preview_route_refuses_a_bad_request(
    root: Path, body: dict[str, object], status: int, fragment: str | None
) -> None:
    response = _client(root).post(URL, json=body, headers=POST)
    assert response.status_code == status, response.text
    if fragment is not None:
        assert fragment in response.json()["detail"]


@pytest.mark.parametrize(
    ("scene_id", "status"),
    [("a%00b", 400), ("a%5Cb", 400), ("a..b", 400), (f"{SCENE}.partial", 400), ("missing", 404)],
)
def test_the_preview_route_refuses_bad_scene_ids(root: Path, scene_id: str, status: int) -> None:
    path = f"/api/scenes/{scene_id}/fault-preview"
    response = _client(root).post(path, json={"time_us": 0, "spec": "seed=0"}, headers=POST)
    assert response.status_code == status, response.text


def test_the_routes_follow_the_token_and_header_rules(root: Path) -> None:
    client = _client(root, token="secret")
    body = {"time_us": 0, "spec": "seed=0"}
    assert client.post(URL, json=body, headers=POST).status_code == 401
    assert client.get(MODELS_URL).status_code == 401
    auth = {"Authorization": "Bearer secret"}
    no_header = client.post(URL, json=body, headers=auth)
    assert no_header.status_code == 403
    assert no_header.json()["detail"] == f"missing {CSRF_HEADER}: 1"
    assert client.post(URL, json=body, headers={**auth, **POST}).status_code == 200
    assert client.get(MODELS_URL, headers=auth).status_code == 200
    wrong = {"Authorization": "Bearer nope", **POST}
    assert client.post(URL, json=body, headers=wrong).status_code == 401
    # Without a token the header rule still holds.
    assert _client(root).post(URL, json=body).status_code == 403


def test_links_are_refused(root: Path, tmp_path: Path) -> None:
    client = _client(root)
    body = {"time_us": 0, "spec": "seed=0"}
    assert client.post(URL, json=body, headers=POST).status_code == 200
    # A link inside the served folder to one of its own scenes.
    (root / "alias").symlink_to(root / SCENE, target_is_directory=True)
    inside = client.post("/api/scenes/alias/fault-preview", json=body, headers=POST)
    assert inside.status_code == 400, inside.text
    assert "is reached through a link" in inside.json()["detail"]
    # A link to a scene outside the served folder.
    outside = _write(tmp_path / "elsewhere" / "outside", "outside")
    (root / "outside").symlink_to(outside, target_is_directory=True)
    away = client.post("/api/scenes/outside/fault-preview", json=body, headers=POST)
    assert away.status_code == 400, away.text
    # A real scene folder whose pose table is a link.
    linked = _write(root / "linked", "linked")
    table = linked / "poses.parquet"
    assert table.is_file()
    target = tmp_path / "poses-copy.parquet"
    target.write_bytes(table.read_bytes())
    table.unlink()
    table.symlink_to(target)
    answer = client.post("/api/scenes/linked/fault-preview", json=body, headers=POST)
    assert answer.status_code == 400, answer.text
    assert "a table in it is a link" in answer.json()["detail"]


def test_the_preview_writes_nothing(root: Path) -> None:
    def listing() -> list[tuple[str, int, int]]:
        files = sorted(path for path in root.parent.rglob("*") if path.is_file())
        return [(str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in files]

    client = _client(root)
    before = listing()
    response = client.post(URL, json={"time_us": 100_000, "spec": OFFSET}, headers=POST)
    assert response.status_code == 200, response.text
    assert listing() == before


def test_a_cluster_scene_is_previewed_from_its_mirror(root: Path, tmp_path: Path) -> None:
    """Viewing a cluster scene over SSH: the scene comes from the local mirror and the sweep
    counts from the stream's point index; no sweep is fetched. The streamer runs here as a
    local process, as in tests/test_remote_view.py."""
    argv = [sys.executable, "-m", "coperceive", "dataset", "stream", "--root", str(root)]
    stream = StreamClient(argv, timeout_s=30)
    mirror = tmp_path / "mirror"
    remote = RemoteScenes(stream, mirror, DiskCache(tmp_path / "disk-cache", 64 * 1024**2))
    try:
        client = _client(mirror, remote=remote)
        body = {"time_us": 100_000, "spec": OFFSET}
        answer = client.post(URL, json=body, headers=POST)
        assert answer.status_code == 200, answer.text
        assert answer.json() == _client(root).post(URL, json=body, headers=POST).json()
        assert not (mirror / SCENE / "points.bin").exists()
        refused = client.post("/api/scenes/a..b/fault-preview", json=body, headers=POST)
        assert refused.status_code == 400
        missing = client.post("/api/scenes/missing/fault-preview", json=body, headers=POST)
        assert missing.status_code == 404
    finally:
        stream.close()
