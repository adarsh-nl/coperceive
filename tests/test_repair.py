# SPDX-License-Identifier: Apache-2.0
"""Repair methods (docs/spec/repair-plugin.md): the interface and its registry, the built-in
``bev-grid-search`` baseline on a ray-cast synthetic world, and ``--repair`` in runs, the
cache key, provenance, sweeps and the Slurm script."""

from __future__ import annotations

import json
import math
import shlex
import shutil
import subprocess
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from coperceive.cli import main
from coperceive.evaluation.predictions import read_run_meta
from coperceive.evaluation.schemautil import validate_schema
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Clock,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.models.batch import BatchError, BatchReport, RunOptions, run_batch
from coperceive.models.commands import repair_selection, run_arguments
from coperceive.models.inputs import build_frame, pose_json
from coperceive.models.slurm import (
    ArrayJob,
    ArrayTask,
    SlurmError,
    plan_sbatch,
    read_array_task_map,
    write_plan_files,
)
from coperceive.models.spec import load_manifest, select_model
from coperceive.repro.capsule_export import CapsuleRequest, export_capsule
from coperceive.repro.experiment import JobSpec
from coperceive.repro.schema import ReproError
from coperceive.robustness import repair
from coperceive.robustness.repair import (
    BEV_GRID_SEARCH,
    ActiveRepair,
    BevGridSearch,
    RepairError,
    RepairInput,
    RepairOutput,
    RepairSelection,
    activate,
    pose_error,
    repair_names,
    resolve_repair,
)
from coperceive.robustness.spec import PerturbationSpec, load_perturbation
from coperceive.robustness.sweep import (
    SlurmSettings,
    SweepOptions,
    default_eval,
    emit_slurm_files,
    load_grid,
    plan_slurm_array,
    run_id_for,
    run_sweep,
    write_slurm_array,
)
from coperceive.se3 import SE3
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.fault_boundary import CREATED, model_run, rsu_first_scene, run_env, sent
from tests.geomworld.world import Agent as WorldAgent
from tests.geomworld.world import Lidar, Pose, World, WorldObject
from tests.sweep_array_support import sweep_argv, write_coop

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = cast(
    dict[str, object],
    json.loads((ROOT / "docs/spec/robustness-sweep.schema.json").read_text(encoding="utf-8")),
)
CELL = 0.4  # the default cell of bev-grid-search, metres
STEP = 0.5  # its default yaw step, degrees
MOUNT = (0.0, 0.0, 1.9)
EGO_RPY = (0.01, -0.02, 0.1)
CAV_RPY = (0.0, 0.0, 2.2)
NOISE = PerturbationSpec(seed=1, pose_noise_xy=0.1)
FAULT = '{"seed": 1, "agents": {"cav": {"pose_offset_x": 1.2, "pose_offset_y": -0.8}}}'


# --- a two-agent world -------------------------------------------------------------------


def _car(object_id: int, x: float, y: float, heading: float) -> WorldObject:
    pose = Pose.of((x, y, 0.8), (0.0, 0.0, heading))
    return WorldObject(object_id, "car", (4.5, 1.9, 1.6), pose)


def _pole(object_id: int, x: float, y: float) -> WorldObject:
    return WorldObject(object_id, "pedestrian", (0.6, 0.6, 1.75), Pose.of((x, y, 0.875)))


# Irregular, at least 8 m apart, so no shift but the true one lines them up. The last three
# stand far away, where only an agent placed near them sees them (the no-overlap case).
OBJECTS = (
    _car(1, 12.0, 3.0, 0.3),
    _car(2, -8.0, 10.0, 1.1),
    _car(3, 4.0, -13.0, -0.4),
    _car(4, -15.0, -6.0, 0.8),
    _car(5, 20.0, -9.0, 2.0),
    _pole(6, 6.0, 9.0),
    _car(7, -4.0, 22.0, -1.2),
    _car(8, -20.0, 14.0, 0.1),
    _car(9, 25.0, 12.0, -0.6),
    _pole(10, -10.0, -16.0),
    _car(11, 210.0, 5.0, 0.5),
    _car(12, 195.0, -8.0, -1.0),
    _car(13, 205.0, -14.0, 1.4),
)


def _world(cav_xy: tuple[float, float] = (6.0, -2.0)) -> World:
    lidar = Lidar("lidar", Pose.of(MOUNT))
    ego = WorldAgent("ego", "vehicle", (Pose.of((0.0, 0.0, 0.0), EGO_RPY),), lidar)
    cav = WorldAgent("cav", "vehicle", (Pose.of((cav_xy[0], cav_xy[1], 0.0), CAV_RPY),), lidar)
    return World(objects=(OBJECTS,), agents=(ego, cav))


def _se3(xyz: tuple[float, float, float], rpy: tuple[float, float, float]) -> SE3:
    roll, pitch, yaw = (math.degrees(value) for value in rpy)
    return SE3.from_rpy_deg(roll, pitch, yaw).translation(*xyz)


def _true(world: World, agent_id: str) -> SE3:
    pose = world.agent(agent_id).world_from_body[0]
    x, y, z = (float(value) for value in pose.translation)
    return _se3((x, y, z), EGO_RPY if agent_id == "ego" else CAV_RPY)


