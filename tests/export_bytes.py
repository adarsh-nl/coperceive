# SPDX-License-Identifier: Apache-2.0
"""Write every figure kind of one synthetic scene, for a byte-for-byte comparison.

``python -m tests.export_bytes <kind> <variant> <directory>`` runs in a fresh process;
``tests/test_plot_agent_colours.py`` starts it. ``kind`` is ``bev``, ``overlay`` or
``paper``. ``variant`` is ``current`` (``coperceive.plot`` with the agent-colour option
left at its default) or ``reference`` (``tests/plot_reference_base.py``, the module as
it was before exports could colour by agent). The figures land in ``<directory>/files``.

One process per kind and variant, so that nothing a figure leaves behind in its process
can reach another one. The paper export's plots once left their matplotlib settings (fonts,
the SVG text mode, the SVG id salt), and every later bird's-eye or camera figure took them.
"""

from __future__ import annotations

import struct
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import coperceive.plot as current_plot
from coperceive.evaluation.config import DEFAULT_CONFIG
from coperceive.evaluation.evaluate import evaluate_run
from coperceive.evaluation.predictions import write_run
from coperceive.model import PointCloud, Scene
from coperceive.paper_export import PaperFrame, PaperInputs, PaperOptions, export_paper
from coperceive.se3 import SE3
from coperceive.store import write_scene
from PIL import Image

import tests.plot_reference_base as reference_plot
from tests.cooperative import cooperative_scene
from tests.eval_fixture import synthetic_predictions

KINDS = ("bev", "overlay", "paper")
VARIANTS = ("current", "reference")
SCENE_ID = "coop"
TIME_US = 100_000
CAMERA = ("vehicle", "cam_front")
STAMP = "2026-11-02T00:00:00Z"


def fixture_scene() -> Scene:
    """The cooperative fixture, with its camera turned to look ahead and lidar in view.

    The camera is a pinhole with +Z forward, so it gets the usual mount rotation
    (camera +Z on body +X, +X to the right, +Y down). Then the car that both the
    vehicle and the drone annotate, and three lidar points, fall inside the image and
    the camera figure draws two agents' boxes and one agent's points.
    """
    scene = cooperative_scene()
    mount = SE3.from_rpy_deg(-90.0, 0.0, -90.0).translation(1.8, 0.0, 1.2)
    sensors = tuple(
        replace(sensor, body_from_sensor=mount) if sensor.sensor_id == CAMERA[1] else sensor
        for sensor in scene.sensors
    )
    points = (6.0, 0.5, -1.0, 0.5, 9.0, -1.0, -0.5, 0.5, 12.0, 2.0, 0.0, 0.5)
    cloud = PointCloud("vehicle", "lidar_top", TIME_US, 3, struct.pack("<12f", *points))
    return replace(scene, scene_id=SCENE_ID, sensors=sensors, point_clouds=(cloud,))


def write_fixture(scenes: Path) -> Path:
    """Write the fixture scene and its one camera image under ``scenes``; return its folder."""
    scene = fixture_scene()
    scene_dir = scenes / scene.scene_id
    write_scene(scene, scene_dir)
    image = scene_dir / scene.images[0].path
    image.parent.mkdir(parents=True)
    Image.new("RGB", (128, 72), (30, 40, 50)).save(image, format="PNG")
    return scene_dir


def _draws(plot: ModuleType) -> tuple[Any, ...]:
    """One row per status style, and a matched ground-truth row on the annotated car."""

    def draw(status: str, kind: str, x: float, y: float) -> Any:
        return plot.PredictionDraw((x, y, 0.5), (4.0, 2.0, 1.5), SE3.identity(), status, kind)

    return (
        draw("tp", "prediction", 18.1, 1.0),
        draw("tp", "gt", 18.0, 1.0),
        draw("fp", "prediction", 24.0, -3.0),
        draw("miss", "gt", 30.0, 3.0),
        draw("ignored", "prediction", 36.0, -3.0),
    )


