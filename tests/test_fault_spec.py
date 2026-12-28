# SPDX-License-Identifier: Apache-2.0
"""Fault spec version 2: each per-agent fault against its definition, on synthetic data.

Expected values are worked out from the definitions in ``docs/spec/perturbations.md``
(right-handed world, ``world_from_body`` poses, body x forward / y left / z up,
``body_from_sensor`` extrinsics, as in ADR 0012), not read back from the code under test.
Where a test pins an arithmetic order instead, it says so.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import shlex
import struct
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeVar

import pytest
from coperceive.adapters.paths import Template
from coperceive.cli import main
from coperceive.diagnostics import shared_objects
from coperceive.evaluation.predictions import read_run_meta
from coperceive.evaluation.schemautil import SchemaError, validate_schema
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    Clock,
    ImageRef,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.models.batch import BatchError, RunOptions, run_batch
from coperceive.models.inputs import build_frame
from coperceive.models.protocol import Frame
from coperceive.models.slurm import plan_sbatch
from coperceive.models.spec import (
    Inputs,
    ModelSpec,
    Outputs,
    Resources,
    load_manifest,
    select_model,
)
from coperceive.robustness import (
    SPEC_FORMAT,
    SPEC_VERSION,
    AgentFaults,
    LidarCalibration,
    PerturbationError,
    PerturbationSpec,
    calibration_transform,
    export_perturbed_inputs,
    fault_rng,
    perturb_sample,
    transform_sweep,
)
from coperceive.robustness.apply import AgentDecision, decide
from coperceive.robustness.spec import load_perturbation
from coperceive.se3 import SE3
from coperceive.store import read_scene, write_scene
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

ROOT = Path(__file__).parents[1]
SCHEMA: dict[str, object] = json.loads(
    (ROOT / "docs/spec/fault-spec.schema.json").read_text(encoding="utf-8")
)
TIMES = (0, 100_000, 200_000, 300_000)
E_TOP = SE3.identity().translation(0.0, 0.0, 1.5)
E_REAR = SE3.from_rpy_deg(0.0, 0.0, 180.0).translation(-1.0, 0.0, 1.0)
POINTS = ((8.0, -2.0, 0.25), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0))
Rows = list[tuple[float, float, float, float]]
_T = TypeVar("_T")


def _cloud(agent_id: str, sensor_id: str, time_us: int) -> PointCloud:
    """Three points with exact coordinates; intensity is the index of the sample."""
    values: list[float] = []
    for x, y, z in POINTS:
        values.extend([x, y, z, float(TIMES.index(time_us))])
    return PointCloud(agent_id, sensor_id, time_us, len(POINTS), struct.pack("<12f", *values))


def _scene() -> Scene:
    """Ego, a moving car heading along world +y, a tilted car and a mast. Synthetic.

    ``car`` is at ``(10 + t / 100 ms, 5, 0.5)``; ``tilted`` has yaw 30, pitch 5, roll 3
    degrees at ``(1, 2, 3)``; ``mast`` has no rotation at ``(40, -6, 3)``.
    """
    turn = SE3.from_rpy_deg(0.0, 0.0, 90.0)
    tilt = SE3.from_rpy_deg(3.0, 5.0, 30.0).translation(1.0, 2.0, 3.0)
    still = SE3.identity()
    agents = (
        Agent(
            "ego",
            AgentType.VEHICLE,
            tuple(StampedPose(t, still.translation(t / 100_000, 0.0, 0.0)) for t in TIMES),
        ),
        Agent(
            "car",
            AgentType.VEHICLE,
            tuple(StampedPose(t, turn.translation(10.0 + t / 100_000, 5.0, 0.5)) for t in TIMES),
        ),
        Agent("tilted", AgentType.VEHICLE, tuple(StampedPose(t, tilt) for t in TIMES)),
        Agent(
            "mast",
            AgentType.INFRASTRUCTURE,
            tuple(StampedPose(t, still.translation(40.0, -6.0, 3.0)) for t in TIMES),
        ),
    )
    sensors = (
        Sensor("lidar", "ego", Modality.LIDAR, E_TOP),
        Sensor("lidar", "car", Modality.LIDAR, E_TOP),
        Sensor("lidar_rear", "car", Modality.LIDAR, E_REAR),
        Sensor("cam", "car", Modality.CAMERA, still, 64, 48, 40.0, 40.0, 32.0, 24.0),
        Sensor("lidar", "mast", Modality.LIDAR, still),
    )
    clouds = tuple(
        _cloud(sensor.agent_id, sensor.sensor_id, t)
        for sensor in sensors
        if sensor.modality is Modality.LIDAR
        for t in TIMES
    )
    images = tuple(ImageRef("car", "cam", t, f"car/cam/{t:07d}.png") for t in TIMES)
    annotations = (
        Annotation("ego", 0, "1", "car", (1.0, 0.0, 0.0), (4.0, 2.0, 1.5), SE3.identity()),
    )
    return Scene(
        SCHEMA_VERSION,
        "faults",
        "world",
        Clock("us", "fault spec fixture"),
        agents,
        sensors,
        annotations,
        shared_objects(annotations),
        clouds,
        images,
    )


def _spec(faults: AgentFaults, agent_id: str = "car", seed: int = 0) -> PerturbationSpec:
    return PerturbationSpec(seed=seed, agents=((agent_id, faults),))


def _decision(
    scene: Scene, time_us: int, spec: PerturbationSpec, agent_id: str = "car"
) -> AgentDecision:
    return next(d for d in decide(scene, time_us, spec, "ego") if d.agent_id == agent_id)


def _quat(pose: SE3) -> tuple[float, float, float, float]:
    sign = -1.0 if pose.qw < 0.0 else 1.0
    return (sign * pose.qw, sign * pose.qx, sign * pose.qy, sign * pose.qz)


def _rows(data: bytes) -> Rows:
    return [(x, y, z, i) for x, y, z, i in struct.iter_unpack("<4f", data)]


def _sent_sweep(scene: Scene, time_us: int, spec: PerturbationSpec, sensor_id: str) -> bytes:
    """The sweep of ``car``'s sensor in the perturbed sample, as bytes."""
    sample = perturb_sample(scene, scene.at(time_us, tolerance=0), spec, ego_agent_id="ego")
    clouds = [c for c in sample.agent("car").point_clouds if c.sensor_id == sensor_id]
    assert len(clouds) == 1
    return clouds[0].xyz_i_f32


def _stream(array_text: bytes) -> random.Random:
    """The generator the perturbations page defines, from ``hashlib`` and ``random`` alone."""
    digest = hashlib.blake2s(array_text, digest_size=8).digest()
    return random.Random(int.from_bytes(digest, "big"))


def _dropout_stream(seed: int, time_us: int, agent_id: str, sensor_id: str) -> random.Random:
    """The sensor dropout stream in scene ``faults``, for ids that need no JSON escape."""
    text = f'[{seed},"faults",{time_us},"sensor_dropout","{agent_id}","{sensor_id}"]'
    return _stream(text.encode("ascii"))


def _calibration(offset: tuple[float, ...] = (), drift: tuple[float, ...] = ()) -> LidarCalibration:
    def six(values: tuple[float, ...]) -> tuple[float, float, float, float, float, float]:
        x, y, z, roll, pitch, yaw = (*values, *([0.0] * (6 - len(values))))
        return (x, y, z, roll, pitch, yaw)

    return LidarCalibration(offset=six(offset), drift_per_s=six(drift))