def _sweep(world: World, agent_id: str) -> bytes:
    points = world.lidar_returns(agent_id, 0).points
    rows = np.zeros((points.shape[0], 4), dtype="<f4")
    rows[:, :3] = points
    return rows.tobytes()


def _sensors() -> tuple[Sensor, ...]:
    mount = SE3.identity().translation(*MOUNT)
    return tuple(Sensor("lidar", agent, Modality.LIDAR, mount) for agent in ("ego", "cav"))


def _faulted(pose: SE3, dx: float = 0.0, dy: float = 0.0, dyaw: float = 0.0) -> SE3:
    """The fault spec's pose offset: ``Rz(dyaw) @ R``, then world x and y added."""
    turned = SE3.from_rpy_deg(0.0, 0.0, dyaw).compose(
        SE3(pose.qw, pose.qx, pose.qy, pose.qz, 0.0, 0.0, 0.0)
    )
    return turned.translation(pose.tx + dx, pose.ty + dy, pose.tz)


def _frame(world: World, cav: SE3, *, cav_points: bool = True) -> RepairInput:
    points = {("ego", "lidar"): _sweep(world, "ego")}
    if cav_points:
        points[("cav", "lidar")] = _sweep(world, "cav")
    poses = {"ego": _true(world, "ego"), "cav": cav}
    return RepairInput("world", 0, "ego", poses, {"ego": 0, "cav": 0}, _sensors(), points)


def _within_one_step(pose: SE3, true: SE3) -> bool:
    error = pose_error(pose, true)
    near = abs(pose.tx - true.tx) <= CELL + 1e-9 and abs(pose.ty - true.ty) <= CELL + 1e-9
    return near and abs(error["yaw_deg"]) <= STEP + 1e-9


# --- the baseline ------------------------------------------------------------------------


def test_a_known_offset_inside_the_window_is_corrected_within_one_cell() -> None:
    world = _world()
    true = _true(world, "cav")
    out = BevGridSearch().repair(_frame(world, _faulted(true, 1.2, -0.8)), {})
    found = out.diagnostics["cav"]
    assert found["accepted"] is True, found
    assert _within_one_step(out.poses["cav"], true), found
    assert float(found["dx_m"]) == pytest.approx(-1.2, abs=CELL)
    assert float(found["dy_m"]) == pytest.approx(0.8, abs=CELL)
    assert "ego" not in out.poses  # the ego is never moved


@pytest.mark.parametrize("fault_deg", [2.0, -2.0])
def test_a_yaw_fault_is_corrected_by_the_opposite_turn(fault_deg: float) -> None:
    """+2 degrees is undone by -2 degrees, not by +2: rotation direction and units."""
    world = _world()
    true = _true(world, "cav")
    out = BevGridSearch().repair(_frame(world, _faulted(true, dyaw=fault_deg)), {})
    found = out.diagnostics["cav"]
    assert found["accepted"] is True, found
    assert float(found["dyaw_deg"]) == pytest.approx(-fault_deg, abs=STEP)
    assert math.copysign(1.0, float(found["dyaw_deg"])) == -math.copysign(1.0, fault_deg)
    assert _within_one_step(out.poses["cav"], true), found


@pytest.mark.parametrize("offset", [(6.0, 0.0), (0.0, -6.0)])
def test_an_offset_outside_the_window_leaves_the_pose_unchanged(
    offset: tuple[float, float],
) -> None:
    world = _world()
    out = BevGridSearch().repair(_frame(world, _faulted(_true(world, "cav"), *offset)), {})
    assert out.poses == {}
    assert out.diagnostics["cav"]["accepted"] is False


def test_no_overlap_leaves_the_pose_unchanged() -> None:
    world = _world(cav_xy=(200.0, 0.0))  # it sees only the far objects, the ego none of them
    out = BevGridSearch().repair(_frame(world, _faulted(_true(world, "cav"), 1.2, -0.8)), {})
    assert out.poses == {}
    assert out.diagnostics["cav"]["accepted"] is False
    assert out.diagnostics["cav"]["score_best"] == 0


def test_an_agent_without_a_sweep_keeps_its_pose_and_says_why() -> None:
    world = _world()
    faulted = _faulted(_true(world, "cav"), 1.2, -0.8)
    out = BevGridSearch().repair(_frame(world, faulted, cav_points=False), {})
    assert out.poses == {}
    assert out.diagnostics["cav"] == {
        "accepted": False,
        "reason": "this agent sent no LiDAR points the search can use",
    }


def test_the_search_is_deterministic() -> None:
    world = _world()
    frame = _frame(world, _faulted(_true(world, "cav"), 1.2, -0.8, 1.0))
    first = BevGridSearch().repair(frame, {})
    second = BevGridSearch().repair(frame, {})
    assert first == second


