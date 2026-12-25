# SPDX-License-Identifier: Apache-2.0
"""A synthetic contribution run set for the viewer's tests (routes and browser).

One scene, ``hand``: an ego, a cooperating car ``car-b`` with a pose at both sample times
and a roadside unit ``rsu`` with a pose at the first one only. The ego's ground truth is
three cars, A, B and C, at both times. The clean run and one run per left-out agent are
written as ``model run`` leaves them and evaluated; ``write_set`` then writes the document
of ``coperceive eval contribution report`` beside the clean run, where the viewer reads it.
Without car-b, at 0 us, box B is lost, C moved 1 m and a false positive Y gained; without
rsu, the false positive X is lost at 0 us and C at 100000 us (where rsu has no pose).
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from coperceive.cli import main
from coperceive.diagnostics import shared_objects
from coperceive.evaluation.contribution import drop_spec
from coperceive.evaluation.predictions import PredictionBox, RunMeta, write_run
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    Scene,
    StampedPose,
)
from coperceive.models.spec import load_manifest, manifest_sha256
from coperceive.se3 import SE3
from coperceive.store import write_scene

from tests.fake_model_plugin import MANIFEST

SCENE = "hand"
CLEAN = "clean"
RUNS = {"car-b": "clean-without-car-b", "rsu": "clean-without-rsu"}
T0, T1 = 0, 100_000
CAR = (4.0, 2.0, 1.5)
A, B, C, C_MOVED = (10.0, 0.0), (20.0, 0.0), (30.0, 0.0), (31.0, 0.0)
X, Y = (0.0, 50.0), (0.0, -50.0)  # no ground truth there: false positives
AT_T1 = [(T1, A, 0.9), (T1, B, 0.8), (T1, C, 0.7)]
BOXES = {
    CLEAN: [(T0, A, 0.9), (T0, B, 0.8), (T0, C, 0.7), (T0, X, 0.6), *AT_T1],
    RUNS["car-b"]: [(T0, A, 0.9), (T0, C_MOVED, 0.7), (T0, X, 0.6), (T0, Y, 0.5), *AT_T1],
    RUNS["rsu"]: [(T0, A, 0.9), (T0, B, 0.8), (T0, C, 0.7), (T1, A, 0.9), (T1, B, 0.8)],
}
POSES = {"ego": ((T0, T1), 0.0), "car-b": ((T0, T1), 30.0), "rsu": ((T0,), -30.0)}


def scene() -> Scene:
    identity = SE3.identity()
    kinds = {"ego": AgentType.VEHICLE, "car-b": AgentType.VEHICLE}
    agents = tuple(
        Agent(
            name,
            kinds.get(name, AgentType.INFRASTRUCTURE),
            tuple(StampedPose(t, identity.translation(0.0, y, 0.0)) for t in times),
        )
        for name, (times, y) in POSES.items()
    )
    annotations = tuple(
        Annotation("ego", t, name, "car", (x, y, 0.0), CAR, identity, None, BoxFrame.WORLD)
        for t in (T0, T1)
        for name, (x, y) in (("a", A), ("b", B), ("c", C))
    )
    clock = Clock("us", "synthetic contribution scene")
    objects = shared_objects(annotations)
    return Scene(SCHEMA_VERSION, SCENE, "world", clock, agents, (), annotations, objects)


def _provenance(dropped: str | None) -> dict[str, object]:
    out: dict[str, object] = {
        "plugin": "fake",
        "plugin_version": "0.0.1",
        "model": "default",
        "manifest_sha256": manifest_sha256(load_manifest(MANIFEST)),
        "options": {"checkpoint": "weights.pth"},
        "checkpoint": {"path": "weights.pth", "size": 1, "mtime_ns": 0, "md5": "a" * 32},
        "status": "complete",
        "reason": None,
        "completed_scenes": [SCENE],
    }
    if dropped is not None:
        out["perturbation"] = drop_spec(dropped).to_json()
    return out


def _frames(dropped: str) -> dict[str, object]:
    """``frames.json`` as `model run` writes it: per ego pose time, the agents with a pose."""
    frames = [
        {
            "time_us": t,
            "agents": [
                {"agent_id": name, "present": name != dropped}
                for name, (times, _y) in POSES.items()
                if t in times
            ],
        }
        for t in POSES["ego"][0]
    ]
    return {"ego_agent_id": "ego", "frames": frames}


def _run(root: Path, run_id: str, dropped: str | None) -> None:
    predictions = root / "predictions"
    sources = (("fused", "cooperative"), ("single", "own sensors"))
    meta = RunMeta(run_id, "hand fusion 1.0", "constant", ("car",), sources, "2026-12-22T00:00:00Z")
    at, turn = BoxFrame.WORLD, SE3.identity()
    rows = [
        PredictionBox(SCENE, "ego", "fused", t, "car", s, None, (x, y, 0.0), CAR, turn, at)
        for t, (x, y), s in BOXES[run_id]
    ]
    write_run(predictions, run_id, replace(meta, provenance=_provenance(dropped)), rows)
    if dropped is not None:
        path = predictions / run_id / "perturbed" / SCENE / "frames.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(_frames(dropped)), encoding="utf-8")
    main(["eval", "run", run_id, "--root", str(root)])


def write_set(root: Path, csv_path: Path) -> Path:
    """The scene and the evaluated runs under ``root``, the document beside the clean run
    (returned) and the report's table at ``csv_path``."""
    write_scene(scene(), root / SCENE)
    (root / SCENE / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    _run(root, CLEAN, None)
    for agent_id, run_id in RUNS.items():
        _run(root, run_id, agent_id)
    document = root / "predictions" / CLEAN / "contribution.json"
    report = ["eval", "contribution", "report", CLEAN, *RUNS.values(), "--root", str(root)]
    main([*report, "--manifest", str(MANIFEST), "--json", str(document), "--csv", str(csv_path)])
    return document
