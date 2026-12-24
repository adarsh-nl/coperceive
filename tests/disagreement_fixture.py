# SPDX-License-Identifier: Apache-2.0
"""A synthetic two-vehicle scene with one agent-disagreement record of each kind.

The numbers are the fixture contract; tests quote them as literals. Both vehicles stand
still at the origin and store boxes in the world frame (4 m long, so the pairing gate of
two boxes is max(2 m, 0.5 x 4 m) = 2 m).

* ``a`` has poses at 0, 100_000 and 200_000 us; ``b`` at those and at 250_000 us.
* 0 us: both list car ``7`` at (0, 0, 0): no record. Only ``a`` lists car ``8`` at
  (30, 0, 0): one ``presence`` record (``unknown``: the scene records no observer). Score 0.
* 100_000 us: ``b`` places car ``7`` at (1.5, 0, 0), 1.5 m from ``a``'s: one ``geometry``
  record (``shared_track``). Id ``9`` is a car for ``a`` and a truck for ``b`` at
  (10, 0, 0) and (10.5, 0, 0): one ``class`` record (``same_id``). Score 2.
* 200_000 us: car ``7`` agrees again. Both list car ``5``, at (50, 0, 0) and (75, 0, 0):
  one ``geometry`` record of a pair 25 m apart, beyond the pairing gate. Score 1.
* 250_000 us: only ``b`` labels (car ``7`` at the origin) and ``a`` has no pose there:
  one ``timing`` record of 50 ms, owned by ``b``. Score 1.
"""

from __future__ import annotations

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

TIMES_US = (0, 100_000, 200_000, 250_000)
SCORES = (0.0, 2.0, 1.0, 1.0)
KINDS = (("presence",), ("geometry", "class"), ("geometry",), ("timing",))


def _box(agent_id: str, time_us: int, track_id: str, x: float, category: str = "car") -> Annotation:
    return Annotation(
        agent_id,
        time_us,
        track_id,
        category,
        (x, 0.0, 0.8),
        (4.0, 2.0, 1.6),
        SE3.identity(),
        None,
        BoxFrame.WORLD,
    )


def disagreement_scene(scene_id: str = "disagree-000") -> Scene:
    annotations = (
        _box("a", 0, "7", 0.0),
        _box("a", 0, "8", 30.0),
        _box("b", 0, "7", 0.0),
        _box("a", 100_000, "7", 0.0),
        _box("a", 100_000, "9", 10.0),
        _box("b", 100_000, "7", 1.5),
        _box("b", 100_000, "9", 10.5, category="truck"),
        _box("a", 200_000, "7", 0.0),
        _box("a", 200_000, "5", 50.0),
        _box("b", 200_000, "7", 0.0),
        _box("b", 200_000, "5", 75.0),
        _box("b", 250_000, "7", 0.0),
    )

    def agent(agent_id: str, times: tuple[int, ...]) -> Agent:
        poses = tuple(StampedPose(time_us, SE3.identity()) for time_us in times)
        return Agent(agent_id, AgentType.VEHICLE, poses)

    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id=scene_id,
        world_frame="ENU",
        clock=Clock("us", "synthetic disagreement fixture"),
        agents=(agent("a", TIMES_US[:3]), agent("b", TIMES_US)),
        sensors=(),
        annotations=annotations,
        objects=shared_objects(annotations),
    )
