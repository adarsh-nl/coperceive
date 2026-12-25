# SPDX-License-Identifier: Apache-2.0
"""Shared by the sweep job-array tests and the per-cell pin: the 2 x 2 grid, the command
line, and how an emitted script is made independent of the machine that wrote it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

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