def test_options_are_checked_and_written_one_way() -> None:
    method = BevGridSearch()
    defaults = method.check_options({})
    assert defaults["cell_m"] == "0.4" and defaults["min_gain_cells"] == "20"
    assert method.check_options({"cell_m": "0.40", "window_m": "2.0"}) == defaults
    for options, named in (
        ({"cell_m": "zero"}, "cell_m='zero' must be a number from 0.05 to 5"),
        ({"min_gain_cells": "2.5"}, "min_gain_cells='2.5' must be a whole number"),
        ({"window_m": "11"}, "window_m='11' must be a number from 0 to 10"),
        ({"nope": "1"}, "has no option 'nope'"),
        ({"window_m": "10", "cell_m": "0.1"}, "more than 25 cells each way"),
    ):
        with pytest.raises(RepairError, match=named):
            method.check_options(options)


def test_the_written_options_are_exactly_the_values_searched_with() -> None:
    method = BevGridSearch()
    given = {"min_gain_cells": "999999", "range_m": "123.4567", "cell_m": "0.2345678901"}
    written = method.check_options(given)
    assert written["min_gain_cells"] == "999999" and written["range_m"] == "123.4567"
    assert written["cell_m"] == "0.2345678901" and written["window_m"] == "2.0"
    assert method.check_options(written) == written  # reads back as the same values
    assert method.check_options({"min_gain_cells": "1e6"})["min_gain_cells"] == "1000000"


# --- registry and contract ---------------------------------------------------------------


@dataclass
class _Echo:
    """A method from 'another package': takes any options, changes nothing."""

    name: str = "echo-test"
    version: str = "0"
    modalities: tuple[str, ...] = ()

    def check_options(self, options: Mapping[str, str]) -> dict[str, str]:
        return dict(options)

    def repair(self, frame: RepairInput, options: Mapping[str, str]) -> RepairOutput:
        return RepairOutput()


class _Entry:
    def __init__(self, value: object, loads: list[object]) -> None:
        self.value = value
        self.loads = loads

    def load(self) -> object:
        self.loads.append(self.value)
        return self.value


def _register(monkeypatch: pytest.MonkeyPatch, **entries: object) -> list[object]:
    loads: list[object] = []
    table = {name.replace("_", "-"): _Entry(value, loads) for name, value in entries.items()}
    monkeypatch.setattr(repair, "_entry_points", lambda: table)
    return loads


def test_an_unknown_method_is_refused_with_the_known_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register(monkeypatch)
    with pytest.raises(RepairError, match="no repair method named 'nope'; known: bev-grid-search"):
        resolve_repair("nope")


def test_a_package_method_loads_only_when_named_and_never_replaces_a_builtin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loads = _register(monkeypatch, echo_test=_Echo, bev_grid_search=_Echo, other=_Echo)
    assert repair_names() == ("bev-grid-search", "echo-test", "other") and loads == []
    assert isinstance(resolve_repair(BEV_GRID_SEARCH), BevGridSearch) and loads == []
    assert resolve_repair("echo-test").name == "echo-test" and loads == [_Echo]
    with pytest.raises(RepairError, match="entry point 'other' names a repair method called"):
        resolve_repair("other")


def test_a_repair_needs_a_fault_and_a_model_that_sends_lidar() -> None:
    with pytest.raises(RepairError, match="--repair needs --perturb"):
        activate(RepairSelection(BEV_GRID_SEARCH), perturbed=False, modalities=("lidar",))
    with pytest.raises(RepairError, match="reads lidar data, but this model's frames carry"):
        activate(RepairSelection(BEV_GRID_SEARCH), perturbed=True, modalities=("camera",))
    active = activate(RepairSelection(BEV_GRID_SEARCH), perturbed=True, modalities=("lidar",))
    assert active.record() == {
        "name": BEV_GRID_SEARCH,
        "version": "1",
        "options": BevGridSearch().check_options({}),
    }


class _Sealed(tuple[Any, ...]):
    """Ground truth that fails the test the moment anything reads it."""

    def __iter__(self) -> Iterator[Any]:
        raise AssertionError("ground truth was read")

    def __len__(self) -> int:
        raise AssertionError("ground truth was read")


@dataclass
class _Recorder:
    """Moves car-b back by 1 m in x and keeps every input it was given."""

    name: str = "recorder"
    version: str = "0"
    modalities: tuple[str, ...] = ("lidar",)
    seen: list[RepairInput] = field(default_factory=list[RepairInput])
    target: str = "car-b"

    def check_options(self, options: Mapping[str, str]) -> dict[str, str]:
        return dict(options)

    def repair(self, frame: RepairInput, options: Mapping[str, str]) -> RepairOutput:
        self.seen.append(frame)
        pose = frame.poses[self.target]
        moved = pose.translation(pose.tx - 1.0, pose.ty, pose.tz)
        return RepairOutput({self.target: moved}, {self.target: {"moved_m": 1.0}})


