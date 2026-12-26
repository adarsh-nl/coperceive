# SPDX-License-Identifier: Apache-2.0
"""An agent id that a shell would read as many words and commands, and a synthetic scene that
uses it. Shared by the tests of per-agent sweep axes and of the fault text in a capsule."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from coperceive.diagnostics import shared_objects
from coperceive.model import Scene
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene

#: The cooperative fixture's ``uav`` under an id with both quotes, ``$``, a command
#: substitution, backticks, spaces, a ``-`` after a space and letters outside ASCII. It has
#: no ``/``, ``~``, ``@`` or backslash: an id that looks like a path or an address stays out
#: of a capsule.
HOSTILE = 'uav "2" it\'s $HOME $(touch EXPANDED) `touch EXPANDED` -x \u00fc \u65e5\u672c'


def renamed(scene: Scene, old: str, new: str) -> Scene:
    """``scene`` with the agent ``old`` called ``new`` everywhere the scene names it."""

    def name(agent_id: str) -> str:
        return new if agent_id == old else agent_id

    annotations = tuple(replace(item, agent_id=name(item.agent_id)) for item in scene.annotations)
    return replace(
        scene,
        agents=tuple(replace(item, agent_id=name(item.agent_id)) for item in scene.agents),
        sensors=tuple(replace(item, agent_id=name(item.agent_id)) for item in scene.sensors),
        annotations=annotations,
        objects=shared_objects(annotations),
        point_clouds=tuple(
            replace(item, agent_id=name(item.agent_id)) for item in scene.point_clouds
        ),
        images=tuple(replace(item, agent_id=name(item.agent_id)) for item in scene.images),
    )


def write_hostile_scene(scenes: Path, agent_id: str = HOSTILE) -> Path:
    """``<scenes>/coop``: the cooperative fixture with ``uav`` called ``agent_id``."""
    scene = renamed(replace(cooperative_scene(), scene_id="coop"), "uav", agent_id)
    write_scene(scene, scenes / "coop")
    return scenes / "coop"