FULL_ERROR = _calibration((0.5,), (1.0, 0.0, 0.0, 0.0, 0.0, 10.0))
FULL_BLOCK = AgentFaults(
    pose_offset_x=0.5,
    pose_offset_yaw=10,
    time_offset_ms=150,
    sensor_dropout=(("lidar", 0.5),),
    lidar_calibration=(("lidar", FULL_ERROR),),
)
FULL = PerturbationSpec(seed=7, latency_frames=1, pose_noise_xy=0.2, agents=(("car", FULL_BLOCK),))
FULL_JSON: dict[str, object] = {
    "format": "coperceive-fault-spec",
    "format_version": 2,
    "seed": 7,
    "latency_frames": 1,
    "latency_ms": None,
    "packet_loss": None,
    "pose_noise_xy": 0.2,
    "pose_noise_yaw": None,
    "max_agents": None,
    "agent_dropout": None,
    "agents": {
        "car": {
            "pose_offset_x": 0.5,
            "pose_offset_yaw": 10.0,
            "time_offset_ms": 150.0,
            "sensor_dropout": {"lidar": 0.5},
            "lidar_calibration": {
                "lidar": {"offset": {"x": 0.5}, "drift_per_s": {"x": 1.0, "yaw": 10.0}}
            },
        }
    },
}
FULL_CANONICAL = (
    '{"agents":{"car":{"lidar_calibration":{"lidar":{"drift_per_s":{"x":1.0,"yaw":10.0},'
    '"offset":{"x":0.5}}},"pose_offset_x":0.5,"pose_offset_yaw":10.0,'
    '"sensor_dropout":{"lidar":0.5},"time_offset_ms":150.0}},'
    '"format":"coperceive-fault-spec","format_version":2,"latency_frames":1,'
    '"pose_noise_xy":0.2,"seed":7}'
)


# --- the spec: version rule, recorded object, canonical text ----------------------------


def test_a_version_is_written_only_when_a_per_agent_fault_is_set() -> None:
    assert (SPEC_FORMAT, SPEC_VERSION) == ("coperceive-fault-spec", 2)
    zero = AgentFaults(
        pose_offset_x=0.0,
        pose_offset_yaw=-0.0,
        time_offset_ms=0,
        sensor_dropout=(("lidar", 0),),
        lidar_calibration=(("lidar", LidarCalibration()),),
    )
    assert zero.is_empty() and zero == AgentFaults()
    spec = PerturbationSpec(seed=3, pose_noise_xy=0.5, agents=(("car", zero),))
    assert spec == PerturbationSpec(seed=3, pose_noise_xy=0.5)
    assert spec.version == 1 and spec.agents == ()
    assert spec.canonical() == "pose_noise_xy=0.5,seed=3"
    assert "format" not in spec.to_json() and "agents" not in spec.to_json()
    assert FULL.version == 2


def test_the_version_2_object_and_its_canonical_text() -> None:
    assert FULL.to_json() == FULL_JSON
    assert list(FULL.to_json())[:3] == ["format", "format_version", "seed"]
    assert list(FULL.to_json())[-1] == "agents"
    assert FULL.canonical() == FULL_CANONICAL
    # Whole-number fields stay integers; every other number is written as a float.
    typed = PerturbationSpec(
        seed=1,
        latency_ms=50,
        packet_loss=1,
        max_agents=2,
        agents=(("b", AgentFaults(pose_offset_z=2)), ("a", AgentFaults(pose_offset_y=-1))),
    )
    assert typed.canonical() == (
        '{"agents":{"a":{"pose_offset_y":-1.0},"b":{"pose_offset_z":2.0}},'
        '"format":"coperceive-fault-spec","format_version":2,"latency_ms":50.0,'
        '"max_agents":2,"packet_loss":1.0,"seed":1}'
    )
    assert [agent_id for agent_id, _ in typed.agents] == ["a", "b"]
    # Equal specs have one recorded object and one text: a version 2 spec stores its number
    # fields as floats, whether they were given as integers, floats or a negative zero.
    block = (("a", AgentFaults(pose_offset_y=-1)),)
    loose = PerturbationSpec(latency_ms=50, packet_loss=1, pose_noise_xy=-0.0, agents=block)
    exact = PerturbationSpec(latency_ms=50.0, packet_loss=1.0, pose_noise_xy=0.0, agents=block)
    assert loose == exact
    recorded = json.dumps(loose.to_json())
    assert recorded == json.dumps(exact.to_json())
    assert '"latency_ms": 50.0, "packet_loss": 1.0, "pose_noise_xy": 0.0' in recorded
    assert loose.canonical() == exact.canonical()
    assert loose.canonical() == (
        '{"agents":{"a":{"pose_offset_y":-1.0}},"format":"coperceive-fault-spec",'
        '"format_version":2,"latency_ms":50.0,"packet_loss":1.0,"pose_noise_xy":0.0,"seed":0}'
    )
    assert json.dumps(load_perturbation(loose.canonical()).to_json()) == recorded
    # A version 1 spec keeps the value it was given, as it always did.
    assert json.dumps(PerturbationSpec(latency_ms=50).to_json()["latency_ms"]) == "50"
    assert json.dumps(replace(loose, agents=()).to_json()["latency_ms"]) == "50.0"


def test_the_canonical_text_round_trips_and_survives_a_shell() -> None:
    assert load_perturbation(FULL_CANONICAL) == FULL
    assert PerturbationSpec.from_json(json.loads(json.dumps(FULL.to_json()))) == FULL
    assert load_perturbation(json.dumps(FULL.to_json(), indent=2)).canonical() == FULL_CANONICAL
    ids = ["car 2", "it's", 'say "hi"', "$HOME", "`id`", "-rf", "a\\b", "line\nbreak", "caf\u00e9"]
    spec = PerturbationSpec(
        seed=2,
        agents=tuple(
            (agent_id, AgentFaults(sensor_dropout=((agent_id, 0.25),))) for agent_id in ids
        ),
    )
    text = spec.canonical()
    assert text.isascii() and "\n" not in text and text.startswith('{"')
    assert shlex.split(shlex.quote(text)) == [text]
    assert shlex.split(f"--perturb {shlex.quote(text)}") == ["--perturb", text]
    assert load_perturbation(text) == spec
    assert load_perturbation(text).canonical() == text


def _pairs(items: dict[str, _T]) -> tuple[tuple[str, _T], ...]:
    return tuple(items.items())


_number = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False)
_fraction = st.floats(min_value=0.0, max_value=1.0)
_ids = st.text(min_size=1, max_size=4)
_six = st.tuples(_number, _number, _number, _number, _number, _number)
_errors = st.dictionaries(_ids, st.builds(LidarCalibration, offset=_six, drift_per_s=_six))
_blocks = st.builds(
    AgentFaults,
    pose_offset_x=st.none() | _number,
    pose_offset_y=st.none() | _number,
    pose_offset_z=st.none() | _number,
    pose_offset_yaw=st.none() | _number,
    time_offset_ms=st.none() | st.floats(min_value=0.0, max_value=1e6),
    sensor_dropout=st.dictionaries(_ids, _fraction, max_size=2).map(_pairs),
    lidar_calibration=_errors.map(_pairs),
)
_specs = st.builds(
    PerturbationSpec,
    seed=st.integers(min_value=0, max_value=2**31),
    latency_frames=st.none() | st.integers(min_value=0, max_value=5),
    packet_loss=st.none() | _fraction,
    pose_noise_xy=st.none() | st.floats(min_value=0.0, max_value=1e3),
    agents=st.dictionaries(_ids, _blocks, max_size=3).map(_pairs),
)