def _build(tmp_path: Path, method: object) -> tuple[dict[str, Any], Scene, ActiveRepair]:
    scene = rsu_first_scene()
    object.__setattr__(scene, "annotations", _Sealed())
    object.__setattr__(scene, "objects", _Sealed())
    active = ActiveRepair(cast(Any, method), {})
    frame, _ = build_frame(
        scene,
        tmp_path,
        select_model(load_manifest(FAKE), "default"),
        frame_id=1,
        time_us=100_000,
        agent_ids=("rsu", "car-a", "car-b"),
        work_dir=tmp_path / "work",
        media_roots=(),
        raw_root=None,
        perturbation=load_perturbation('{"seed": 3, "agents": {"car-b": {"pose_offset_x": 1.0}}}'),
        ego_agent_id="rsu",
        repair=active,
    )
    return cast(dict[str, Any], frame.poses), scene, active


def test_the_method_sees_the_faulted_frame_and_never_the_truth(tmp_path: Path) -> None:
    recorder = _Recorder()
    poses, _scene, active = _build(tmp_path, recorder)
    (seen,) = recorder.seen
    assert {item.name for item in fields(RepairInput)} == {
        "scene_id",
        "time_us",
        "ego_agent_id",
        "poses",
        "source_times_us",
        "sensors",
        "points",
    }
    assert seen.ego_agent_id == "rsu" and seen.source_times_us["car-b"] == 100_000
    assert seen.poses["car-b"].tx == pytest.approx(12.0)  # the truth is 11, the fault +1
    assert set(seen.points) == {("rsu", "lidar"), ("car-a", "lidar"), ("car-b", "lidar")}
    assert poses["car-b"]["tx"] == pytest.approx(11.0)  # what the model receives
    assert poses["rsu"] == pose_json(SE3.identity().translation(40.0, -6.0, 3.0))
    assert active.frames[0].received["car-b"].tx == pytest.approx(12.0)


def test_a_method_that_breaks_the_contract_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RepairError, match="changed the pose of the ego 'rsu'; it never may"):
        _build(tmp_path, _Recorder(target="rsu"))

    @dataclass
    class _Broken(_Recorder):
        def repair(self, frame: RepairInput, options: Mapping[str, str]) -> RepairOutput:
            raise ZeroDivisionError("boom")

    with pytest.raises(RepairError, match="repair method 'recorder' failed .*boom"):
        _build(tmp_path, _Broken())


@dataclass
class _InPlace(_Recorder):
    """Changes the frame it is given instead of returning a correction."""

    name: str = "in-place"
    change: str = "ego"  # ego | agent | times | points

    def repair(self, frame: RepairInput, options: Mapping[str, str]) -> RepairOutput:
        pose = SE3.identity().translation(1.0, 2.0, 3.0)
        if self.change == "ego":
            cast(dict[str, SE3], frame.poses)[frame.ego_agent_id] = pose
        elif self.change == "agent":
            cast(dict[str, SE3], frame.poses)["car-b"] = pose
        elif self.change == "times":
            cast(dict[str, int], frame.source_times_us)["car-b"] = 0
        else:
            cast(dict[Any, bytes], frame.points)[("car-b", "lidar")] = b""
        return RepairOutput()


@pytest.mark.parametrize("change", ["ego", "agent", "times", "points"])
def test_a_method_that_changes_its_frame_in_place_is_refused(tmp_path: Path, change: str) -> None:
    """The frame is read-only: a pose reaches the model only by being returned."""
    with pytest.raises(RepairError, match="cannot change the frame it is given"):
        _build(tmp_path, _InPlace(change=change))
    # The parent's own mappings are untouched, so nothing it sends or records changed.
    ego, car = SE3.identity().translation(40.0, -6.0, 3.0), SE3.identity()
    poses: dict[str, SE3] = {"rsu": ego, "car-b": car}
    times = {"rsu": 100_000, "car-b": 100_000}
    points = {("car-b", "lidar"): b"\x00" * 16}
    frame = RepairInput("s", 100_000, "rsu", poses, times, (), points)
    with pytest.raises(RepairError, match="cannot change the frame it is given"):
        ActiveRepair(cast(Any, _InPlace(change=change)), {}).apply(frame)
    assert poses == {"rsu": ego, "car-b": car} and times == {"rsu": 100_000, "car-b": 100_000}
    assert points == {("car-b", "lidar"): b"\x00" * 16}


def test_a_stopped_run_sends_no_frame_a_method_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(monkeypatch, in_place=_InPlace)
    scenes, out = _world_scenes(tmp_path), tmp_path / "predictions"
    report = _run(scenes, out, repaired=True, name="in-place")
    assert report.status == "partial" and report.exit_code == 3
    assert report.reason is not None and report.reason.startswith("repair_error: ")
    assert "cannot change the frame it is given" in report.reason
    assert sent(out, "frame") == []  # the ego's pose never left the parent changed
    assert not (out / "r1" / "perturbed" / "world" / "repair.json").exists()


def test_a_method_cannot_change_what_it_returned_after_the_check() -> None:
    world = _world()
    shared: dict[str, SE3] = {}

    @dataclass
    class _Reuses(_Echo):
        def repair(self, frame: RepairInput, options: Mapping[str, str]) -> RepairOutput:
            shared.clear()
            shared["cav"] = frame.poses["cav"].translation(0.0, 0.0, 0.0)
            return RepairOutput(shared)

    active = ActiveRepair(cast(Any, _Reuses()), {})
    frame = _frame(world, _true(world, "cav"))
    sent_poses = active.apply(frame)
    shared["ego"] = SE3.identity()  # after the parent checked it
    assert set(active.frames[0].output.poses) == {"cav"} and set(sent_poses) == {"ego", "cav"}
    assert sent_poses["ego"] == frame.poses["ego"]


