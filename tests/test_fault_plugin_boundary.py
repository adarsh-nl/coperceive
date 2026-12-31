# SPDX-License-Identifier: Apache-2.0
"""A fault spec across the plugin boundary, parent side.

What the manifest declares (``inputs.frame_inputs``, ``inputs.ego``), what the parent then
sends (the ``faults`` objects of ``configure`` and ``frame``), which agent it leaves
untouched, and when it refuses. The child is the fake plugin's worker; what it was sent is
read back from ``parent.log``, where the parent writes every protocol line. The whole runs
that can also be run against the release before this contract are in
``tests/test_fault_boundary_runs.py``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
import yaml
from coperceive.evaluation.predictions import read_run_meta
from coperceive.models.batch import BatchError, RunOptions
from coperceive.models.faults import FaultRefused, check_fault_target, fault_ego
from coperceive.models.inputs import build_frame
from coperceive.models.protocol import (
    AgentRef,
    Configure,
    Frame,
    FrameFaults,
    ImageInput,
    PointsInput,
    ProtocolError,
    RunFaults,
    decode,
    encode,
)
from coperceive.models.slurm import SlurmError, plan_sbatch
from coperceive.models.spec import (
    EgoRule,
    ModelSpec,
    ModelSpecError,
    load_manifest,
    parse_manifest,
    select_model,
)
from coperceive.robustness.spec import AgentFaults, PerturbationError, PerturbationSpec

from tests.fake_model_plugin import MANIFEST as FAKE
from tests.fault_boundary import (
    NOISE,
    SCENE_ID,
    SECOND_SCENE_ID,
    TIMES,
    batch,
    fake_manifest,
    fake_payload,
    recorded_ego,
    rsu_first_scene,
    run,
    sent,
    sent_lines,
    write_scenes,
)

ROOT = Path(__file__).resolve().parents[1]
GRIFFIN = ROOT / "plugins" / "griffin" / "coperceive_griffin_model" / "model.yaml"
OPENCOOD = ROOT / "plugins" / "opencood" / "coperceive_opencood_model" / "model.yaml"
EGO_RULE = {"option": "ego_agent", "first_of_type": "vehicle"}
DECLARED = {"frame_inputs": ["poses", "points"], "ego": EGO_RULE}
REFUSAL = "reads its inputs from the raw files and nothing from the frames"
FAULT_SPEC = "coperceive-fault-spec"


def _model(inputs: Mapping[str, object]) -> ModelSpec:
    return select_model(parse_manifest(fake_payload(inputs), source=None), "default")


def _provenance(out: Path, run_id: str = "r1") -> dict[str, object]:
    provenance = read_run_meta(out, run_id).provenance
    assert provenance is not None
    return dict(provenance)


def _compact(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


# -- the protocol messages -------------------------------------------------------------------

POSE = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "tx": 1.5, "ty": 0.0, "tz": 0.0}
FRAME = Frame(
    id=17,
    scene_id="s",
    time_us=300_000,
    poses={"a": POSE, "b": POSE},
    images=(ImageInput("a", "cam", "/x/a.png"),),
    points=(PointsInput("b", "lidar", "/x/b.bin", 3, "xyzi_f32le"),),
)
FRAME_LINE = (
    b'{"type":"frame","protocol":1,"id":17,"scene_id":"s","time_us":300000,'
    b'"poses":{"a":{"qw":1.0,"qx":0.0,"qy":0.0,"qz":0.0,"tx":1.5,"ty":0.0,"tz":0.0},'
    b'"b":{"qw":1.0,"qx":0.0,"qy":0.0,"qz":0.0,"tx":1.5,"ty":0.0,"tz":0.0}},'
    b'"images":[{"agent_id":"a","sensor_id":"cam","path":"/x/a.png"}],'
    b'"points":[{"agent_id":"b","sensor_id":"lidar","path":"/x/b.bin","count":3,'
    b'"layout":"xyzi_f32le"}]'
)
CONFIGURE = Configure(
    model="m",
    scene_id="s",
    agents=(AgentRef("a", "vehicle"),),
    source="single",
    options={},
    work_dir="/w",
    scene_dir="/s",
    raw_root=None,
    artifacts={},
    device="cpu",
    sensors=(),
    samples=(300_000,),
)
CONFIGURE_LINE = (
    b'{"type":"configure","protocol":1,"model":"m","scene_id":"s",'
    b'"agents":[{"agent_id":"a","agent_type":"vehicle"}],"source":"single","options":{},'
    b'"work_dir":"/w","scene_dir":"/s","device":"cpu","sensors":[],"samples":[300000]'
)


def test_messages_without_faults_are_encoded_as_they_always_were() -> None:
    """The bytes are written out here: they are what the release before this change sent."""
    assert encode(FRAME) == FRAME_LINE + b"}\n"
    assert encode(CONFIGURE) == CONFIGURE_LINE + b"}\n"
    assert cast(Frame, decode(encode(FRAME))).faults is None
    assert cast(Configure, decode(encode(CONFIGURE))).faults is None


def test_the_faults_objects_are_appended_and_round_trip() -> None:
    frame = replace(FRAME, faults=FrameFaults(format_version=2, delay_us={"a": 0, "b": 200_000}))
    tail = b',"faults":{"format_version":2,"agents":{"a":{"delay_us":0},"b":{"delay_us":200000}}}'
    assert encode(frame) == FRAME_LINE + tail + b"}\n"
    assert decode(encode(frame)) == frame
    configure = replace(CONFIGURE, faults=RunFaults(format_version=1, ego_agent_id="a"))
    tail = b',"faults":{"format_version":1,"ego_agent_id":"a"}'
    assert encode(configure) == CONFIGURE_LINE + tail + b"}\n"
    assert decode(encode(configure)) == configure


@pytest.mark.parametrize(
    ("line", "faults", "message"),
    [
        (FRAME_LINE, '{"format_version":2,"agents":{"a":{"delay_us":-1}}}', "0 or more"),
        (FRAME_LINE, '{"format_version":2,"agents":{"a":{"delay_us":1.5}}}', "an integer"),
        (FRAME_LINE, '{"format_version":2,"agents":{"a":{}}}', "delay_us: required"),
        (FRAME_LINE, '{"format_version":0,"agents":{}}', "format_version: expected 1"),
        (FRAME_LINE, '{"format_version":2}', "faults.agents: required"),
        (CONFIGURE_LINE, '{"format_version":1}', "ego_agent_id: required"),
        (CONFIGURE_LINE, '{"format_version":1,"ego_agent_id":""}', "expected an agent id"),
        (CONFIGURE_LINE, '{"ego_agent_id":"a"}', "format_version: required"),
        (CONFIGURE_LINE, "[]", "faults: expected an object"),
    ],
)
def test_a_malformed_faults_object_is_refused(line: bytes, faults: str, message: str) -> None:
    with pytest.raises(ProtocolError, match=message):
        decode(line + b',"faults":' + faults.encode() + b"}\n")


# -- the manifest ----------------------------------------------------------------------------


def test_frame_inputs_is_absent_empty_or_a_list() -> None:
    assert _model({}).inputs.frame_inputs is None  # not declared: the run goes on, with a warning
    assert _model({"frame_inputs": []}).inputs.frame_inputs == ()  # reads raw files itself
    listed = _model({"frame_inputs": ["poses", "points", "images"]}).inputs.frame_inputs
    assert listed == ("poses", "points", "images")
    assert _model({}).inputs.ego is None
    assert _model({"ego": EGO_RULE}).inputs.ego == EgoRule("ego_agent", "vehicle")
    assert _model({"ego": {"first_of_type": "infrastructure"}}).inputs.ego == EgoRule(
        None, "infrastructure"
    )


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({"frame_inputs": ["poses", "boxes"]}, "frame_inputs: expected a list out of poses, "),
        ({"frame_inputs": ["poses", "poses"]}, "frame_inputs: an entry is listed twice"),
        ({"frame_inputs": "poses"}, "frame_inputs: expected a list of non-empty strings"),
        # ``frame_inputs:`` with nothing after it is not "nothing": the author has to say [].
        ({"frame_inputs": None}, r"frame_inputs: expected a list, got an empty value; write \[\]"),
        ({"ego": {}}, "inputs.ego: give option, first_of_type or both"),
        ({"ego": {"option": "nope"}}, "inputs.ego.option: model default declares no option"),
        ({"ego": {"option": "extra"}}, "names an agent id, so its type must be str, not bool"),
        ({"ego": {"first_of_type": "uav"}}, "'uav' is not one of inputs.agents"),
        ({"ego": {"first_of_type": "car"}}, "inputs.ego.first_of_type: expected one of vehicle"),
        ({"ego": {"first": "vehicle"}}, "inputs.ego.first: unknown key"),
    ],
)
def test_a_bad_declaration_is_refused_with_its_key_path(
    inputs: dict[str, object], message: str
) -> None:
    with pytest.raises(ModelSpecError, match=message):
        _model(inputs)


def test_the_shipped_manifests_say_what_their_models_read() -> None:
    griffin = load_manifest(GRIFFIN)
    assert len(griffin.models) == 4
    for model in griffin.models.values():  # they answer from the staged raw files
        assert model.inputs.frame_inputs == () and model.inputs.ego is None
    opencood = load_manifest(OPENCOOD)
    for model in opencood.models.values():
        assert model.inputs.frame_inputs == ("poses", "points")
        assert model.inputs.ego == EgoRule("ego_agent", "vehicle")


# -- the checks before a run -----------------------------------------------------------------


def test_a_fault_is_refused_warned_about_or_accepted_by_what_the_manifest_says() -> None:
    declared = parse_manifest(fake_payload({"frame_inputs": ["poses"]}), source=None)
    assert check_fault_target(declared, select_model(declared, "default")) is None
    silent = parse_manifest(fake_payload({}), source=None)
    warning = check_fault_target(silent, select_model(silent, "default"))
    assert warning is not None and "inputs.frame_inputs" in warning
    assert "model fake default" in warning and "Add inputs.frame_inputs" in warning
    raw = parse_manifest(fake_payload({"frame_inputs": []}), source=None)
    with pytest.raises(FaultRefused) as caught:
        check_fault_target(raw, select_model(raw, "default"))
    message = str(caught.value)
    assert f"model fake default {REFUSAL}" in message  # what happened
    # What to do, in words that fit both `model run --perturb` and `robustness sweep`.
    assert "Run this model without a perturbation (no --perturb, no robustness sweep)" in message
    assert "or choose a model that reads frame inputs" in message


def test_the_fault_ego_follows_the_manifest_rule() -> None:
    scene = rsu_first_scene()
    everyone = ("rsu", "car-a", "car-b")
    # No rule: the first agent of the run, as before; here that is the roadside unit.
    assert fault_ego(scene, _model({}), everyone, {}) == "rsu"
    assert fault_ego(scene, _model({}), (), {}) == "rsu"  # no agent selected: the scene's first
    ruled = _model({"ego": EGO_RULE})
    assert fault_ego(scene, ruled, everyone, {"ego_agent": ""}) == "car-a"  # the first vehicle
    assert fault_ego(scene, ruled, ("rsu", "car-b"), {"ego_agent": ""}) == "car-b"
    assert fault_ego(scene, ruled, everyone, {"ego_agent": "car-b"}) == "car-b"  # the option
    assert fault_ego(scene, ruled, everyone, {"ego_agent": "rsu"}) == "rsu"
    with pytest.raises(FaultRefused) as unknown:
        fault_ego(scene, ruled, everyone, {"ego_agent": "truck"})
    assert "--option ego_agent=truck names the ego" in str(unknown.value)
    assert "scene 'rsu-first' are: rsu, car-a, car-b" in str(unknown.value)
    with pytest.raises(FaultRefused) as none:
        fault_ego(scene, ruled, ("rsu",), {"ego_agent": ""})
    assert "takes the first vehicle of a scene as its ego" in str(none.value)
    assert "Leave this scene out with --scene-ids, or name the ego with --option ego_agent=" in str(
        none.value
    )
    # A rule with the option alone: when the option is empty, the first agent of the run.
    option_only = _model({"ego": {"option": "ego_agent"}})
    assert fault_ego(scene, option_only, everyone, {"ego_agent": "car-b"}) == "car-b"
    assert fault_ego(scene, option_only, everyone, {"ego_agent": ""}) == "rsu"
    assert fault_ego(scene, option_only, ("car-b", "car-a"), {"ego_agent": ""}) == "car-b"


# -- the frame the parent builds ---------------------------------------------------------------


def test_a_reported_frame_carries_the_applied_delay_of_every_agent(tmp_path: Path) -> None:
    scene = rsu_first_scene()
    model = _model(DECLARED)
    both = PerturbationSpec(
        seed=1, latency_frames=1, agents=(("car-b", AgentFaults(time_offset_ms=150.0)),)
    )

    def frame(spec: PerturbationSpec | None, report: bool, time_us: int = 300_000) -> Frame:
        built, _files = build_frame(
            scene,
            tmp_path / "scene",
            model,
            frame_id=1,
            time_us=time_us,
            agent_ids=("rsu", "car-a", "car-b"),
            work_dir=tmp_path / "work",
            media_roots=(),
            raw_root=None,
            perturbation=spec,
            ego_agent_id="car-a",
            report_faults=report,
        )
        return built

    faults = frame(both, True).faults
    # Latency steps one sample back (100 ms). The offset of 150 ms selects the sample at
    # 100 ms, which is earlier, so car-b's data is 200 ms old. The ego is never delayed.
    assert faults == FrameFaults(2, {"rsu": 100_000, "car-a": 0, "car-b": 200_000})
    # At 100 ms car-b has no sample 150 ms back: it is absent, and so is its entry.
    assert frame(both, True, 100_000).faults == FrameFaults(2, {"rsu": 100_000, "car-a": 0})
    late = {"rsu": 100_000, "car-a": 0, "car-b": 100_000}  # a version 1 spec: latency only
    assert frame(NOISE, True).faults == FrameFaults(1, late)
    assert frame(both, False).faults is None  # only when the caller asks for it
    assert frame(None, True).faults is None  # and never without a fault spec
    # The object adds to the frame and changes nothing else in it.
    assert frame(both, True).poses == frame(both, False).poses


# -- whole runs with the fake plugin's worker --------------------------------------------------

# Every key of a clean run's ``provenance`` for the fake plugin, which reports no noise.
CLEAN_PROVENANCE_KEYS = {
    "checkpoint",
    "plugin",
    "plugin_version",
    "model",
    "manifest_sha256",
    "environment",
    "git_commit",
    "coperceive_version",
    "coperceive_commit",
    "coperceive_changed",
    "host",
    "gpu",
    "started_utc",
    "ended_utc",
    "status",
    "completed_scenes",
    "reason",
    "options",
    "cache_hits",
    "frames_run",
    "boxes_written",
    "timings",
    "dependencies",
    "slurm_job_id",
    "agents",
    "source",
}


def test_a_run_without_faults_sends_the_lines_it_always_sent(tmp_path: Path) -> None:
    """Declaring the two keys changes no byte of a clean run's messages, and no key of
    what the run records about itself."""
    scenes, out = write_scenes(tmp_path), tmp_path / "predictions"
    manifest = fake_manifest(tmp_path, DECLARED)
    run(manifest, scenes, out)
    lines = sent_lines(out)
    work = out / ".work" / "r1"
    identity = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0}
    agents = [("rsu", "infrastructure"), ("car-a", "vehicle"), ("car-b", "vehicle")]
    configure: dict[str, object] = {
        "type": "configure",
        "protocol": 1,
        "model": "default",
        "scene_id": SCENE_ID,
        "agents": [{"agent_id": agent_id, "agent_type": kind} for agent_id, kind in agents],
        "source": "single",
        "options": {"extra": False, "misbehave": "", "ego_agent": ""},
        "work_dir": str(work),
        "scene_dir": str((scenes / SCENE_ID).resolve()),
        "device": "cpu",
        "sensors": [
            {
                "agent_id": agent_id,
                "sensor_id": "lidar",
                "modality": "lidar",
                "body_from_sensor": {**identity, "tx": 0.0, "ty": 0.0, "tz": 0.0},
            }
            for agent_id, _kind in agents
        ],
        "samples": list(TIMES),
    }
    assert lines[0] == _compact(configure)
    positions = {"rsu": (40.0, -6.0, 3.0), "car-a": (2.0, 0.0, 0.0), "car-b": (12.0, 5.0, 0.0)}
    third: dict[str, object] = {
        "type": "frame",
        "protocol": 1,
        "id": 3,
        "scene_id": SCENE_ID,
        "time_us": 200_000,
        "poses": {
            agent_id: {**identity, "tx": x, "ty": y, "tz": z}
            for agent_id, (x, y, z) in positions.items()
        },
        "images": [],
        "points": [
            {
                "agent_id": agent_id,
                "sensor_id": "lidar",
                "path": str(work / "inputs" / "3" / f"{agent_id}-lidar.bin"),
                "count": 1,
                "layout": "xyzi_f32le",
            }
            for agent_id in positions
        ],
    }
    assert lines[3] == _compact(third)
    assert len(lines) == 1 + len(TIMES)  # configure and four frames; bye is logged as a word
    assert not any('"faults"' in line for line in lines)
    # run.json of a clean run: no ``perturbation``, and no ``eval_noise`` or
    # ``trained_with_noise`` for a child that reports neither.
    provenance = _provenance(out)
    assert set(provenance) == CLEAN_PROVENANCE_KEYS
    assert provenance["status"] == "complete" and provenance["options"] == configure["options"]
    assert not (out / "r1" / "perturbation.json").exists()
    assert not (out / "r1" / "perturbed").exists()


def test_a_faulted_run_tells_a_declared_model_its_ego_and_delays(tmp_path: Path) -> None:
    """The roadside unit is listed first, and the model's ego is the first vehicle."""
    scenes, out = write_scenes(tmp_path), tmp_path / "predictions"
    run(fake_manifest(tmp_path, DECLARED), scenes, out, perturbation=NOISE)
    (configure,) = sent(out, "configure")
    assert configure["faults"] == {"format_version": 1, "ego_agent_id": "car-a"}
    frames = sent(out, "frame")
    assert [frame["time_us"] for frame in frames] == list(TIMES)
    # At 0 ms nobody else has an earlier sample to send; afterwards both are one sample late.
    assert frames[0]["faults"] == {"format_version": 1, "agents": {"car-a": {"delay_us": 0}}}
    late = {"rsu": {"delay_us": 100_000}, "car-a": {"delay_us": 0}, "car-b": {"delay_us": 100_000}}
    for index, frame in enumerate(frames[1:], start=1):
        assert frame["faults"] == {"format_version": 1, "agents": late}
        # The ego's pose is the stored one. The roadside unit is a cooperating agent like
        # car-b: its pose carries the noise (before the fix it was treated as the ego).
        assert frame["poses"]["car-a"]["tx"] == float(index)
        assert frame["poses"]["car-a"]["ty"] == 0.0
        assert frame["poses"]["rsu"]["tx"] != 40.0 and frame["poses"]["rsu"]["ty"] != -6.0
        assert frame["poses"]["car-b"]["ty"] != 5.0
        # A delayed agent's sweep is sent as well (the earlier one), so the delay is
        # reported for data the model is actually given.
        assert {entry["agent_id"] for entry in frame["points"]} == {"rsu", "car-a", "car-b"}
    assert recorded_ego(out) == "car-a"
    assert _provenance(out)["perturbation"] == NOISE.to_json()

    # The option names another ego: the parent follows it, and says so to the child.
    run(
        fake_manifest(tmp_path, DECLARED),
        scenes,
        out,
        "r2",
        perturbation=NOISE,
        options={"ego_agent": "car-b"},
    )
    (configure,) = sent(out, "configure", "r2")
    assert configure["faults"] == {"format_version": 1, "ego_agent_id": "car-b"}
    last = sent(out, "frame", "r2")[-1]
    assert last["poses"]["car-b"] == {**last["poses"]["car-b"], "tx": 13.0, "ty": 5.0}
    assert last["faults"]["agents"]["car-b"] == {"delay_us": 0}
    assert last["faults"]["agents"]["car-a"] == {"delay_us": 100_000}