@settings(max_examples=60, deadline=None)
@given(_specs)
def test_any_spec_round_trips_through_its_recorded_and_canonical_forms(
    spec: PerturbationSpec,
) -> None:
    recorded = json.loads(json.dumps(spec.to_json()))
    assert PerturbationSpec.from_json(recorded) == spec
    validate_schema(recorded, SCHEMA)
    text = spec.canonical()
    if not spec.agents:
        assert not text.startswith("{")  # version 1 keeps its key=value text
        return
    again = load_perturbation(text)
    assert again == spec
    assert again.canonical() == text
    assert text.isascii() and text.startswith('{"') and "\n" not in text
    assert shlex.split(shlex.quote(text)) == [text]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('{"agents": {"car": {"pose_offset": 1}}}', "unknown fault 'pose_offset'; the per-agent"),
        ('{"agents": {"car": {"pose_offset_x": NaN}}}', "pose_offset_x must be a finite number"),
        ('{"agents": {"car": {"pose_offset_yaw": Infinity}}}', "must be a finite number"),
        ('{"agents": {"car": {"pose_offset_x": "0.5"}}}', "pose_offset_x must be a number"),
        ('{"agents": {"car": {"pose_offset_z": true}}}', "pose_offset_z must be a number"),
        ('{"agents": {"car": {"time_offset_ms": -1}}}', "time_offset_ms must be >= 0"),
        ('{"agents": {"car": {"sensor_dropout": {"lidar": 1.5}}}}', r"must be >= 0.0 <= 1.0"),
        ('{"agents": {"car": {"sensor_dropout": 0.5}}}', "sensor_dropout must be a JSON object"),
        ('{"agents": ["car"]}', "agents must be a JSON object"),
        ('{"agents": {"car": 1}}', r"agents\['car'\] must be a JSON object"),
        ('{"agents": {"": {"pose_offset_x": 1}}}', "not a non-empty string"),
        (
            '{"agents": {"car": {"lidar_calibration": {"lidar": {"shift": {}}}}}}',
            "unknown key 'shift'; use offset and drift_per_s",
        ),
        (
            '{"agents": {"car": {"lidar_calibration": {"lidar": {"offset": {"heading": 1}}}}}}',
            "unknown key 'heading'; use x, y, z",
        ),
        (
            '{"agents": {"car": {"lidar_calibration": {"lidar": {"offset": {"x": NaN}}}}}}',
            "offset x must be a finite number",
        ),
        ('{"format": "something-else", "seed": 1}', "format must be 'coperceive-fault-spec'"),
        ('{"format_version": 3, "seed": 1}', "newer than this coperceive reads"),
        ('{"format_version": 1, "seed": 1}', "a version 1 spec has no format_version key"),
        ('{"format_version": "2", "seed": 1}', "format_version must be the integer 2"),
        (
            '{"agents": {"car": {"pose_offset_x": 1}, "car": {"pose_offset_y": 2}}}',
            "has the key 'car' twice in one object; keep one of them",
        ),
        (
            '{"agents": {"car": {"sensor_dropout": {"lidar": 0.5, "lidar": 1}}}}',
            "has the key 'lidar' twice in one object",
        ),
        (
            '{"agents": {"car": {"lidar_calibration": {"lidar": {"offset": {"x": 1, "x": 2}}}}}}',
            "has the key 'x' twice in one object",
        ),
        ('{"agents": {}, "agents": {"car": {"pose_offset_x": 1}}}', "the key 'agents' twice"),
        ('{"seed": 1, "seed": 2}', "has the key 'seed' twice in one object"),
        ("pose_offset_x=1,seed=2", "'pose_offset_x' is a per-agent fault; write the spec as"),
        ("agents=car", "'agents' is a per-agent fault"),
    ],
)
def test_a_malformed_version_2_spec_is_refused_with_the_field_named(
    text: str, message: str
) -> None:
    with pytest.raises(PerturbationError, match=message):
        load_perturbation(text)


def test_repeated_ids_are_refused() -> None:
    block = AgentFaults(pose_offset_x=1.0)
    with pytest.raises(PerturbationError, match="agents names 'car' twice"):
        PerturbationSpec(agents=(("car", block), ("car", block)))
    with pytest.raises(PerturbationError, match="sensor_dropout names sensor 'lidar' twice"):
        AgentFaults(sensor_dropout=(("lidar", 0.5), ("lidar", 1.0)))
    short: Any = (1.0, 2.0, 3.0)
    with pytest.raises(PerturbationError, match="needs six values"):
        LidarCalibration(offset=short)


# --- the schema ---------------------------------------------------------------------------


def test_recorded_objects_of_both_versions_match_the_schema() -> None:
    validate_schema(PerturbationSpec().to_json(), SCHEMA)
    validate_schema(PerturbationSpec.parse("latency_ms=50,max_agents=2,seed=9").to_json(), SCHEMA)
    validate_schema(FULL_JSON, SCHEMA)
    assert "format" not in PerturbationSpec().to_json()


def _without(document: dict[str, object], key: str) -> dict[str, object]:
    return {name: value for name, value in document.items() if name != key}


def _car(block: dict[str, object]) -> dict[str, object]:
    return {**FULL_JSON, "agents": {"car": block}}


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (_without(FULL_JSON, "format_version"), "format needs format_version"),
        (_without(FULL_JSON, "format"), "format_version needs format"),
        (_without(FULL_JSON, "agents"), "format needs agents"),
        (_without(FULL_JSON, "seed"), "missing seed"),
        ({**FULL_JSON, "format_version": 3}, r"\$\.format_version: expected 2"),
        ({**FULL_JSON, "format": "other"}, r"\$\.format: expected"),
        ({**FULL_JSON, "jitter": 1}, "unexpected jitter"),
        ({**FULL_JSON, "packet_loss": 2}, r"\$\.packet_loss: 2.0 is above 1"),
        ({**FULL_JSON, "seed": -1}, r"\$\.seed: -1.0 is below 0"),
        ({**FULL_JSON, "agents": {}}, r"\$\.agents: fewer than 1 properties"),
        (_car({}), r"\$\.agents\.car: fewer than 1 properties"),
        (_car({"pose_offset": 1.0}), r"\$\.agents\.car: unexpected pose_offset"),
        (_car({"pose_offset_x": "1"}), r"\$\.agents\.car\.pose_offset_x: expected number"),
        (_car({"time_offset_ms": -5.0}), "time_offset_ms: -5.0 is below 0"),
        (_car({"sensor_dropout": {"lidar": 1.5}}), r"sensor_dropout\.lidar: 1.5 is above 1"),
        (_car({"sensor_dropout": {}}), "sensor_dropout: fewer than 1 properties"),
        (_car({"lidar_calibration": {"lidar": {"shift": {"x": 1.0}}}}), "unexpected shift"),
        (
            _car({"lidar_calibration": {"lidar": {"offset": {"heading": 1.0}}}}),
            "offset: unexpected heading",
        ),
        (_car({"lidar_calibration": {"lidar": {"offset": {}}}}), "offset: fewer than 1"),
    ],
)
def test_the_schema_refuses_a_bad_object(document: dict[str, object], message: str) -> None:
    with pytest.raises(SchemaError, match=message):
        validate_schema(document, SCHEMA)


def test_the_schema_checker_knows_dependent_required_and_min_properties() -> None:
    schema: dict[str, object] = {
        "type": "object",
        "minProperties": 2,
        "dependentRequired": {"a": ["b"]},
    }
    validate_schema({"a": 1, "b": 2}, schema)
    validate_schema({"b": 1, "c": 2}, schema)
    with pytest.raises(SchemaError, match=r"\$: a needs b"):
        validate_schema({"a": 1, "c": 2}, schema)
    with pytest.raises(SchemaError, match=r"\$: fewer than 2 properties"):
        validate_schema({"b": 1}, schema)


# --- fixed pose offsets -----------------------------------------------------------------