# --- runs, cache, provenance, sweeps, Slurm ----------------------------------------------


def _world_scenes(tmp_path: Path) -> Path:
    """The two-agent world as a scene on disk: two samples, the same sweep at each."""
    world = _world()
    times = (0, 100_000)

    def track(agent_id: str) -> tuple[StampedPose, ...]:
        return tuple(StampedPose(t, _true(world, agent_id)) for t in times)

    agents = tuple(Agent(name, AgentType.VEHICLE, track(name)) for name in ("ego", "cav"))
    clouds = tuple(
        PointCloud(agent_id, "lidar", t, len(data) // 16, data)
        for agent_id, data in (("ego", _sweep(world, "ego")), ("cav", _sweep(world, "cav")))
        for t in times
    )
    clock = Clock("us", "synthetic ray-cast world of the repair tests")
    scene = Scene(SCHEMA_VERSION, "world", "world", clock, agents, _sensors(), (), (), clouds, ())
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / "world")
    return scenes


def _run(
    scenes: Path,
    out: Path,
    *,
    repaired: bool,
    force: bool = False,
    name: str = BEV_GRID_SEARCH,
    options: tuple[tuple[str, str], ...] = (),
    cache: bool = True,
    agents: tuple[str, ...] | None = None,
) -> BatchReport:
    run_options = RunOptions(
        model="default",
        agent_ids=agents,
        perturbation=load_perturbation(FAULT),
        repair=RepairSelection(name, options) if repaired else None,
        force=force,
        cache=cache,
    )
    return run_batch(
        load_manifest(FAKE),
        scenes,
        out,
        "r1",
        run_options,
        created_utc=CREATED,
        parent_env=run_env(),
    )


def test_a_repaired_run_sends_corrected_poses_and_records_the_repair(tmp_path: Path) -> None:
    scenes, out = _world_scenes(tmp_path), tmp_path / "predictions"
    report = _run(scenes, out, repaired=True)
    assert report.status == "complete", report.reason
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None
    assert provenance["repair"] == {
        "name": BEV_GRID_SEARCH,
        "version": "1",
        "options": BevGridSearch().check_options({}),
    }
    true = _true(_world(), "cav")
    frames = sent(out, "frame")
    assert len(frames) == 2
    for message in frames:
        cav = cast(dict[str, float], message["poses"]["cav"])
        assert abs(cav["tx"] - true.tx) <= CELL + 1e-6 and abs(cav["ty"] - true.ty) <= CELL + 1e-6
    folder = out / "r1" / "perturbed" / "world"
    assert (folder / "frames.json").is_file()
    document = cast(dict[str, Any], json.loads((folder / "repair.json").read_text("utf-8")))
    assert document["format"] == "coperceive-repair-diagnostics"
    assert document["ego_agent_id"] == "ego" and document["repair"] == provenance["repair"]
    for frame in document["frames"]:
        (agent,) = frame["agents"]
        assert agent["agent_id"] == "cav" and agent["changed"] is True
        assert agent["error_before"]["xy_m"] == pytest.approx(math.hypot(1.2, 0.8))
        assert agent["error_after"]["xy_m"] <= CELL * math.sqrt(2.0) + 1e-6
    # Only a job spec names a repair in a capsule, and this run was not planned: no capsule.
    request = CapsuleRequest(run_id="r1", scenes_root=scenes, predictions_root=out)
    with pytest.raises(ReproError, match="No job spec for run r1"):
        export_capsule(request)
    with pytest.raises(ReproError, match="was made with --repair"):
        export_capsule(replace(request, allow_no_job_spec=True))


def test_a_repaired_run_never_reuses_a_cache_filled_without_repair(tmp_path: Path) -> None:
    scenes, out = _world_scenes(tmp_path), tmp_path / "predictions"
    assert _run(scenes, out, repaired=False).frames_run == 2
    repaired = _run(scenes, out, repaired=True, force=True)
    assert repaired.cache_hits == 0 and repaired.frames_run == 2
    again = _run(scenes, out, repaired=True, force=True)  # the cache does answer its own key
    assert again.cache_hits == 1 and again.frames_run == 0


def _repair_json(out: Path) -> dict[str, Any] | None:
    path = out / "r1" / "perturbed" / "world" / "repair.json"
    return cast(dict[str, Any], json.loads(path.read_text("utf-8"))) if path.is_file() else None