def _bev(plot: ModuleType, files: Path) -> None:
    scene = fixture_scene()
    for suffix in ("png", "svg", "pdf"):
        plot.render_bev(scene, files / f"bev.{suffix}", time_us=TIME_US)
    plot.render_bev(
        scene,
        files / "bev-light-class-solid.svg",
        time_us=TIME_US,
        theme="light",
        color_by="class",
        box_style="solid",
    )
    plot.render_bev(scene, files / "bev-status.svg", time_us=TIME_US, predictions=_draws(plot))
    # Filled boxes with the default box colouring on the light theme: the combination the
    # agent-colour edges were added for, so the type path through it is locked here.
    plot.render_bev(
        scene,
        files / "bev-light-solid-status.svg",
        time_us=TIME_US,
        theme="light",
        box_style="solid",
        predictions=_draws(plot),
    )
    plot.render_bev(scene, files / "bev-subset.png", time_us=TIME_US, agents=("uav", "vehicle"))


def _overlay(plot: ModuleType, files: Path, scene_dir: Path) -> None:
    scene = fixture_scene()
    agent_id, sensor_id = CAMERA
    for suffix in ("png", "svg", "pdf"):
        plot.render_overlay(
            scene,
            scene_dir,
            files / f"overlay.{suffix}",
            agent_id=agent_id,
            sensor_id=sensor_id,
            time_us=TIME_US,
        )
    plot.render_overlay(
        scene,
        scene_dir,
        files / "overlay-light-class-solid.svg",
        agent_id=agent_id,
        sensor_id=sensor_id,
        time_us=TIME_US,
        theme="light",
        color_by="class",
        box_style="solid",
    )


def _use_reference_figures() -> None:
    """Make the paper export draw its frames with the frozen module.

    Only the two figure functions are swapped. The rest of the zip is written by the
    current ``coperceive/paper_export.py`` in both variants, so this comparison covers
    the qualitative frames and nothing else in the zip.
    """

    def bev(*args: Any, agent_colors: str = "type", **kwargs: Any) -> Any:
        assert agent_colors == "type"
        return reference_plot.render_bev(*args, **kwargs)

    def overlay(*args: Any, agent_colors: str = "type", **kwargs: Any) -> Any:
        assert agent_colors == "type"
        return reference_plot.render_overlay(*args, **kwargs)

    current_plot.__dict__["render_bev"] = bev
    current_plot.__dict__["render_overlay"] = overlay


def _paper(files: Path, scenes: Path, scene_dir: Path) -> None:
    """A scored run first, so the precision-recall plot is drawn before the frames."""
    meta, boxes = synthetic_predictions(fixture_scene())
    write_run(scenes / "predictions", "synthetic", meta, boxes)
    report = evaluate_run(
        scenes, scenes / "predictions", "synthetic", DEFAULT_CONFIG, created_utc=STAMP
    )
    assert report.evaluated == (SCENE_ID,), report
    frame = PaperFrame(scene_dir, SCENE_ID, TIME_US, CAMERA[0], CAMERA[1], "fixture")
    export_paper(
        files / "paper.zip",
        PaperOptions(qualitative=True),
        PaperInputs(
            run_id="synthetic",
            predictions_root=scenes / "predictions",
            scenes_root=scenes,
            frames=(frame,),
        ),
        created_utc=STAMP,
    )


def main(argv: list[str]) -> int:
    kind, variant, directory = argv
    if kind not in KINDS or variant not in VARIANTS:
        raise SystemExit(f"usage: {KINDS} {VARIANTS} <directory>")
    out = Path(directory)
    files = out / "files"
    files.mkdir(parents=True)
    scenes = out / "scenes"
    scene_dir = write_fixture(scenes)
    plot = current_plot if variant == "current" else reference_plot
    if kind == "bev":
        _bev(plot, files)
    elif kind == "overlay":
        _overlay(plot, files, scene_dir)
    else:
        if variant == "reference":
            _use_reference_figures()
        _paper(files, scenes, scene_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