def test_a_pose_offset_moves_a_known_point_by_the_stated_world_vector(tmp_path: Path) -> None:
    scene = _scene()
    stored = scene.agent("car").poses[0].world_from_body  # at (10, 5, 0.5), heading world +y
    spec = _spec(AgentFaults(pose_offset_x=1.0, pose_offset_z=-0.25))
    sent = _decision(scene, 0, spec).pose
    assert sent is not None
    assert (sent.tx, sent.ty, sent.tz) == (11.0, 5.0, 0.25)
    assert (sent.qw, sent.qx, sent.qy, sent.qz) == (stored.qw, stored.qx, stored.qy, stored.qz)
    ahead = (2.0, 0.0, 0.0)  # 2 m in front of the car, in its body frame
    assert stored.apply(ahead) == pytest.approx((10.0, 7.0, 0.5), abs=1e-12)
    # World axes: the point moves by (1, 0, -0.25). Along the car's own x it would be (10, 8, 0.5).
    assert sent.apply(ahead) == pytest.approx((11.0, 7.0, 0.25), abs=1e-12)
    clean = decide(scene, 0, PerturbationSpec(), "ego")
    for before, after in zip(clean, decide(scene, 0, spec, "ego"), strict=True):
        assert after.agent_id == before.agent_id
        if before.agent_id != "car":
            assert after == before
    # The frame a model run sends carries that pose, and every other pose as stored.
    clean_frame, _sweeps, _files = _frame(tmp_path, None, frame_id=1, time_us=0)
    frame, _sweeps, _files = _frame(tmp_path, spec, frame_id=2, time_us=0)
    car = frame.poses["car"]
    assert (car["tx"], car["ty"], car["tz"]) == (11.0, 5.0, 0.25)
    rotation = (stored.qw, stored.qx, stored.qy, stored.qz)
    assert (car["qw"], car["qx"], car["qy"], car["qz"]) == rotation
    assert sorted(frame.poses) == ["car", "ego", "mast", "tilted"]
    for agent_id in ("ego", "mast", "tilted"):
        assert frame.poses[agent_id] == clean_frame.poses[agent_id]


def test_a_yaw_offset_is_degrees_about_world_z_on_the_left_of_the_rotation(
    tmp_path: Path,
) -> None:
    scene = _scene()
    stored = scene.agent("tilted").poses[0].world_from_body  # Rz(30) Ry(5) Rx(3) at (1, 2, 3)
    spec = _spec(AgentFaults(pose_offset_yaw=10.0), "tilted")
    sent = _decision(scene, 0, spec, "tilted").pose
    assert sent is not None
    assert (sent.tx, sent.ty, sent.tz) == (1.0, 2.0, 3.0)  # the agent turns in place
    # Rz(10) Rz(30) Ry(5) Rx(3) is the pose with yaw 40 and the same pitch and roll.
    assert _quat(sent) == pytest.approx(_quat(SE3.from_rpy_deg(3.0, 5.0, 40.0)), abs=1e-12)
    # The other order, R Rz(10), turns about the agent's own tilted z axis: a different pose.
    own_axis = stored.compose(SE3.from_rpy_deg(0.0, 0.0, 10.0))
    assert _quat(sent) != pytest.approx(_quat(own_axis), abs=1e-4)
    # Sign and unit: +90 turns body +x onto world +y (counter-clockwise seen from +z).
    turned = _decision(scene, 0, _spec(AgentFaults(pose_offset_yaw=90.0), "mast"), "mast").pose
    assert turned is not None
    heading = turned.translation(0.0, 0.0, 0.0).apply((1.0, 0.0, 0.0))
    assert heading == pytest.approx((0.0, 1.0, 0.0), abs=1e-12)
    assert (turned.tx, turned.ty, turned.tz) == (40.0, -6.0, 3.0)
    # The frame a model run sends carries exactly that turned pose (yaw 40, pitch 5, roll 3).
    frame, _sweeps, _files = _frame(tmp_path, spec, frame_id=1, time_us=0)
    assert dict(frame.poses["tilted"]) == {
        "qw": sent.qw,
        "qx": sent.qx,
        "qy": sent.qy,
        "qz": sent.qz,
        "tx": 1.0,
        "ty": 2.0,
        "tz": 3.0,
    }


def test_noise_and_offsets_add_up_on_the_same_pose() -> None:
    scene = _scene()
    noisy = PerturbationSpec(seed=4, pose_noise_xy=0.5, pose_noise_yaw=2.0)
    both = replace(noisy, agents=(("car", AgentFaults(pose_offset_y=2.0, pose_offset_yaw=15.0)),))
    before = _decision(scene, 100_000, noisy).pose
    after = _decision(scene, 100_000, both).pose
    assert before is not None and after is not None
    assert (after.tx, after.ty, after.tz) == (before.tx, before.ty + 2.0, before.tz)
    turned = SE3.from_rpy_deg(0.0, 0.0, 15.0).compose(before.translation(0.0, 0.0, 0.0))
    assert _quat(after) == pytest.approx(_quat(turned), abs=1e-15)


# --- time offset ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "offset_ms", "latency_frames", "latency_ms", "expected"),
    [
        (300_000, 150.0, None, None, 100_000),  # latest sample at or before 150 ms
        (300_000, 100.0, None, None, 200_000),
        (300_000, 50.0, None, None, 200_000),  # latest sample at or before 250 ms
        (300_000, 150.0, 1, None, 100_000),  # latency gives 200 ms, the offset is earlier
        (300_000, 50.0, 2, None, 100_000),  # latency gives 100 ms and is earlier
        (300_000, 150.0, None, 250.0, 0),
        (100_000, 150.0, None, None, None),  # nothing at or before -50 ms: absent
        (200_000, 0.0004, None, None, 200_000),  # rounds to 0 microseconds
        (200_000, 0.0006, None, None, 100_000),  # rounds to 1 microsecond
    ],
)
def test_a_time_offset_selects_the_stated_sample(
    tmp_path: Path,
    query: int,
    offset_ms: float,
    latency_frames: int | None,
    latency_ms: float | None,
    expected: int | None,
) -> None:
    scene = _scene()
    spec = PerturbationSpec(
        latency_frames=latency_frames,
        latency_ms=latency_ms,
        agents=(("car", AgentFaults(time_offset_ms=offset_ms)),),
    )
    decision = _decision(scene, query, spec)
    sample = perturb_sample(scene, scene.at(query, tolerance=0), spec, ego_agent_id="ego")
    assert sample.agent("ego").time_us == query
    # The frame a model run sends: the ego at the query time, never delayed.
    frame, sweeps, _files = _frame(tmp_path, spec, frame_id=1, time_us=query)
    assert frame.poses["ego"]["tx"] == query / 100_000
    assert [row[3] for row in _rows(sweeps[("ego", "lidar")])] == [float(TIMES.index(query))] * 3
    if expected is None:
        assert (decision.present, decision.message, decision.pose) == (False, False, None)
        assert "car" not in [row.agent_id for row in sample.agents]
        assert "car" not in frame.poses and frame.images == ()
        assert [key for key in sweeps if key[0] == "car"] == []
        return
    assert decision.source_time_us == expected and decision.pose is not None
    assert decision.pose == scene.agent("car").poses[TIMES.index(expected)].world_from_body
    assert decision.pose.tx == 10.0 + expected / 100_000
    car = sample.agent("car")
    # The pose and the sensor data come from the same sample.
    assert car.time_us == expected and car.dt_us == expected - query
    assert sorted(cloud.sensor_id for cloud in car.point_clouds) == ["lidar", "lidar_rear"]
    for cloud in car.point_clouds:
        assert cloud.time_us == expected
        assert [row[3] for row in _rows(cloud.xyz_i_f32)] == [float(TIMES.index(expected))] * 3
    assert [image.time_us for image in car.images] == [expected]
    # In the built frame too: the pose, both sweeps and the image of the selected sample.
    assert frame.poses["car"]["tx"] == 10.0 + expected / 100_000
    for sensor_id in ("lidar", "lidar_rear"):
        written = _rows(sweeps[("car", sensor_id)])
        assert [row[3] for row in written] == [float(TIMES.index(expected))] * 3
    assert [Path(image.path).name for image in frame.images] == [f"{expected:07d}.png"]


# --- sensor dropout -------------------------------------------------------------------