def test_repair_json_never_describes_another_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run folder's cache holds one entry per scene; --no-cache runs leave it as it is."""
    scenes, out = _world_scenes(tmp_path), tmp_path / "predictions"
    other = (("window_m", "1.6"),)
    first = _run(scenes, out, repaired=True)
    assert first.repair_missing == () and _repair_json(out) is not None
    plain = _run(scenes, out, repaired=False, force=True)
    assert plain.frames_run == 2 and _repair_json(out) is None  # a run without --repair
    assert _run(scenes, out, repaired=True, force=True).cache_hits == 0  # caches the defaults
    _run(scenes, out, repaired=True, force=True, options=other, cache=False)
    written = _repair_json(out)
    assert written is not None and written["repair"]["options"]["window_m"] == "1.6"
    # The defaults again, answered from the cache: the file of the window_m=1.6 run is
    # removed, not kept beside a run.json that names other options.
    back = _run(scenes, out, repaired=True, force=True)
    assert back.cache_hits == 1 and back.repair_missing == ("world",)
    assert _repair_json(out) is None
    # The file of the same repair is kept when the cache answers.
    assert _run(scenes, out, repaired=True, force=True, cache=False).cache_hits == 0
    computed = _repair_json(out)
    kept = _run(scenes, out, repaired=True, force=True)
    assert kept.cache_hits == 1 and kept.repair_missing == ()
    assert computed is not None and _repair_json(out) == computed
    # The same repair for other agents: their corrections do not describe the cached boxes.
    _run(scenes, out, repaired=True, force=True, cache=False, agents=("ego",))
    assert _repair_json(out) is not None
    whole = _run(scenes, out, repaired=True, force=True)
    assert whole.cache_hits == 1 and whole.repair_missing == ("world",)
    assert _repair_json(out) is None
    # model run says so in one line per scene.
    _run(scenes, out, repaired=True, force=True, options=other, cache=False)
    capsys.readouterr()
    repaired = ("--perturb", FAULT, "--force", "--repair", BEV_GRID_SEARCH)
    main(model_run(FAKE, scenes, out, "--model", "default", *repaired))
    printed = capsys.readouterr().out
    assert "scene world: no repair.json: its boxes came from the cache" in printed
    assert _repair_json(out) is None


def test_a_run_written_with_another_repair_is_not_added_to_without_force(
    tmp_path: Path,
) -> None:
    """Without --force its finished scenes would be skipped, then recorded as repaired."""
    scenes, out = _world_scenes(tmp_path), tmp_path / "predictions"
    assert _run(scenes, out, repaired=False).status == "complete"
    with pytest.raises(BatchError, match="'r1' was written without --repair, and this run is"):
        _run(scenes, out, repaired=True)
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None and "repair" not in provenance
    assert not (out / "r1" / "perturbed" / "world" / "repair.json").exists()
    assert _run(scenes, out, repaired=True, force=True).status == "complete"
    with pytest.raises(BatchError, match="'r1' was written with the repair .*without --repair"):
        _run(scenes, out, repaired=False)
    with pytest.raises(BatchError, match="Use --force to run its scenes again"):
        _run(scenes, out, repaired=True, options=(("window_m", "1.6"),))
    same = _run(scenes, out, repaired=True, options=(("window_m", "2"),))  # the same options
    assert same.skipped == ("world",)


def test_model_run_takes_repair_and_refuses_what_cannot_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenes, out = _world_scenes(tmp_path), tmp_path / "predictions"
    repaired = ("--perturb", FAULT, "--repair", BEV_GRID_SEARCH)
    for model, extra, message in (
        ("default", ("--repair", BEV_GRID_SEARCH), "--repair needs --perturb"),
        ("default", ("--perturb", FAULT, "--repair", "nope"), "no repair method named 'nope'"),
        ("default", ("--repair-option", "cell_m=1"), "--repair-option needs --repair NAME"),
        (
            "default",
            (*repaired, "--repair-option", "cell_m=0"),
            "cell_m='0' must be a number from 0.05 to 5",
        ),
        ("known-answer", repaired, "reads lidar data"),
    ):
        with pytest.raises(SystemExit) as stopped:
            main(model_run(FAKE, scenes, out, "--model", model, *extra))
        assert stopped.value.code == 1
        assert message in capsys.readouterr().err
        assert not (out / "r1").exists()
    main(model_run(FAKE, scenes, out, "--model", "default", *repaired))
    printed = capsys.readouterr().out
    assert f"repair {BEV_GRID_SEARCH}: corrections and pose errors in " in printed
    assert (out / "r1" / "perturbed" / "world" / "repair.json").is_file()


ODD = (
    ("space", "a b"),
    ("quote", 'it\'s "q"'),
    ("dollar", "$HOME"),
    ("tick", "`id`"),
    ("dash", "-5"),
    ("accent", "naïve – ü"),
)


