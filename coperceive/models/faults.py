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

``fault_models`` lists, for every installed plugin, which of its models a fault reaches and
where a faulted run of each runs: the model list of the fault studio.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, cast

from coperceive.errors import CoperceiveError
from coperceive.model import Scene
from coperceive.models.registry import RegistryError, list_plugins, read_plugin
from coperceive.models.spec import Manifest, ModelSpec
from coperceive.robustness.repair import listed_repairs

FAULT_MODELS_FORMAT = "coperceive-fault-models"
FAULT_MODELS_VERSION = 1

#: What a fault spec does to a model, from its manifest's ``inputs.frame_inputs``.
FaultSupport = Literal["applied", "refused", "not_declared"]

_REFUSED_REASON = (
    "The model reads its inputs from the raw files and nothing from the frames it is sent "
    "(inputs.frame_inputs is empty in its manifest), so a fault cannot reach it."
)
_NOT_DECLARED_REASON = (
    "The manifest does not say what the model reads from a frame (inputs.frame_inputs). A "
    "fault changes the frames, so check that the detections changed before you read the "
    "numbers."
)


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


def fault_support(spec: ModelSpec) -> tuple[FaultSupport, str | None]:
    """Whether a fault reaches this model, and why not or what to check (``None`` when it
    reaches it). The same rule as :func:`check_fault_target`, without raising."""
    declared = spec.inputs.frame_inputs
    if declared is None:
        return "not_declared", _NOT_DECLARED_REASON
    if not declared:
        return "refused", _REFUSED_REASON
    return "applied", None


def fault_models() -> dict[str, object]:
    """Every installed model plugin, in name order, with each model a fault spec can or
    cannot reach and where a faulted run of it runs. Read from the manifests only: no
    plugin name is known here. A plugin whose manifest cannot be read is listed with the
    reason and no models.

    ``recompute`` is the studio's own choice, not the plugin's: in this version the fault
    studio computes the preview of a fault itself and recomputes detections under a fault
    only through a cluster job, whatever ``gpu`` says (``gpu`` is what the manifest asks
    for that job). ``coperceive model run --perturb`` still runs wherever the plugin runs.

    ``repairs`` lists every method ``--repair`` accepts, and each model the names of those
    ``model run --repair`` would not refuse for what the model reads: none for a model a
    fault cannot reach (a repair needs a fault spec), a package's method always (what it
    reads is known only once it is imported, when a run names it).
    """
    repairs = listed_repairs()
    plugins: list[dict[str, object]] = []
    for row in list_plugins():
        found = read_plugin(row)
        if isinstance(found, str):
            plugins.append({"name": row.name, "error": " ".join(found.split()), "models": []})
            continue
        _path, manifest = found
        models = [_fault_model(spec, repairs) for spec in manifest.models.values()]
        plugins.append({"name": manifest.name, "error": None, "models": models})
    return {
        "format": FAULT_MODELS_FORMAT,
        "format_version": FAULT_MODELS_VERSION,
        "plugins": plugins,
        "repairs": repairs,
    }


def installed_manifest(name: str) -> Manifest:
    """The manifest of the installed plugin ``name``, read as :func:`fault_models` reads it:
    a plugin that fails while it is imported, whatever it raises, is refused with its reason
    instead of ending the request."""
    rows = {row.name: row for row in list_plugins()}
    row = rows.get(name)
    if row is None:
        known = ", ".join(rows) or "none"
        raise RegistryError(f"no model plugin named {name!r}; known: {known}")
    found = read_plugin(row)
    if isinstance(found, str):
        reason = " ".join(found.split())
        raise RegistryError(
            f"plugin {name!r} cannot be read: {reason}. Reinstall it, or leave plugin out to "
            "preview without a model."
        )
    return found[1]


def _model_repairs(spec: ModelSpec, repairs: Sequence[Mapping[str, object]]) -> list[str]:
    """The repairs ``activate`` accepts for this model: its rule on what a method reads."""
    if fault_support(spec)[0] == "refused":
        return []
    carried = set(spec.inputs.modalities)
    names: list[str] = []
    for row in repairs:
        reads = row["modalities"]
        known = cast(list[str], reads) if isinstance(reads, list) else []
        if not known or carried & set(known):
            names.append(str(row["name"]))
    return names


def _fault_model(spec: ModelSpec, repairs: Sequence[Mapping[str, object]]) -> dict[str, object]:
    support, reason = fault_support(spec)
    zoo = spec.zoo
    ego = spec.inputs.ego
    frame_inputs = spec.inputs.frame_inputs
    agents = spec.inputs.agents
    rule = None if ego is None else {"option": ego.option, "first_of_type": ego.first_of_type}
    summary = "Runs as a cluster job"
    if support == "refused":
        summary = "Faults cannot be applied to this model"
    return {
        "key": spec.key,
        "title": None if zoo is None else zoo.title,
        "dataset": None if zoo is None else zoo.dataset,
        "modalities": list(spec.inputs.modalities),
        "agent_types": None if agents is None else list(agents),
        "frame_inputs": None if frame_inputs is None else list(frame_inputs),
        "faults": support,
        "reason": reason,
        "summary": summary,
        "recompute": None if support == "refused" else "cluster_job",
        "gpu": spec.resources.gpu,
        "ego": rule,
        "repairs": _model_repairs(spec, repairs),
    }


__all__ = [
    "FAULT_MODELS_FORMAT",
    "FAULT_MODELS_VERSION",
    "FaultRefused",
    "FaultSupport",
    "check_fault_target",
    "fault_ego",
    "fault_models",
    "fault_support",
    "installed_manifest",
]