def _model(modalities: tuple[str, ...], raw: tuple[Template, ...] = ()) -> ModelSpec:
    return ModelSpec(
        key="toy",
        description=None,
        checkpoint_md5=None,
        inputs=Inputs(
            modalities=modalities,
            agents=None,
            sensors=("*",),
            frames="single",
            raw=raw,
            raw_agent_roots={},
            raw_clock=None,
            other_runs=False,
        ),
        outputs=Outputs(
            categories=("car",),
            score_note="constant",
            sources=(("single", "own"),),
            agent="request",
            artifacts=(),
            deterministic=True,
        ),
        resources=Resources(
            gpu=False,
            memory_gb=1,
            seconds_per_sample=1.0,
            staging_seconds=0.0,
            conversion_seconds=0.0,
            frame_timeout_s=1.0,
            run_timeout_s=None,
            grace_s=1.0,
            slurm_constraint=None,
            max_inflight=1,
        ),
        depends_on=(),
        options={},
    )


def _frame(
    tmp_path: Path,
    spec: PerturbationSpec | None,
    *,
    frame_id: int,
    time_us: int = 200_000,
    raw: bool = False,
) -> tuple[Frame, dict[tuple[str, str], bytes], list[str]]:
    """One built frame, its sweeps by (agent, sensor) and the relative files it referenced."""
    scene = _scene()
    scene_dir = tmp_path / "scene"
    raw_root = tmp_path / "raw"
    for image in scene.images:
        (scene_dir / image.path).parent.mkdir(parents=True, exist_ok=True)
        (scene_dir / image.path).write_bytes(b"synthetic")
    for sensor in scene.sensors:
        target = raw_root / sensor.agent_id / sensor.sensor_id / f"{time_us}.raw"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"synthetic")
    templates = (Template("{agent}/{sensor}/{time_us:d}.raw", frozenset({"time_us"})),)
    frame, files = build_frame(
        scene,
        scene_dir,
        _model(("lidar", "camera"), templates if raw else ()),
        frame_id=frame_id,
        time_us=time_us,
        agent_ids=("ego", "car", "tilted", "mast"),
        work_dir=tmp_path / "work",
        media_roots=(),
        raw_root=raw_root if raw else None,
        perturbation=spec,
        ego_agent_id="ego",
    )
    sweeps = {(p.agent_id, p.sensor_id): Path(p.path).read_bytes() for p in frame.points}
    return frame, sweeps, [item.relative for item in files]


def test_sensor_dropout_removes_exactly_that_sensor_of_that_agent(tmp_path: Path) -> None:
    clean, clean_sweeps, clean_files = _frame(tmp_path, None, frame_id=1, raw=True)
    spec = _spec(AgentFaults(sensor_dropout=(("lidar", 1.0),)))
    frame, sweeps, files = _frame(tmp_path, spec, frame_id=2, raw=True)
    assert sorted(clean_sweeps) == [
        ("car", "lidar"),
        ("car", "lidar_rear"),
        ("ego", "lidar"),
        ("mast", "lidar"),
    ]
    assert sorted(sweeps) == [("car", "lidar_rear"), ("ego", "lidar"), ("mast", "lidar")]
    for key, data in sweeps.items():
        assert data == clean_sweeps[key]
    assert frame.poses == clean.poses  # the car's pose is still sent
    assert [(i.agent_id, i.sensor_id) for i in frame.images] == [("car", "cam")]
    assert [i.path for i in frame.images] == [i.path for i in clean.images]
    # The raw file of the dropped sensor is not referenced either; every other one still is.
    assert "car/lidar/200000.raw" in clean_files
    assert sorted(set(clean_files) - set(files)) == ["car/lidar/200000.raw"]
    # A camera is dropped the same way, and the sweeps stay.
    no_camera = _spec(AgentFaults(sensor_dropout=(("cam", 1.0),)))
    frame, sweeps, _files = _frame(tmp_path, no_camera, frame_id=3)
    assert frame.images == () and sweeps == clean_sweeps


def test_sensor_dropout_draws_from_its_own_stream_and_follows_the_seed() -> None:
    scene = _scene()

    def pattern(spec: PerturbationSpec, sensor_id: str = "lidar") -> list[bool]:
        return [_decision(scene, t, spec).dropped(sensor_id) for t in TIMES]

    half = AgentFaults(sensor_dropout=(("lidar", 0.5),))
    patterns = [pattern(_spec(half, seed=seed)) for seed in range(32)]
    for seed in range(32):
        expected = [_dropout_stream(seed, t, "car", "lidar").random() < 0.5 for t in TIMES]
        assert patterns[seed] == expected
        assert pattern(_spec(half, seed=seed)) == expected  # the same seed, the same result
    assert len({tuple(p) for p in patterns}) > 1  # another seed, another result
    assert any(True in p for p in patterns) and any(False in p for p in patterns)
    # More faults, sensors and agents in the spec do not move this sensor's draws.
    crowded = AgentFaults(
        pose_offset_x=1.0,
        time_offset_ms=100.0,
        sensor_dropout=(("lidar", 0.5), ("lidar_rear", 0.5), ("cam", 0.5)),
        lidar_calibration=(("lidar", _calibration((0.5,))),),
    )
    for seed in range(32):
        spec = PerturbationSpec(
            seed=seed,
            packet_loss=0.0,
            pose_noise_xy=0.3,
            agents=(
                ("car", crowded),
                ("mast", AgentFaults(sensor_dropout=(("lidar", 0.5),))),
            ),
        )
        # The car has no earlier sample at the first time, so it is absent there.
        assert pattern(spec)[1:] == patterns[seed][1:]
    # The two sensors of one agent do not share a stream.
    rear = [pattern(_spec(crowded, seed=seed), "lidar_rear") for seed in range(32)]
    assert rear != [pattern(_spec(crowded, seed=seed)) for seed in range(32)]


# Sensor dropout 0.5 of ``car``'s ``lidar`` in scene ``faults``: seeds 0 to 7, the four
# sample times per seed, "x" where the sweep is left out. Recorded from a test run. Every
# recorded version 2 run with sensor dropout depends on these draws.
DROPOUT_GOLDEN = "xxxx .xx. ...x ..xx .xx. xx.x .x.. .x.."


def test_the_sensor_dropout_stream_is_the_documented_one() -> None:
    """A change of the derivation (separators, order, escapes, digest size) fails here."""
    ours = fault_rng(7, "faults", 300_000, "sensor_dropout", "car", "lidar")
    documented = _stream(b'[7,"faults",300000,"sensor_dropout","car","lidar"]')
    assert [ours.random() for _ in range(4)] == [documented.random() for _ in range(4)]
    # Ids are JSON strings in that array: a quote and a backslash take a backslash, and a
    # character outside ASCII is written as a \uXXXX escape (lower-case hexadecimal).
    ours = fault_rng(0, "sc\u00e8ne", 0, "sensor_dropout", "caf\u00e9", 'a"b\\c')
    documented = _stream(b'[0,"sc\\u00e8ne",0,"sensor_dropout","caf\\u00e9","a\\"b\\\\c"]')
    assert ours.random() == documented.random()
    # Another agent or another sensor is another stream.
    first = _stream(b'[7,"faults",300000,"sensor_dropout","car","lidar"]').random()
    assert fault_rng(7, "faults", 300_000, "sensor_dropout", "car", "lidar_rear").random() != first
    assert fault_rng(7, "faults", 300_000, "sensor_dropout", "mast", "lidar").random() != first
    scene = _scene()
    half = AgentFaults(sensor_dropout=(("lidar", 0.5),))

    def row(seed: int) -> str:
        spec = _spec(half, seed=seed)
        return "".join("x" if _decision(scene, t, spec).dropped("lidar") else "." for t in TIMES)

    assert " ".join(row(seed) for seed in range(8)) == DROPOUT_GOLDEN


