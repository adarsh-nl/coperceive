# SPDX-License-Identifier: Apache-2.0
"""A fault spec and a model plugin: can the fault reach the model, and who is the ego.

The parent applies every fault to the frame it sends (ADR 0026). Two things about a plugin
decide whether that is enough, and both are statements of its manifest:

- ``inputs.frame_inputs`` says what the model reads from a frame. A model that reads
  nothing from it (it reads raw files itself) would produce clean detections under a fault
  label, so a fault on it is refused. A manifest that does not say keeps running, with a
  warning.
- ``inputs.ego`` says which agent the model treats as the ego. The parent never faults the
  ego, so it has to mean the same agent as the model does. Without the key the ego is the
  first agent of the run, as it always was.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from coperceive.errors import CoperceiveError
from coperceive.model import Scene
from coperceive.models.spec import Manifest, ModelSpec


class FaultRefused(CoperceiveError):
    """A fault spec cannot be applied to this model or scene. The message says what to do."""


def check_fault_target(manifest: Manifest, spec: ModelSpec) -> str | None:
    """For a run with a fault spec: refuse a model the fault cannot reach.

    Returns a warning text when the manifest does not say what the model reads from a
    frame, and ``None`` for a model that declares frame inputs.
    """
    declared = spec.inputs.frame_inputs
    name = f"{manifest.name} {spec.key}"
    if declared is None:
        return (
            f"the manifest of model {name} does not say what the model reads from a frame "
            "(inputs.frame_inputs). The perturbation is applied to the frames, and it "
            "changes the detections only if the model reads its poses, points or images "
            "from them. Add inputs.frame_inputs to the manifest; an empty list means the "
            "model reads raw files itself."
        )
    if not declared:
        raise FaultRefused(
            f"model {name} reads its inputs from the raw files and nothing from the frames "
            "it is sent (inputs.frame_inputs is empty in its manifest), so a perturbation "
            "cannot reach it and the run would record a fault over clean detections. "
            "Nothing was started. Run this model without a perturbation (no --perturb, no "
            "robustness sweep), or choose a model that reads frame inputs (coperceive "
            "model inspect shows inputs.frame_inputs)."
        )
    return None


def fault_ego(
    scene: Scene, spec: ModelSpec, agent_ids: Sequence[str], options: Mapping[str, object]
) -> str | None:
    """The agent a fault spec never touches in this scene: the model's ego.

    ``agent_ids`` are the run's agents of the scene, in scene order, and ``options`` the
    validated effective options. The manifest's ``inputs.ego`` rule is applied when there
    is one: the named option's agent id, else the first agent of the named type. Without
    the key it is the first agent of the run, else the scene's first agent. ``None`` only
    for a scene without agents.
    """
    rule = spec.inputs.ego
    listed = ", ".join(agent_ids) or "none"
    if rule is not None and rule.option is not None:
        pinned = options.get(rule.option)
        if isinstance(pinned, str) and pinned:
            if pinned not in agent_ids:
                raise FaultRefused(
                    f"--option {rule.option}={pinned} names the ego, but the agents of "
                    f"this run in scene {scene.scene_id!r} are: {listed}. Correct the id, "
                    "or leave this scene out with --scene-ids."
                )
            return pinned
    if rule is not None and rule.first_of_type is not None:
        kinds = {agent.agent_id: agent.agent_type.value for agent in scene.agents}
        for agent_id in agent_ids:
            if kinds.get(agent_id) == rule.first_of_type:
                return agent_id
        hint = f", or name the ego with --option {rule.option}=<agent id>" if rule.option else ""
        raise FaultRefused(
            f"model {spec.key} takes the first {rule.first_of_type} of a scene as its ego, "
            f"and the agents of this run in scene {scene.scene_id!r} ({listed}) have none, "
            "so the fault spec has no ego to leave untouched there. Leave this scene out "
            f"with --scene-ids{hint}."
        )
    if agent_ids:
        return agent_ids[0]
    return scene.agents[0].agent_id if scene.agents else None


__all__ = ["FaultRefused", "check_fault_target", "fault_ego"]
