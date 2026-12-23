# SPDX-License-Identifier: Apache-2.0
"""A synthetic scene whose first agent is a roadside unit, and the helpers that run the
tests' fake plugin over it, for the fault tests at the plugin boundary. The numbers are the
fixture contract; the tests quote them as literals.

* ``rsu``: infrastructure, static at ``(40, -6, 3)``. It is listed first.
* ``car-a``: vehicle, at ``(t / 100 ms, 0, 0)``. The first vehicle.
* ``car-b``: vehicle, at ``(10 + t / 100 ms, 5, 0)``.

Every agent has a pose at 0, 100, 200 and 300 ms, no rotation (``car-b`` can be given one),
and one LiDAR (``lidar``, mounted at the body origin) with a one-point sweep at each time
whose intensity is the index of the sample.

This module uses only names that exist in the release before the plugin contract, so the
whole-run tests of ``tests/test_fault_boundary_runs.py`` can be run against that release.
"""

from __future__ import annotations

import copy
import json
import os
import struct
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import yaml
from coperceive.diagnostics import shared_objects
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    Clock,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.models.batch import BatchReport, RunOptions, run_batch
from coperceive.models.spec import load_manifest
from coperceive.robustness.spec import PerturbationSpec
from coperceive.se3 import SE3
from coperceive.store import write_scene

from tests.fake_model_plugin import MANIFEST as FAKE

SCENE_ID = "rsu-first"
SECOND_SCENE_ID = "rsu-first-again"
TIMES = (0, 100_000, 200_000, 300_000)
CREATED = "2026-12-22T12:00:00Z"
NOISE = PerturbationSpec(seed=3, latency_frames=1, pose_noise_xy=0.5)


def rsu_first_scene(car_b: SE3 | None = None) -> Scene:
    """The scene. ``car_b`` is the rotation ``car-b`` is stored with (none by default)."""
    still = SE3.identity()
    turned = still if car_b is None else car_b
    agents = (
        Agent(
            "rsu",
            AgentType.INFRASTRUCTURE,
            tuple(StampedPose(t, still.translation(40.0, -6.0, 3.0)) for t in TIMES),
        ),
        Agent(
            "car-a",
            AgentType.VEHICLE,
            tuple(StampedPose(t, still.translation(t / 100_000, 0.0, 0.0)) for t in TIMES),
        ),
        Agent(
            "car-b",
            AgentType.VEHICLE,
            tuple(StampedPose(t, turned.translation(10.0 + t / 100_000, 5.0, 0.0)) for t in TIMES),
        ),
    )
    sensors = tuple(Sensor("lidar", agent.agent_id, Modality.LIDAR, still) for agent in agents)
    clouds = tuple(
        PointCloud(
            sensor.agent_id,
            "lidar",
            t,
            1,
            struct.pack("<4f", 1.0, 0.0, 0.0, float(TIMES.index(t))),
        )
        for sensor in sensors
        for t in TIMES
    )
    annotations = (
        Annotation("car-a", 0, "1", "car", (5.0, 0.0, 0.0), (4.0, 2.0, 1.5), SE3.identity()),
    )
    return Scene(
        SCHEMA_VERSION,
        SCENE_ID,
        "world",
        Clock("us", "synthetic fixture for the fault tests at the plugin boundary"),
        agents,
        sensors,
        annotations,
        shared_objects(annotations),
        clouds,
        (),
    )


def write_scenes(tmp_path: Path, *, twice: bool = False) -> Path:
    """A scenes root with the scene; ``twice`` adds the same scene under a second id."""
    scenes = tmp_path / "scenes"
    write_scene(rsu_first_scene(), scenes / SCENE_ID)
    if twice:
        second = replace(rsu_first_scene(), scene_id=SECOND_SCENE_ID)
        write_scene(second, scenes / SECOND_SCENE_ID)
    return scenes


def run_env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp")}


def fake_payload(inputs: Mapping[str, object]) -> dict[str, Any]:
    """The fake plugin's manifest with one LiDAR model and the given extra ``inputs`` keys."""
    payload = cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))
    model = copy.deepcopy(payload["models"]["default"])
    model["inputs"] = {
        "modalities": ["lidar"],
        "agents": ["vehicle", "infrastructure"],
        "frames": "single",
        **inputs,
    }
    model["options"]["ego_agent"] = {"type": "str", "default": ""}
    payload["models"] = {"default": model}
    worker = str(FAKE.with_name("worker.py"))
    payload["commands"]["batch"] = ["{python}", worker, "--model", "{model}"]
    return payload


def fake_manifest(tmp_path: Path, inputs: Mapping[str, object], name: str = "plugin") -> Path:
    path = tmp_path / name / "model.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(fake_payload(inputs), sort_keys=False), encoding="utf-8")
    return path


def shipped_inputs(manifest: Path, model: str) -> dict[str, Any]:
    """The ``inputs`` block of one model of a shipped manifest, exactly as its file has it."""
    payload = cast(dict[str, Any], yaml.safe_load(manifest.read_text(encoding="utf-8")))
    return copy.deepcopy(cast(dict[str, Any], payload["models"][model]["inputs"]))


def batch(
    manifest: Path, scenes: Path, out: Path, options: RunOptions, run_id: str = "r1"
) -> BatchReport:
    return run_batch(
        load_manifest(manifest),
        scenes,
        out,
        run_id,
        options,
        created_utc=CREATED,
        parent_env=run_env(),
    )


def run(
    manifest: Path,
    scenes: Path,
    out: Path,
    run_id: str = "r1",
    *,
    perturbation: PerturbationSpec | None = None,
    options: Mapping[str, str] | None = None,
    scene_ids: tuple[str, ...] | None = None,
    force: bool = False,
) -> BatchReport:
    """One run that must complete."""
    chosen = RunOptions(
        perturbation=perturbation, options=options or {}, scene_ids=scene_ids, force=force
    )
    report = batch(manifest, scenes, out, chosen, run_id)
    assert report.status == "complete", report.reason
    return report


def sent_lines(out: Path, run_id: str = "r1") -> list[str]:
    """Every protocol line the parent sent, as text, in order (from ``parent.log``)."""
    log = (out / ".work" / run_id / "parent.log").read_text(encoding="utf-8")
    return [line[2:] for line in log.splitlines() if line.startswith("> {")]


def sent(out: Path, kind: str, run_id: str = "r1") -> list[dict[str, Any]]:
    messages = [cast(dict[str, Any], json.loads(line)) for line in sent_lines(out, run_id)]
    return [message for message in messages if message["type"] == kind]


def recorded_ego(out: Path, run_id: str = "r1", scene_id: str = SCENE_ID) -> object:
    """``ego_agent_id`` of the frames a faulted run recorded for a scene."""
    path = out / run_id / "perturbed" / scene_id / "frames.json"
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))["ego_agent_id"]


def model_run(manifest: Path, scenes: Path, out: Path, *extra: str) -> list[str]:
    """The arguments of ``coperceive model run`` for run ``r1``."""
    return [
        "model",
        "run",
        "--manifest",
        str(manifest),
        "--scenes",
        str(scenes),
        "--out",
        str(out),
        "--run-id",
        "r1",
        *extra,
    ]