def test_a_manifest_of_the_tests_that_declares_no_frame_input_is_refused(tmp_path: Path) -> None:
    scenes, out = write_scenes(tmp_path), tmp_path / "predictions"
    raw = fake_manifest(tmp_path, {"frame_inputs": []})
    with pytest.raises(BatchError, match=REFUSAL):
        batch(raw, scenes, out, RunOptions(perturbation=NOISE))
    assert not out.exists()  # no run folder, no work folder, so no child either


def test_a_scene_without_an_ego_for_the_model_is_refused_before_anything_starts(
    tmp_path: Path,
) -> None:
    scenes, out = write_scenes(tmp_path), tmp_path / "predictions"
    manifest = fake_manifest(tmp_path, DECLARED)
    for options, message in (
        (RunOptions(perturbation=NOISE, agent_ids=("rsu",)), "have none"),
        (RunOptions(perturbation=NOISE, options={"ego_agent": "truck"}), "names the ego"),
    ):
        with pytest.raises(BatchError, match=message):
            batch(manifest, scenes, out, options)
        assert not out.exists()


# -- the noise record of a run that starts no child ---------------------------------------------

CONFIGURED_LINE = (
    'configured: dict[str, Any] = {"type": "configured", "scene_id": message.get("scene_id")}'
)
REPORTS_NOISE = (
    'configured: dict[str, Any] = {"type": "configured", "scene_id": message.get("scene_id"), '
    f'"eval_noise": "{FAULT_SPEC}" if message.get("faults") else "none", '
    '"trained_with_noise": {"async": True}}'
)


