# SPDX-License-Identifier: Apache-2.0
"""Synthetic roots for the dataset statistics tests.

``known_scene`` is the scene of the worked example in
``docs/guides/compare-datasets.md``: every number the tests expect from it is
worked out by hand from the poses and boxes below.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from coperceive.diagnostics import shared_objects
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
from coperceive.se3 import SE3
from coperceive.store import write_scene

CAR = (4.0, 2.0, 1.5)


def pose(time_us: int, x: float, y: float = 0.0, z: float = 0.0) -> StampedPose:
    return StampedPose(time_us, SE3.identity().translation(x, y, z))


def box(
    agent_id: str,
    time_us: int,
    centre: tuple[float, float, float],
    *,
    category: str = "car",
    size: tuple[float, float, float] = CAR,
    track: str | None = None,
    visibility: float | None = None,
    yaw: float = 0.0,
    frame: BoxFrame = BoxFrame.WORLD,
) -> Annotation:
    rotation = SE3.from_rpy_deg(0.0, 0.0, yaw)
    return Annotation(agent_id, time_us, track, category, centre, size, rotation, visibility, frame)


def scene(scene_id: str, agents: tuple[Agent, ...], boxes: tuple[Annotation, ...]) -> Scene:
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=scene_id,
        world_frame="ENU",
        clock=Clock("us", "dataset statistics fixture"),
        agents=agents,
        sensors=(),
        annotations=boxes,
        objects=shared_objects(boxes),
    )


def write_root(root: Path, *scenes: Scene, folders: tuple[str, ...] = ()) -> Path:
    for index, item in enumerate(scenes):
        write_scene(item, root / (folders[index] if folders else item.scene_id))
    return root


def known_scene(
    *, last_height: float = 1.5, unit_type: AgentType = AgentType.INFRASTRUCTURE
) -> Scene:
    """The scene of the guide's worked example: a car and a roadside unit, five boxes."""
    car = Agent(
        "car-a",
        AgentType.VEHICLE,
        (pose(0, 0.0), pose(100_000, 1.2), pose(200_000, 2.4)),
    )
    unit = Agent("unit-a", unit_type, (pose(0, 50.0, 0.0, 5.0), pose(100_000, 50.0, 0.0, 5.0)))
    boxes = (
        box("car-a", 0, (3.0, 4.0, 0.0)),  # 5 m from the car
        box("car-a", 0, (0.0, 10.0, 0.0), size=(4.6, 2.0, 1.5)),  # exactly on the 10 m edge
        box("car-a", 100_000, (1.2, -25.0, 0.0), category="pedestrian", size=(0.5, 0.5, 1.75)),
        box("unit-a", 0, (50.0, 250.0, 0.0)),  # beyond the last edge
        box("unit-a", 300_000, (0.0, 0.0, 0.0), size=(4.0, 2.0, last_height)),  # no pose then
    )
    return scene("alpha", (car, unit), boxes)


def agreeing_scene() -> Scene:
    """Two vehicles that both have track 7 at time 0, 0.25 m, 30 degrees and 0.5 m apart."""
    first = Agent("car-a", AgentType.VEHICLE, (pose(0, 0.0),))
    second = Agent("car-b", AgentType.VEHICLE, (pose(0, 20.0),))
    boxes = (
        box("car-a", 0, (10.0, 0.0, 0.0), track="7", visibility=0.6),
        box("car-b", 0, (10.0, 0.25, 0.0), track="7", size=(4.5, 2.0, 1.5), yaw=30.0),
    )
    return scene("pair", (first, second), boxes)


def measure(document: dict[str, object], name: str, category: str | None = None) -> dict[str, Any]:
    rows = cast(list[dict[str, Any]], document["measures"])
    found = [row for row in rows if row["name"] == name and row["class"] == category]
    assert len(found) == 1, (name, category)
    return found[0]


def bins(document: dict[str, object], name: str, category: str | None = None) -> list[int]:
    """Below, every bin, above."""
    histogram = measure(document, name, category)["histogram"]
    return [histogram["below"], *histogram["counts"], histogram["above"]]