def test_the_slurm_script_passes_the_repair_through_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(monkeypatch, echo_test=_Echo)
    scene = replace(cooperative_scene(), scene_id="coop")
    scenes, out = tmp_path / "scenes", tmp_path / "predictions"
    write_scene(scene, scenes / "coop")
    manifest = load_manifest(FAKE)
    selection = RepairSelection("echo-test", ODD)
    plan = plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=scenes,
        scenes={"coop": scene},
        run_id="r1",
        out_root=out,
        options=RunOptions(perturbation=NOISE, repair=selection),
        python=Path("/opt/venv/bin/python"),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template="/scratch/$USER/$SLURM_JOB_ID",
    )
    (line,) = [text for text in plan.script.splitlines() if " -m coperceive model run " in text]
    words = [word.replace("$STAGING", "0") for word in shlex.split(line)]
    assert repair_selection(run_arguments(words[words.index("run") + 1 :])) == selection
    files = write_plan_files(plan, out, "r1")
    assert files.job_spec is not None and files.job_spec_note == ""
    job = cast(dict[str, Any], json.loads(files.job_spec.read_text(encoding="utf-8")))
    assert job["repair"] == {
        "name": "echo-test",
        "version": "0",
        "options": [{"name": name, "value": value} for name, value in sorted(ODD)],
        "given": [{"name": name, "value": value} for name, value in ODD],
    }
    if shutil.which("bash") is not None:
        done = subprocess.run(["bash", "-n", str(files.script)], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr


def test_the_slurm_run_line_writes_the_repair_before_the_feature_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One fixed order of the job line's words: the fault, the repair, then the capture."""
    _register(monkeypatch, echo_test=_Echo)
    scene = replace(cooperative_scene(), scene_id="coop")
    scenes, out = tmp_path / "scenes", tmp_path / "predictions"
    write_scene(scene, scenes / "coop")
    manifest = load_manifest(FAKE)
    options = RunOptions(
        perturbation=NOISE,
        repair=RepairSelection("echo-test", (("window", "2"),)),
        capture_features=True,
        capture_max_bytes=500000,
    )
    plan = plan_sbatch(
        manifest,
        select_model(manifest, "default"),
        scenes_root=scenes,
        scenes={"coop": scene},
        run_id="r1",
        out_root=out,
        options=options,
        python=Path("/opt/venv/bin/python"),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template="/scratch/$USER/$SLURM_JOB_ID",
    )
    (line,) = [text for text in plan.script.splitlines() if " -m coperceive model run " in text]
    words = shlex.split(line)
    assert words[words.index("--perturb") :] == [
        "--perturb",
        NOISE.canonical(),
        "--repair=echo-test",
        "--repair-option=window=2",
        "--capture-features",
        "--capture-max-bytes",
        "500000",
    ]


def test_a_sweep_repairs_every_cell_and_records_the_method(tmp_path: Path) -> None:
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    options = SweepOptions(
        manifest=load_manifest(FAKE),
        scenes=scenes,
        out=tmp_path / "sweep",
        run_id="sweep",
        grid=load_grid("pose_noise_xy: [0.5]\nseeds: [1]"),
        evals=(default_eval(),),
        model="default",
        repair=RepairSelection(BEV_GRID_SEARCH),
    )
    model = select_model(options.manifest, "default")
    (cell,) = options.grid.cells()
    run_id = run_id_for(options, model, cell.spec)
    assert run_id != run_id_for(replace(options, repair=None), model, cell.spec)
    run_sweep(options)
    text = (tmp_path / "sweep" / "sweep.json").read_text("utf-8")
    document = cast(dict[str, Any], json.loads(text))
    record = activate(RepairSelection(BEV_GRID_SEARCH), perturbed=True, modalities=("lidar",))
    assert document["repair"] == record.record()
    validate_schema(document, SCHEMA)
    provenance = read_run_meta(tmp_path / "sweep", run_id).provenance
    assert provenance is not None and provenance["repair"] == record.record()
    slurm = SlurmSettings(
        python=Path("/opt/venv/bin/python"),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template="/scratch/$USER/$SLURM_JOB_ID",
    )
    (files,) = emit_slurm_files(replace(options, slurm=slurm, out=tmp_path / "jobs"))
    assert f"--repair={BEV_GRID_SEARCH}" in files.script.read_text(encoding="utf-8")
    assert files.job_spec is not None
    job = JobSpec.from_json(json.loads(files.job_spec.read_text(encoding="utf-8")))
    assert job.repair is not None and job.repair.record() == record.record()


def _model_run_words(script: Path) -> list[str]:
    """The arguments of a script's ``model run``, split as the shell splits its line."""
    lines = script.read_text(encoding="utf-8").splitlines()
    (line,) = [text for text in lines if " -m coperceive model run " in text]
    words = [word.replace("$STAGING", "0") for word in shlex.split(line)]
    return words[words.index("run") + 1 :]


def test_every_task_of_a_sweeps_job_array_runs_its_cell_with_the_same_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A task's ``model run`` line, with the run id and the arguments of its task map put in,
    parses to exactly the arguments of its cell's own script, the repair words and their odd
    option values included. The arguments the tasks share hold no fault spec of their own."""
    _register(monkeypatch, echo_test=_Echo)
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    selection = RepairSelection("echo-test", ODD)
    slurm = SlurmSettings(
        python=Path("/opt/venv/bin/python"),
        logs_dir=tmp_path / "logs",
        results_dir=tmp_path / "results",
        partition="test-partition",
        scratch_template="/scratch/$USER/$SLURM_JOB_ID",
    )
    options = SweepOptions(
        manifest=load_manifest(FAKE),
        scenes=scenes,
        out=tmp_path / "cells",
        run_id="sweep",
        grid=load_grid("pose_noise_xy: [0.0, 0.5]\nseeds: [1]"),
        evals=(default_eval(),),
        model="default",
        slurm=slurm,
        repair=selection,
    )
    cells = {
        files.script.stem: _model_run_words(files.script) for files in emit_slurm_files(options)
    }
    arrayed = replace(options, out=tmp_path / "array", slurm=replace(slurm, array_limit=2))
    emission = plan_slurm_array(arrayed)
    script = write_slurm_array(arrayed, emission)[0]
    assert emission.plan.array is not None
    tasks = emission.plan.array.tasks
    assert sorted(task.run_id for task in tasks) == sorted(cells)
    shared = _model_run_words(script)
    assert not any(word.startswith("--perturb") for word in shared)
    for task in tasks:
        words: list[str] = []
        for word in shared:
            if word == "${CELL_ARGV[@]}":
                words.extend(task.argv)
            else:
                words.append(task.run_id if word == "$RUN_ID" else word)
        parsed = run_arguments(words)
        assert repair_selection(parsed) == selection
        assert parsed == run_arguments(cells[task.run_id])
    if shutil.which("bash") is not None:
        done = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr


def test_an_array_whose_tasks_bring_no_fault_spec_is_refused_with_a_repair(tmp_path: Path) -> None:
    scene = replace(cooperative_scene(), scene_id="coop")
    write_scene(scene, tmp_path / "scenes" / "coop")
    manifest = load_manifest(FAKE)
    tasks = (ArrayTask("a", ("--perturb=seed=0",)), ArrayTask("b", ("--force",)))
    with pytest.raises(SlurmError, match="--repair needs --perturb"):
        plan_sbatch(
            manifest,
            select_model(manifest, "default"),
            scenes_root=tmp_path / "scenes",
            scenes={"coop": scene},
            run_id="r1",
            out_root=tmp_path / "out",
            options=RunOptions(repair=RepairSelection(BEV_GRID_SEARCH)),
            python=Path("/opt/venv/bin/python"),
            logs_dir=tmp_path / "logs",
            results_dir=tmp_path / "results",
            partition="test-partition",
            scratch_template="/scratch/$USER/$SLURM_JOB_ID",
            array=ArrayJob(tasks, 1),
        )


def test_the_sweep_command_writes_the_repair_into_both_of_its_slurm_forms(
    tmp_path: Path,
) -> None:
    """Through the command's own parser and Slurm settings: every per-cell script and the job
    array's shared ``model run`` line carry the repair words, each once, and every task of
    the array brings its cell's fault."""
    repair_args = ("--repair", BEV_GRID_SEARCH, "--repair-option", "cell_m=0.5")
    selection = RepairSelection(BEV_GRID_SEARCH, (("cell_m", "0.5"),))
    grid = "pose_noise_xy: [0.0, 1.0]"
    per_cell = tmp_path.resolve() / "per-cell"
    write_coop(per_cell)
    main(sweep_argv(per_cell, grid, *repair_args))
    scripts = sorted((per_cell / "out" / ".slurm").glob("*.sbatch"))
    assert len(scripts) == 2
    for script in scripts:
        assert repair_selection(run_arguments(_model_run_words(script))) == selection
    arrayed = tmp_path.resolve() / "array"
    write_coop(arrayed)
    main(sweep_argv(arrayed, grid, "--slurm-array", *repair_args))
    slurm = arrayed / "out" / ".slurm"
    shared = _model_run_words(slurm / "job.array.sbatch")
    assert [word for word in shared if word.startswith("--repair")] == [
        f"--repair={BEV_GRID_SEARCH}",
        "--repair-option=cell_m=0.5",
    ]
    tasks = read_array_task_map((slurm / "job.array.tasks.txt").read_text(encoding="utf-8"))
    assert len(tasks) == 2
    assert all(task.argv[0].startswith("--perturb=") for task in tasks)


def test_a_cell_run_id_follows_the_checked_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same options in another spelling give the same id; a new method version another."""
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    options = SweepOptions(
        manifest=load_manifest(FAKE),
        scenes=scenes,
        out=tmp_path / "sweep",
        run_id="sweep",
        grid=load_grid("pose_noise_xy: [0.5]\nseeds: [1]"),
        evals=(default_eval(),),
        model="default",
        repair=RepairSelection(BEV_GRID_SEARCH, (("window_m", "2"),)),
    )
    model = select_model(options.manifest, "default")
    (cell,) = options.grid.cells()
    first = run_id_for(options, model, cell.spec)
    spelled = RepairSelection(BEV_GRID_SEARCH, (("window_m", "2.0"),))
    assert run_id_for(replace(options, repair=spelled), model, cell.spec) == first
    defaults = replace(options, repair=RepairSelection(BEV_GRID_SEARCH))
    assert run_id_for(defaults, model, cell.spec) == first  # window_m=2 is the default

    @dataclass
    class _Newer(_Echo):
        version: str = "1"

    _register(monkeypatch, echo_test=_Echo)
    package = replace(options, repair=RepairSelection("echo-test"))
    older = run_id_for(package, model, cell.spec)
    _register(monkeypatch, echo_test=_Newer)
    assert run_id_for(package, model, cell.spec) != older
