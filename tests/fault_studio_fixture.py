# SPDX-License-Identifier: Apache-2.0
"""A synthetic scene and evaluated runs for the fault studio's browser test.

Scene ``studio``: the ego ``car-1`` at the origin, ``car-2`` 10 m ahead along world +x and
a roadside unit ``rsu`` 20 m to the left, each with one LiDAR ``lidar`` 1.5 m up and a sweep
of four points at each of the three samples. The ego's ground truth is one car 15 m ahead.
Run ``clean`` has no fault spec and run ``faulted`` a pose offset on car-2; both are written
as ``model run`` leaves them and evaluated. Run ``late`` has a latency of every cooperating
agent, a fault that fits any scene. Run ``stopped`` has another offset on car-2 and is partial.
Run ``repaired`` is a day newer than the others and has the faults of ``faulted`` and a repair.
Scene ``studio-b`` has the ego ``car-1`` and ``car-3`` but no ``car-2``, for faults that belong
to the scene they were set on, and no run. Every number is made up for the test.
"""

from __future__ import annotations

import struct
from dataclasses import replace
from pathlib import Path

from coperceive.cli import main
from coperceive.diagnostics import shared_objects
from coperceive.evaluation.predictions import PredictionBox, RunMeta, write_run
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.robustness.spec import load_perturbation
from coperceive.se3 import SE3
from coperceive.store import write_scene

SCENE = "studio"
OTHER_SCENE = "studio-b"
TIMES = (0, 100_000, 200_000)
CLEAN, FAULTED, LATE, STOPPED = "clean", "faulted", "late", "stopped"
REPAIRED = "repaired"
REPAIR: dict[str, object] = {
    "name": "bev-grid-search",
    "version": "1",
    "options": {"cell_m": "0.4"},
}
FAULT = '{"agents": {"car-2": {"pose_offset_x": 1.0}}, "seed": 0}'
LATE_FAULT = "latency_ms=100,seed=0"
STOPPED_FAULT = '{"agents": {"car-2": {"pose_offset_x": 3.0}}, "seed": 0}'
CAR = (4.0, 2.0, 1.5)
PLACES = {"car-1": (0.0, 0.0, AgentType.VEHICLE), "car-2": (10.0, 0.0, AgentType.VEHICLE)}
PLACES["rsu"] = (0.0, 20.0, AgentType.INFRASTRUCTURE)
OTHER_PLACES = {"car-1": (0.0, 0.0, AgentType.VEHICLE), "car-3": (5.0, 5.0, AgentType.VEHICLE)}


def _sweep(agent_id: str, time_us: int) -> PointCloud:
    values: list[float] = []
    for i in range(4):
        values += [2.0 + i, -1.0 + 0.5 * i + time_us / 1e6, -1.0 + 0.1 * i, 0.5]
    return PointCloud(agent_id, "lidar", time_us, 4, struct.pack("<16f", *values))


def _poses(x: float, y: float) -> tuple[StampedPose, ...]:
    return tuple(StampedPose(t, SE3.identity().translation(x, y, 0.0)) for t in TIMES)


def scene(scene_id: str, places: dict[str, tuple[float, float, AgentType]]) -> Scene:
    agents = tuple(Agent(name, kind, _poses(x, y)) for name, (x, y, kind) in places.items())
    mount = SE3.identity().translation(0.0, 0.0, 1.5)
    sensors = tuple(Sensor("lidar", name, Modality.LIDAR, mount) for name in places)
    turn = SE3.identity()
    annotations = tuple(
        Annotation("car-1", t, "a", "car", (15.0, 0.0, 0.0), CAR, turn, None, BoxFrame.WORLD)
        for t in TIMES
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=scene_id,
        world_frame="ENU",
        clock=Clock("us", "synthetic fault studio scene"),
        agents=agents,
        sensors=sensors,
        annotations=annotations,
        objects=shared_objects(annotations),
        point_clouds=tuple(_sweep(name, t) for name in places for t in TIMES),
    )


def _run(
    root: Path,
    run_id: str,
    fault: str | None = None,
    status: str = "complete",
    repair: dict[str, object] | None = None,
) -> None:
    provenance: dict[str, object] = {"plugin": "fake", "model": "default", "status": status}
    if fault is not None:
        provenance["perturbation"] = load_perturbation(fault).to_json()
    if repair is not None:
        provenance["repair"] = repair
    sources = (("fused", "cooperative"),)
    made = "2026-12-26T00:00:00Z" if repair is None else "2026-12-27T00:00:00Z"
    meta = RunMeta(run_id, "studio 1.0", "constant", ("car",), sources, made)
    x = 15.0 if fault is None or repair is not None else 15.5
    turn, at = SE3.identity(), BoxFrame.WORLD
    rows = [
        PredictionBox(SCENE, "car-1", "fused", t, "car", 0.9, None, (x, 0.0, 0.0), CAR, turn, at)
        for t in TIMES
    ]
    write_run(root / "predictions", run_id, replace(meta, provenance=provenance), rows)
    main(["eval", "run", run_id, "--root", str(root)])


def write_set(root: Path) -> None:
    """The two scenes and the first one's runs under ``root`` (the server's scenes root)."""
    for scene_id, places in ((SCENE, PLACES), (OTHER_SCENE, OTHER_PLACES)):
        write_scene(scene(scene_id, places), root / scene_id)
        (root / scene_id / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    _run(root, CLEAN)
    _run(root, FAULTED, FAULT)
    _run(root, REPAIRED, FAULT, repair=REPAIR)
    _run(root, LATE, LATE_FAULT)
    _run(root, STOPPED, STOPPED_FAULT, status="partial")