def test_version_1_draws_do_not_change_when_per_agent_faults_are_added() -> None:
    scene = _scene()
    base = PerturbationSpec(
        seed=5, packet_loss=0.4, pose_noise_xy=0.5, pose_noise_yaw=2.0, agent_dropout=0.3
    )
    sensor_only = replace(
        base,
        agents=(
            (
                "car",
                AgentFaults(
                    sensor_dropout=(("lidar", 0.5),),
                    lidar_calibration=(("lidar_rear", _calibration((0.5,))),),
                ),
            ),
        ),
    )
    delayed = replace(base, agents=(("car", AgentFaults(time_offset_ms=150.0)),))
    for seed in range(24):
        for time_us in TIMES:
            v1 = decide(scene, time_us, replace(base, seed=seed), "ego")
            v2 = decide(scene, time_us, replace(sensor_only, seed=seed), "ego")
            late = decide(scene, time_us, replace(delayed, seed=seed), "ego")
            for before, after, shifted in zip(v1, v2, late, strict=True):
                same = (before.present, before.message, before.source_time_us, before.pose)
                assert (after.present, after.message, after.source_time_us, after.pose) == same
                if before.agent_id != "car":
                    # The car's time offset removes it or moves its sample; the agents after
                    # it in scene order still get the draws they had.
                    assert shifted == before
                elif shifted.pose is not None and before.pose is not None:
                    # The car keeps its own noise draws on the earlier pose (x differs by the
                    # distance driven between the two samples, y not at all).
                    assert shifted.source_time_us is not None
                    assert before.source_time_us is not None
                    driven = (before.source_time_us - shifted.source_time_us) / 100_000
                    assert shifted.pose.tx == pytest.approx(before.pose.tx - driven, abs=1e-12)
                    assert shifted.pose.ty == before.pose.ty
                    assert _quat(shifted.pose) == _quat(before.pose)


# --- LiDAR calibration offset and drift -----------------------------------------------


def test_a_calibration_offset_displaces_the_sweep_in_the_body_frame() -> None:
    scene = _scene()
    stored = _rows(_cloud("car", "lidar", 0).xyz_i_f32)
    assert stored[0] == (8.0, -2.0, 0.25, 0.0)
    # The LiDAR is 1.5 m up, so (8, -2, 0.25) is at body (8, -2, 1.75); +0.5 m body x.
    forward = _spec(AgentFaults(lidar_calibration=(("lidar", _calibration((0.5,))),)))
    assert _rows(_sent_sweep(scene, 0, forward, "lidar")) == [
        (8.5, -2.0, 0.25, 0.0),
        (0.5, 1.0, 0.0, 0.0),
        (1.5, 0.0, 0.0, 0.0),
    ]
    # +90 degrees yaw about body z: (x, y) becomes (-y, x); z and the mount height are kept.
    yaw = _spec(AgentFaults(lidar_calibration=(("lidar", _calibration((0, 0, 0, 0, 0, 90))),)))
    turned = _rows(_sent_sweep(scene, 0, yaw, "lidar"))
    assert turned[0] == pytest.approx((2.0, 8.0, 0.25, 0.0), abs=1e-6)
    assert turned[2] == pytest.approx((0.0, 1.0, 0.0, 0.0), abs=1e-6)
    # Only that sensor of that agent is rewritten.
    assert _sent_sweep(scene, 0, yaw, "lidar_rear") == _cloud("car", "lidar_rear", 0).xyz_i_f32
    sample = perturb_sample(scene, scene.at(0, tolerance=0), yaw, ego_agent_id="ego")
    for agent_id in ("ego", "mast"):
        for cloud in sample.agent(agent_id).point_clouds:
            assert cloud.xyz_i_f32 == _cloud(agent_id, "lidar", 0).xyz_i_f32
    # The scene's own sweep is not modified.
    assert scene.point_clouds[0].xyz_i_f32 == _cloud("ego", "lidar", 0).xyz_i_f32


def test_calibration_rotations_are_roll_then_pitch_then_yaw() -> None:
    point = struct.pack("<4f", 0.0, 1.0, 0.0, 7.0)
    both = calibration_transform(SE3.identity(), (0.0, 0.0, 0.0, 90.0, 0.0, 90.0))
    # Roll first: (0, 1, 0) -> (0, 0, 1), and yaw keeps z. Yaw first would give (-1, 0, 0).
    rolled = _rows(transform_sweep(point, both))[0]
    assert rolled == pytest.approx((0.0, 0.0, 1.0, 7.0), abs=1e-6)
    pitch = calibration_transform(SE3.identity(), (0.0, 0.0, 0.0, 0.0, 90.0, 0.0))
    # Ry(+90) tips +x toward -z (the geometry conventions page).
    ahead = struct.pack("<4f", 1.0, 0.0, 0.0, 7.0)
    tipped = _rows(transform_sweep(ahead, pitch))[0]
    assert tipped == pytest.approx((0.0, 0.0, -1.0, 7.0), abs=1e-6)
    # Translation is applied after the rotations, in body axes.
    moved = calibration_transform(SE3.identity(), (1.0, 2.0, 3.0, 0.0, 0.0, 90.0))
    shifted = _rows(transform_sweep(ahead, moved))[0]
    assert shifted == pytest.approx((1.0, 3.0, 3.0, 7.0), abs=1e-6)
    assert transform_sweep(b"", moved) == b""


def test_a_calibration_fault_on_a_rotated_mount_matches_its_definition() -> None:
    """``p' = inv(E) D E p`` for a LiDAR that looks backwards, point by point."""
    scene = _scene()
    values = (0.3, -0.2, 0.1, 2.0, -3.0, 25.0)
    spec = _spec(AgentFaults(lidar_calibration=(("lidar_rear", _calibration(values)),)))
    sent = _rows(_sent_sweep(scene, 100_000, spec, "lidar_rear"))
    displacement = SE3.from_rpy_deg(2.0, -3.0, 25.0).translation(0.3, -0.2, 0.1)
    for (x, y, z), row in zip(POINTS, sent, strict=True):
        body = displacement.apply(E_REAR.apply((x, y, z)))
        expected = E_REAR.inverse().apply(body)
        assert row[:3] == pytest.approx(expected, abs=1e-5)
        assert row[3] == 1.0  # intensity is copied
    # The arithmetic is pinned: 64-bit matrix form, summed left to right, one rounding.
    transform = calibration_transform(E_REAR, values)
    turn = transform.translation(0.0, 0.0, 0.0)
    c0 = turn.apply((1.0, 0.0, 0.0))
    c1 = turn.apply((0.0, 1.0, 0.0))
    c2 = turn.apply((0.0, 0.0, 1.0))
    shift = (transform.tx, transform.ty, transform.tz)
    exact: list[float] = []
    for x, y, z in POINTS:
        exact.extend(c0[k] * x + c1[k] * y + c2[k] * z + shift[k] for k in range(3))
        exact.append(1.0)
    assert _sent_sweep(scene, 100_000, spec, "lidar_rear") == struct.pack("<12f", *exact)