def _noise_manifest(tmp_path: Path) -> Path:
    """A plugin that declares frame inputs and reports its evaluation noise as the OpenCOOD
    plugin does: the fault spec's format name when it was told about faults, else "none".
    Its worker is a copy of the fake plugin's with that one line changed."""
    directory = tmp_path / "noise-plugin"
    directory.mkdir()
    source = FAKE.with_name("worker.py").read_text(encoding="utf-8")
    assert source.count(CONFIGURED_LINE) == 1
    worker = directory / "worker.py"
    worker.write_text(source.replace(CONFIGURED_LINE, REPORTS_NOISE), encoding="utf-8")
    payload = fake_payload(DECLARED)
    payload["commands"]["batch"] = ["{python}", str(worker), "--model", "{model}"]
    manifest = directory / "model.yaml"
    manifest.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return manifest


def _no_child(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("a cached run must not start a plugin process")

    monkeypatch.setattr("coperceive.models.batch.PluginProcess.start", refuse)


def test_a_cached_run_never_takes_over_the_noise_report_of_another_fault_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One run folder used clean and faulted in turn. A run that starts no child restores
    what the stored run recorded, and ``eval_noise`` describes that run's frames: it must
    not be taken over by a run with another fault spec, in either direction."""
    scenes, out = write_scenes(tmp_path, twice=True), tmp_path / "predictions"
    manifest = _noise_manifest(tmp_path)
    first, second = (SCENE_ID,), (SECOND_SCENE_ID,)

    # Run r1: both scenes clean, then the first scene again with a fault spec.
    run(manifest, scenes, out)
    clean = _provenance(out)
    assert clean["eval_noise"] == "none" and "perturbation" not in clean
    run(manifest, scenes, out, perturbation=NOISE, scene_ids=first, force=True)
    faulted = _provenance(out)
    assert faulted["eval_noise"] == FAULT_SPEC and faulted["perturbation"] == NOISE.to_json()
    # Run r2, the other way round: the first scene faulted, then the second scene clean.
    run(manifest, scenes, out, "r2", perturbation=NOISE, scene_ids=first)
    assert _provenance(out, "r2")["eval_noise"] == FAULT_SPEC
    run(manifest, scenes, out, "r2", scene_ids=second, force=True)
    assert _provenance(out, "r2")["eval_noise"] == "none"

    _no_child(monkeypatch)  # from here on every scene is answered from the cache
    # r1, the second scene, clean: the stored record is a faulted run's.
    report = run(manifest, scenes, out, scene_ids=second, force=True)
    assert report.cache_hits == 1 and report.frames_run == 0
    again = _provenance(out)
    assert "perturbation" not in again
    assert "eval_noise" not in again  # not "coperceive-fault-spec" on a clean run
    assert again["trained_with_noise"] == {"async": True}  # the checkpoint's, so it is kept
    # r2, the first scene, faulted: the stored record is a clean run's.
    report = run(manifest, scenes, out, "r2", perturbation=NOISE, scene_ids=first, force=True)
    assert report.cache_hits == 1 and report.frames_run == 0
    cached = _provenance(out, "r2")
    assert cached["perturbation"] == NOISE.to_json()
    assert "eval_noise" not in cached  # not "none", which the viewer reads as noise-free
    assert cached["trained_with_noise"] == {"async": True}


def test_a_cached_rerun_with_the_same_fault_spec_keeps_its_noise_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenes, out = write_scenes(tmp_path), tmp_path / "predictions"
    manifest = _noise_manifest(tmp_path)
    run(manifest, scenes, out, perturbation=NOISE)
    assert _provenance(out)["eval_noise"] == FAULT_SPEC
    _no_child(monkeypatch)
    report = run(manifest, scenes, out, perturbation=NOISE, force=True)
    assert report.cache_hits == 1 and report.frames_run == 0
    again = _provenance(out)
    assert again["eval_noise"] == FAULT_SPEC and again["perturbation"] == NOISE.to_json()


# -- the job-script planner --------------------------------------------------------------------


def _plan(tmp_path: Path, manifest_path: Path, model: str, options: RunOptions) -> str:
    manifest = load_manifest(manifest_path)
    plan = plan_sbatch(
        manifest,
        select_model(manifest, model),
        scenes_root=write_scenes(tmp_path),
        scenes={SCENE_ID: rsu_first_scene()},
        run_id="r1",
        out_root=tmp_path / "predictions",
        options=options,
        python=Path("/opt/venv/bin/python"),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template="/scratch/$USER/$SLURM_JOB_ID",
    )
    return plan.script


def test_the_job_planner_refuses_the_same_runs_and_uses_the_same_ego(tmp_path: Path) -> None:
    raw = RunOptions(perturbation=NOISE, options={"ckpt_root": "/srv/checkpoints"})
    with pytest.raises(SlurmError, match=REFUSAL):
        _plan(tmp_path, GRIFFIN, "vehicle-side", raw)

    checkpoint = tmp_path / "checkpoint.zip"
    checkpoint.write_bytes(b"synthetic")

    def opencood(agent_id: str, ego_agent: str = "") -> str:
        spec = PerturbationSpec(seed=1, agents=((agent_id, AgentFaults(pose_offset_x=0.5)),))
        options = {"checkpoint": str(checkpoint), "ego_agent": ego_agent}
        planned = RunOptions(perturbation=spec, options=options)
        return _plan(tmp_path, OPENCOOD, "cobevt-lidar-v2xset", planned)

    # The roadside unit is a cooperating agent of an OpenCOOD model, so it can be faulted;
    # the first vehicle is the ego and cannot.
    assert "--perturb" in opencood("rsu")
    with pytest.raises(PerturbationError, match="agent 'car-a' is the ego of scene 'rsu-first'"):
        opencood("car-a")
    assert "--perturb" in opencood("car-a", ego_agent="car-b")
    with pytest.raises(PerturbationError, match="agent 'car-b' is the ego of scene 'rsu-first'"):
        opencood("car-b", ego_agent="car-b")
    with pytest.raises(SlurmError, match="--option ego_agent=truck names the ego"):
        opencood("rsu", ego_agent="truck")
