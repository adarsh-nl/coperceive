# SPDX-License-Identifier: Apache-2.0
"""Synthetic runs for the communication budget: two scenes, three scored frames of ``ego``.

``one`` has frames at 0 us (car-b and rsu are there) and 100000 us (car-b is there); ``two``
has one frame at 0 us in which ego is alone. Ground truth of the fused output: A and B in both
frames of ``one``, D (seen by car-b only) in the first, A in ``two``: six boxes. Every run finds
some of them and nothing else, so its AP is the found boxes over six. Every number is made up.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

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
from coperceive.models.transmitted import FrameSizes, SceneSizes, TransmittedStore
from coperceive.se3 import SE3
from coperceive.store import write_scene

T0, T1 = 0, 100_000
CAR = (4.0, 2.0, 1.5)
A, B, D = (10.0, 0.0), (20.0, 0.0), (30.0, 20.0)
Find = tuple[str, int, tuple[float, float]]
ALL: tuple[Find, ...] = (
    *(("one", T0, A), ("one", T0, B), ("one", T0, D)),
    *(("one", T1, A), ("one", T1, B), ("two", T0, A)),
)
POSES = {
    "one": {"ego": (T0, T1), "car-b": (T0, T1), "rsu": (T0,)},
    "two": {"ego": (T0,), "car-b": (T1,)},
}
# Points per sweep. All lie in D: the ground truth of a fused output keeps a box that only
# another agent annotates when a point of the connected agents is in it.
POINTS = {
    **{("one", "ego", T0): 9, ("one", "ego", T1): 9, ("two", "ego", T0): 9},
    **{("one", "car-b", T0): 3, ("one", "car-b", T1): 5, ("one", "rsu", T0): 2},
}
# The boxes each agent of the late-fusion run found on its own.
SINGLE = {
    **{("one", "car-b", T0): (A, B), ("one", "car-b", T1): (A,), ("one", "rsu", T0): (B,)},
    **{("one", "ego", T0): (A, B), ("one", "ego", T1): (A,), ("two", "ego", T0): (A,)},
}


def scene(
    name: str,
    *,
    poses: Mapping[str, Sequence[int]] | None = None,
    shift: float = 0.0,
    points_at: tuple[float, float] = D,
    pose: SE3 | None = None,
    intensity: float = 1.0,
) -> Scene:
    """``shift`` moves ego's box A; ``poses`` replaces the pose times, and an agent then has no
    box or sweep at a time without a pose; ``points_at`` moves every point; ``pose`` is the pose
    of every agent; ``intensity`` is that of every point."""
    identity = SE3.identity()
    times = POSES[name] if poses is None else poses
    agents = tuple(
        Agent(
            agent_id,
            AgentType.INFRASTRUCTURE if agent_id == "rsu" else AgentType.VEHICLE,
            tuple(StampedPose(t, pose or identity) for t in at),
        )
        for agent_id, at in times.items()
    )
    cars = [("ego", t, "a", (A[0] + shift, A[1])) for t in POSES[name]["ego"]]
    if name == "one":
        cars += [("ego", t, "b", B) for t in (T0, T1)]
        cars += [("car-b", T0, "d", D)]
    annotations = tuple(
        Annotation(agent, t, track, "car", (x, y, 0.0), CAR, identity, None, BoxFrame.WORLD)
        for agent, t, track, (x, y) in cars
        if t in times[agent]
    )
    sensors = tuple(Sensor("top", a, Modality.LIDAR, identity) for a in times)
    clouds = tuple(
        PointCloud(
            agent, "top", t, n, struct.pack(f"<{n * 4}f", *((*points_at, 0.0, intensity) * n))
        )
        for (where, agent, t), n in POINTS.items()
        if where == name and t in times[agent]
    )
    clock, objects = Clock("us", "synthetic budget scene"), shared_objects(annotations)
    return Scene(
        SCHEMA_VERSION, name, "world", clock, agents, sensors, annotations, objects, clouds
    )


def write_scenes(root: Path, names: Sequence[str] = ("one", "two"), **change: Any) -> None:
    for name in names:
        write_scene(scene(name, **change), root / name)
        (root / name / "COMPLETE.json").write_text("{}\n", encoding="utf-8")


def provenance(checkpoint: str = "a", bits: int | None = None, **more: object) -> dict[str, Any]:
    path = f"/scratch/{checkpoint}.zip"
    options: dict[str, object] = {"checkpoint": path, "score_threshold": 0.1}
    if bits is not None:
        options["transmit_bits"] = bits
    return {
        "plugin": "fake",
        "plugin_version": "0.0.1",
        "model": "default",
        "manifest_sha256": "0" * 64,
        "options": options,
        "checkpoint": {"path": path, "size": 1, "mtime_ns": 0, "md5": checkpoint * 32},
        "status": "complete",
        "reason": None,
        "completed_scenes": ["one", "two"],
        **more,
    }


def write_boxes(
    root: Path,
    run_id: str,
    found: Sequence[Find],
    *,
    single: Mapping[tuple[str, str, int], Sequence[tuple[float, float]]] | None = None,
    receiver: str = "ego",
    recorded: Mapping[str, object] | None = None,
    categories: tuple[str, ...] = ("car",),
    score: float = 0.9,
    fused: bool = True,
    frame: BoxFrame = BoxFrame.WORLD,
    yaw_deg: float = 0.0,
) -> None:
    turn = SE3.from_rpy_deg(0.0, 0.0, yaw_deg)
    outputs = [("fused", where, receiver, t, xy) for where, t, xy in found] if fused else []
    outputs += [("single", *key, xy) for key, boxes in (single or {}).items() for xy in boxes]
    rows = [
        PredictionBox(s, agent, source, t, "car", score, None, (x, y, 0.0), CAR, turn, frame)
        for source, s, agent, t, (x, y) in outputs
    ]
    sources = (("fused", "cooperative"), ("single", "own sensors"))
    created = "2026-12-22T00:00:00Z"
    meta = RunMeta(run_id, "hand model", "constant", categories, sources, created, None, recorded)
    write_run(root / "predictions", run_id, meta, rows, force=True, scene_ids=("one", "two"))


def write_sizes(
    root: Path, run_id: str, size: int, bits: Mapping[str, int], layers: Sequence[str] = ("fused",)
) -> None:
    """``size`` bytes from every other agent there, stored and listed as ``model run`` does."""
    run_dir = root / "predictions" / run_id
    store = TransmittedStore(run_dir, None)
    for name, width in bits.items():
        frames = tuple(
            FrameSizes(t, "ego", {a: size for a in ("car-b", "rsu") if t in POSES[name].get(a, ())})
            for t in POSES[name]["ego"]
        )
        store.put(SceneSizes(name, width, tuple(layers), frames))
    edit_run(root, run_id, transmitted_features=store.provenance())


def edit_run(root: Path, run_id: str, **changes: object) -> None:
    path = root / "predictions" / run_id / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["provenance"] = {**(document.get("provenance") or {}), **changes}
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def evaluate(root: Path, run_id: str, *flags: str) -> None:
    main(["eval", "run", run_id, "--root", str(root), *flags])


def feature_run(
    root: Path,
    run_id: str,
    size: int,
    bits: int,
    found: int,
    *,
    checkpoint: str = "a",
    **more: object,
) -> None:
    write_boxes(root, run_id, _found(found), recorded=provenance(checkpoint, bits, **more))
    write_sizes(root, run_id, size, {"one": bits, "two": bits})
    evaluate(root, run_id)


def _found(count: int) -> tuple[Find, ...]:
    """``count`` of the six boxes, the one of ``two`` among them."""
    return (*ALL[: count - 1], ALL[-1])


def write_set(root: Path) -> None:
    """Four widths-and-checkpoint runs with features, one late, one early, one single agent."""
    write_scenes(root)
    feature_run(root, "mid-32", 400, 32, 6)
    feature_run(root, "mid-8", 100, 8, 5)
    feature_run(root, "mid-2", 25, 2, 3)
    feature_run(root, "other-8", 1000, 8, 4, checkpoint="b")
    write_boxes(root, "late", _found(4), single=SINGLE, recorded=provenance("c"))
    write_boxes(root, "early", _found(5), recorded=provenance("d"))
    write_boxes(root, "alone", _found(2), recorded=provenance("e", agents=["ego"]))
    for run_id in ("late", "early", "alone"):
        evaluate(root, run_id)


ODD_RUNS = ("odd-fault", "odd-mapped", "odd-unsized")


def write_odd_set(root: Path) -> None:
    """Three more runs, to be compared with one another only, that need words beside their
    numbers: one with a fault spec, one scored under another evaluation preset than the other
    two, and one without transmitted sizes, whose payload the user says is features."""
    feature_run(root, "odd-fault", 100, 8, 5)
    feature_run(root, "odd-mapped", 25, 2, 3)
    write_boxes(root, "odd-unsized", _found(5), recorded=provenance("d"))
    names = ("", "-mapped", "")
    for run_id, name in zip(ODD_RUNS, names, strict=True):
        evaluate(root, run_id, "--preset", f"griffin-25m-acceptance-iou{name}-v1")
    edit_run(root, "odd-fault", perturbation={"seed": 1, "pose_noise_xy": 0.4})