def test_calibration_drift_is_linear_in_the_time_since_the_first_pose(tmp_path: Path) -> None:
    scene = _scene()
    error = _calibration((0.5,), (1.0, 0.0, 0.0, 0.0, 0.0, 10.0))
    spec = _spec(AgentFaults(lidar_calibration=(("lidar", error),)))
    assert _decision(scene, 0, spec).calibration("lidar") == (0.5, 0.0, 0.0, 0.0, 0.0, 0.0)
    # 200 ms after the car's first pose: x = 0.5 + 1.0 * 0.2 m, yaw = 10 * 0.2 degrees.
    assert _decision(scene, 200_000, spec).calibration("lidar") == (0.7, 0.0, 0.0, 0.0, 0.0, 2.0)
    assert _rows(_sent_sweep(scene, 0, spec, "lidar"))[0] == (8.5, -2.0, 0.25, 0.0)
    cos, sin = math.cos(math.radians(2.0)), math.sin(math.radians(2.0))
    # Body (8, -2, 1.75) turned by 2 degrees about z, then moved 0.7 m along x.
    expected = (8.0 * cos + 2.0 * sin + 0.7, 8.0 * sin - 2.0 * cos, 0.25, 2.0)
    drifted = _rows(_sent_sweep(scene, 200_000, spec, "lidar"))[0]
    assert drifted == pytest.approx(expected, abs=1e-6)
    # A delayed sweep carries the calibration of its own capture time, not of the query.
    late = replace(spec, agents=(("car", replace(spec.agents[0][1], time_offset_ms=100.0)),))
    assert _decision(scene, 300_000, late).source_time_us == 200_000
    assert _decision(scene, 300_000, late).calibration("lidar") == (0.7, 0.0, 0.0, 0.0, 0.0, 2.0)
    assert _sent_sweep(scene, 300_000, late, "lidar") == _sent_sweep(scene, 200_000, spec, "lidar")
    # The frame the parent builds carries the same rewritten sweep; the others are untouched.
    _clean, clean_sweeps, _files = _frame(tmp_path, None, frame_id=1)
    _built, sweeps, _files = _frame(tmp_path, spec, frame_id=2)
    assert sweeps[("car", "lidar")] == _sent_sweep(scene, 200_000, spec, "lidar")
    assert sweeps[("car", "lidar")] != clean_sweeps[("car", "lidar")]
    for key in (("car", "lidar_rear"), ("ego", "lidar"), ("mast", "lidar")):
        assert sweeps[key] == clean_sweeps[key]


# --- rules, records, determinism --------------------------------------------------------


@pytest.mark.parametrize(
    ("agent_id", "faults", "message"),
    [
        ("ego", AgentFaults(pose_offset_x=1.0), "agent 'ego' is the ego of scene 'faults'"),
        (
            "truck",
            AgentFaults(pose_offset_x=1.0),
            "names agent 'truck', but scene 'faults' has the agents ego, car, tilted, mast",
        ),
        (
            "car",
            AgentFaults(sensor_dropout=(("radar", 0.5),)),
            "sensor 'radar' of agent 'car'.*has the sensors cam, lidar, lidar_rear",
        ),
        (
            "tilted",
            AgentFaults(sensor_dropout=(("lidar", 0.5),)),
            r"sensor 'lidar' of agent 'tilted'.*has the sensors \(none\)",
        ),
        (
            "car",
            AgentFaults(lidar_calibration=(("cam", _calibration((0.5,))),)),
            "sensor 'cam' of agent 'car', which is a camera; calibration faults are for LiDAR",
        ),
    ],
)
def test_a_block_the_scene_cannot_honour_is_refused(
    tmp_path: Path, agent_id: str, faults: AgentFaults, message: str
) -> None:
    scene = _scene()
    spec = _spec(faults, agent_id)
    with pytest.raises(PerturbationError, match=message):
        decide(scene, 0, spec, "ego")
    with pytest.raises(PerturbationError, match=message):
        export_perturbed_inputs(scene, spec, tmp_path / "out", ego_agent_id="ego")
    assert not (tmp_path / "out").exists()
    with pytest.raises(PerturbationError, match=message):
        _frame(tmp_path, spec, frame_id=1)


def test_the_exported_inputs_are_version_2_and_deterministic(tmp_path: Path) -> None:
    scene = _scene()
    before = scene.annotations
    spec = replace(FULL, latency_frames=None)
    export_perturbed_inputs(scene, spec, tmp_path / "a", ego_agent_id="ego")
    export_perturbed_inputs(scene, spec, tmp_path / "b", ego_agent_id="ego")
    for name in ("perturbation.json", "frames.json"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()
    stored = json.loads((tmp_path / "a" / "perturbation.json").read_text(encoding="utf-8"))
    assert stored == spec.to_json() and stored["format_version"] == 2
    assert PerturbationSpec.from_json(stored) == spec
    document = json.loads((tmp_path / "a" / "frames.json").read_text(encoding="utf-8"))
    assert document["format"] == "coperceive-perturbed-inputs"
    assert document["format_version"] == 2
    assert document["perturbation"] == spec.to_json()
    validate_schema(document["perturbation"], SCHEMA)
    last = {entry["agent_id"]: entry for entry in document["frames"][3]["agents"]}
    assert "sensor_faults" not in last["ego"] and "sensor_faults" not in last["mast"]
    assert last["car"]["source_time_us"] == 100_000  # 300 ms - 150 ms
    dropped = _dropout_stream(7, 300_000, "car", "lidar").random() < 0.5
    values = {"x": 0.5 + 1.0 * 0.1, "y": 0.0, "z": 0.0, "roll": 0.0, "pitch": 0.0, "yaw": 1.0}
    fault: dict[str, object] = {"sensor_id": "lidar", "dropped": dropped}
    if not dropped:
        fault["lidar_calibration"] = values
    assert last["car"]["sensor_faults"] == [fault]
    first = {entry["agent_id"]: entry for entry in document["frames"][0]["agents"]}
    assert first["car"] == {
        "agent_id": "car",
        "present": False,
        "message": False,
        "source_time_us": None,
        "pose": None,
    }
    # Ground truth is copied, never perturbed.
    assert scene.annotations is before
    assert document["ground_truth"][0]["center"] == [1.0, 0.0, 0.0]
    # Another seed changes the draws.
    export_perturbed_inputs(scene, replace(spec, seed=8), tmp_path / "c", ego_agent_id="ego")
    other = (tmp_path / "c" / "frames.json").read_bytes()
    assert other != (tmp_path / "a" / "frames.json").read_bytes()


# --- through the commands ---------------------------------------------------------------


def test_a_model_run_records_the_version_2_spec(tmp_path: Path) -> None:
    scene = replace(cooperative_scene(), scene_id="coop")
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / "coop")
    spec = _spec(AgentFaults(pose_offset_x=0.5), "uav", seed=7)
    manifest = load_manifest(FAKE)
    report = run_batch(
        manifest,
        scenes,
        tmp_path / "out",
        "r1",
        RunOptions(perturbation=spec, cache=False),
        created_utc="2026-11-02T00:00:00Z",
        parent_env={"PATH": "/usr/bin", "HOME": str(tmp_path)},
    )
    assert report.status == "complete"
    meta = read_run_meta(tmp_path / "out", "r1")
    assert meta.provenance is not None
    assert meta.provenance["perturbation"] == spec.to_json()
    run_dir = tmp_path / "out" / "r1"
    stored = json.loads((run_dir / "perturbation.json").read_text(encoding="utf-8"))
    assert stored == spec.to_json() and stored["format_version"] == 2
    text = (run_dir / "perturbed" / "coop" / "frames.json").read_text(encoding="utf-8")
    document = json.loads(text)
    assert document["format_version"] == 2 and document["ego_agent_id"] == "vehicle"
    at_100_ms = {entry["agent_id"]: entry for entry in document["frames"][1]["agents"]}
    assert at_100_ms["uav"]["pose"]["tx"] == 10.5  # stored at (10, 5, 25), +0.5 m on world x
    assert at_100_ms["vehicle"]["pose"]["tx"] == 10.0
    # The generated job script passes the canonical text as one quoted argument.
    plan = plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=scenes,
        scenes={"coop": read_scene(scenes / "coop")},
        run_id="r1",
        out_root=tmp_path / "out",
        options=RunOptions(perturbation=spec),
        python=Path("/opt/venv/bin/python"),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="cpu",
        scratch_template="/scratch/$USER/$SLURM_JOB_ID",
    )
    assert "--perturb" in plan.script
    assert shlex.quote(spec.canonical()) in plan.script


def _two_scenes(tmp_path: Path) -> Path:
    """A scenes root with ``coop`` (which has the agent ``uav``) and ``faults`` (which has not)."""
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    write_scene(_scene(), scenes / "faults")
    return scenes


NO_UAV = "names agent 'uav', but scene 'faults' has the agents ego, car, tilted, mast"


