# SPDX-License-Identifier: Apache-2.0
"""Shared by the sweep job-array tests and the per-cell pin: the 2 x 2 grid, the command
line, and how an emitted script is made independent of the machine that wrote it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from coperceive.model import Modality, Sensor
from coperceive.se3 import SE3
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "sweep_array"
GRID_2X2 = "pose_noise_xy: [0.0, 1.0]\nlatency_frames: [0, 1]\nseeds: [0]"
#: The four cells of GRID_2X2 in cell order, as the text `--perturb` takes.
CELLS_2X2 = (
    "latency_frames=0,pose_noise_xy=0,seed=0",
    "latency_frames=0,pose_noise_xy=1,seed=0",
    "latency_frames=1,pose_noise_xy=0,seed=0",
    "latency_frames=1,pose_noise_xy=1,seed=0",
)


def write_coop(root: Path) -> Path:
    """The synthetic three-agent scene under ``<root>/scenes``; returns the scenes root."""
    scenes = root / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    return scenes


def write_request_scene(request: Mapping[str, Any], scenes: Path) -> None:
    """The scene of ``write_coop`` at ``<scenes>/coop`` for a sweep the app asks for: with one
    more agent for each agent ``request`` faults and the scene lacks, which has a LiDAR for
    each of its sensors the request names."""
    scene = replace(cooperative_scene(), scene_id="coop")
    known = {agent.agent_id: agent for agent in scene.agents}
    named: dict[str, set[str]] = {}
    for axis in request.get("agents", []):
        if axis["agent"] not in known:
            named.setdefault(axis["agent"], set()).update(axis["path"][1:2])
    agents = tuple(replace(known["mast"], agent_id=agent_id) for agent_id in named)
    sensors = tuple(
        Sensor(sensor_id, agent_id, Modality.LIDAR, SE3.identity())
        for agent_id, sensor_ids in named.items()
        for sensor_id in sorted(sensor_ids)
    )
    scene = replace(scene, agents=scene.agents + agents, sensors=scene.sensors + sensors)
    write_scene(scene, scenes / "coop")


def sweep_argv(
    root: Path, definition: str, *extra: str, python: str = "/opt/venv/bin/python"
) -> list[str]:
    """``robustness sweep --slurm`` over the scene of ``write_coop(root)``, everything the job
    names under ``root``."""
    return [
        "robustness",
        "sweep",
        definition,
        "--manifest",
        str(FAKE),
        "--scenes",
        str(root / "scenes"),
        "--out",
        str(root / "out"),
        "--run-id",
        "job",
        "--slurm",
        "--slurm-partition",
        "test-partition",
        "--slurm-scratch-template",
        f"{root}/scratch/$SLURM_JOB_ID",
        "--slurm-python",
        python,
        "--slurm-logs",
        str(root / "logs"),
        "--slurm-results",
        str(root / "results"),
        *extra,
    ]


def neutral(text: str, root: Path, run_ids: list[str]) -> str:
    """``text`` with the test's own folder, the checkout and the cells' run ids replaced by
    fixed words. A run id holds a digest of the scenes folder, so it differs per machine."""
    out = text.replace(str(root), "/TMP").replace(str(REPO), "/REPO")
    for index, run_id in enumerate(run_ids):
        out = out.replace(run_id, f"job-CELL{index}")
    return out