def test_a_model_run_refuses_a_bad_agent_before_any_scene_runs(tmp_path: Path) -> None:
    scenes = _two_scenes(tmp_path)
    spec = _spec(AgentFaults(pose_offset_x=0.5), "uav", seed=7)
    manifest = load_manifest(FAKE)
    out = tmp_path / "out"
    env = {"PATH": "/usr/bin", "HOME": str(tmp_path)}
    with pytest.raises(PerturbationError, match=NO_UAV):
        run_batch(
            manifest,
            scenes,
            out,
            "r1",
            RunOptions(perturbation=spec, cache=False),
            created_utc="2026-11-02T00:00:00Z",
            parent_env=env,
        )
    # ``coop`` comes first and has the agent, but nothing ran and nothing was written for it.
    assert not (out / "r1").exists() and not (out / ".work").exists()
    on_ego = _spec(AgentFaults(pose_offset_x=0.5), "vehicle")
    with pytest.raises(PerturbationError, match="agent 'vehicle' is the ego of scene 'coop'"):
        run_batch(
            manifest,
            scenes,
            out,
            "r1",
            RunOptions(perturbation=on_ego, cache=False, scene_ids=("coop",)),
            created_utc="2026-11-02T00:00:00Z",
            parent_env=env,
        )
    assert not (out / "r1").exists() and not (out / ".work").exists()
    # Only the scenes of the run are checked: without ``faults`` the same spec runs.
    report = run_batch(
        manifest,
        scenes,
        out,
        "r1",
        RunOptions(perturbation=spec, cache=False, scene_ids=("coop",)),
        created_utc="2026-11-02T00:00:00Z",
        parent_env=env,
    )
    assert report.status == "complete" and report.completed == ("coop",)
    # A scene whose boxes exist is not run again without ``force``, so another spec is refused
    # for it; with ``force`` it would run, and is checked before anything is replaced.
    boxes = (out / "r1" / "coop" / "boxes.parquet").read_bytes()
    nobody = _spec(AgentFaults(pose_offset_x=0.5), "nobody")
    with pytest.raises(BatchError, match="was written with the faults seed=7, agents.uav.pose"):
        run_batch(
            manifest,
            scenes,
            out,
            "r1",
            RunOptions(perturbation=nobody, cache=False, scene_ids=("coop",)),
            created_utc="2026-11-02T00:00:00Z",
            parent_env=env,
        )
    with pytest.raises(PerturbationError, match="names agent 'nobody', but scene 'coop'"):
        run_batch(
            manifest,
            scenes,
            out,
            "r1",
            RunOptions(perturbation=nobody, cache=False, scene_ids=("coop",), force=True),
            created_utc="2026-11-02T00:00:00Z",
            parent_env=env,
        )
    assert (out / "r1" / "coop" / "boxes.parquet").read_bytes() == boxes


def test_a_scene_where_the_model_selects_no_agent_is_still_checked(tmp_path: Path) -> None:
    """There the run takes the scene's first agent as the ego, and so does the check."""
    scenes = _two_scenes(tmp_path)
    manifest = load_manifest(FAKE)
    model = select_model(manifest, "default")
    uav_only = replace(model, inputs=replace(model.inputs, agents=("uav",)))

    def plan(spec: PerturbationSpec) -> str:
        return plan_sbatch(
            manifest,
            uav_only,
            scenes_root=scenes,
            scenes={"faults": read_scene(scenes / "faults")},  # no agent of type uav
            run_id="r1",
            out_root=tmp_path / "out",
            options=RunOptions(perturbation=spec),
            python=Path("/opt/venv/bin/python"),
            logs_dir=tmp_path / "logs",
            results_dir=tmp_path / "results",
            partition="cpu",
            scratch_template="/scratch/$USER/$SLURM_JOB_ID",
        ).script

    with pytest.raises(PerturbationError, match=NO_UAV):
        plan(_spec(AgentFaults(pose_offset_x=0.5), "uav", seed=7))
    with pytest.raises(PerturbationError, match="agent 'ego' is the ego of scene 'faults'"):
        plan(_spec(AgentFaults(pose_offset_x=0.5), "ego"))
    assert not (tmp_path / "out").exists()


def test_a_job_script_is_refused_for_a_bad_agent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes = _two_scenes(tmp_path)
    manifest = load_manifest(FAKE)

    def plan(spec: PerturbationSpec, *names: str) -> str:
        return plan_sbatch(
            manifest,
            select_model(manifest, "default"),
            scenes_root=scenes,
            scenes={name: read_scene(scenes / name) for name in names},
            run_id="r1",
            out_root=tmp_path / "out",
            options=RunOptions(perturbation=spec),
            python=Path("/opt/venv/bin/python"),
            logs_dir=tmp_path / "logs",
            results_dir=tmp_path / "results",
            partition="cpu",
            scratch_template="/scratch/$USER/$SLURM_JOB_ID",
        ).script

    spec = _spec(AgentFaults(pose_offset_x=0.5), "uav", seed=7)
    assert shlex.quote(spec.canonical()) in plan(spec, "coop")
    with pytest.raises(PerturbationError, match=NO_UAV):
        plan(spec, "coop", "faults")
    with pytest.raises(PerturbationError, match="agent 'vehicle' is the ego of scene 'coop'"):
        plan(_spec(AgentFaults(pose_offset_x=0.5), "vehicle"), "coop")
    no_sensor = _spec(AgentFaults(sensor_dropout=(("radar", 0.5),)), "car")
    with pytest.raises(PerturbationError, match="sensor 'radar' of agent 'car'"):
        plan(no_sensor, "faults")
    # Through the command: exit code 1, the scene's agents in the message, no script written.
    command = [
        "model",
        "run",
        "--manifest",
        str(FAKE),
        "--scenes",
        str(scenes),
        "--out",
        str(tmp_path / "out"),
        "--run-id",
        "r1",
        "--perturb",
        spec.canonical(),
        "--slurm",
        "--slurm-partition",
        "cpu",
        "--slurm-logs",
        str(tmp_path / "logs"),
        "--slurm-results",
        str(tmp_path / "results"),
        "--slurm-scratch-template",
        "/scratch/$USER/$SLURM_JOB_ID",
    ]
    with pytest.raises(SystemExit) as stopped:
        main(command)
    assert stopped.value.code == 1
    assert NO_UAV in capsys.readouterr().err
    assert not (tmp_path / "out").exists()
    main([*command, "--scene-ids", "coop"])
    assert (tmp_path / "out" / ".slurm" / "r1.sbatch").is_file()
    assert not (tmp_path / "out" / "r1").exists()  # emitted only, nothing ran


def test_perturb_inputs_cli_takes_a_json_spec_and_reports_a_bad_agent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "scenes"
    write_scene(_scene(), root / "faults")
    command = ["model", "perturb-inputs", "--scenes", str(root), "--scene", "faults"]
    good = '{"seed": 3, "agents": {"car": {"pose_offset_y": -2, "time_offset_ms": 100}}}'
    main([*command, "--perturb", good, "--out", str(tmp_path / "good")])
    assert "wrote" in capsys.readouterr().out
    document = json.loads((tmp_path / "good" / "frames.json").read_text(encoding="utf-8"))
    assert document["format_version"] == 2 and document["ego_agent_id"] == "ego"
    recorded = {"car": {"pose_offset_y": -2.0, "time_offset_ms": 100.0}}
    assert document["perturbation"]["agents"] == recorded
    car = {entry["agent_id"]: entry for entry in document["frames"][2]["agents"]}["car"]
    assert car["source_time_us"] == 100_000
    assert (car["pose"]["tx"], car["pose"]["ty"]) == (11.0, 3.0)
    bad = '{"agents": {"truck": {"pose_offset_x": 1}}}'
    with pytest.raises(SystemExit) as stopped:
        main([*command, "--perturb", bad, "--out", str(tmp_path / "bad")])
    assert stopped.value.code == 1
    assert "names agent 'truck', but scene 'faults' has the agents" in capsys.readouterr().err
    assert not (tmp_path / "bad").exists()
