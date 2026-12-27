# SPDX-License-Identifier: Apache-2.0
"""Agent contribution: what each agent adds to the ego's result, from leave-one-agent-out runs.

A contribution run set is one clean, evaluated run and, per agent id, one run of the same
model, checkpoint and options whose fault spec leaves that agent out (``{"drop": true}``),
evaluated under the same rules. :func:`plan_runs` lists those runs and the exact commands;
:func:`contribution_report` compares each with the clean run box by box, per output and per
agent, and computes the measure defined in ``docs/design/v02-a9-agent-contribution.md``.
Nothing here runs a model or writes a scene.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import PROTOCOLS, ConfigError, config_json, threshold_key
from coperceive.evaluation.evaluate import SOURCE_FUSED, read_matches, scene_output_dir
from coperceive.evaluation.matching import FP, TP
from coperceive.evaluation.predictions import read_run_meta
from coperceive.evaluation.report import (
    Row,
    aggregate,
    ap_column,
    collect,
    protocol_label,
    recorded_presets,
)
from coperceive.evaluation.scoring import resolve_scoring
from coperceive.evaluation.union import PAIR_MIN_GATE_M, PAIR_SIZE_FRACTION
from coperceive.model import Scene
from coperceive.robustness.spec import AgentFaults, PerturbationError, PerturbationSpec
from coperceive.store import read_scene
from coperceive.viewdata import scene_directories

if TYPE_CHECKING:
    from coperceive.models.spec import ModelSpec

FORMAT = "coperceive-contribution"
FORMAT_VERSION = 1
DEFAULT_MOVED_M = 0.5
CHANGES = ("kept", "moved", "lost", "gained")
COUNT_KEYS = (*CHANGES, "changed_without_agent")
METRIC_KEYS = ("tp", "fp", "miss", "precision", "recall")
SIDES = ("all", "without", "difference")
DIFFERENCE = "all minus without"
MEASURE = {
    "name": "net detections added",
    "unit": "detections per frame",
    "formula": (
        "((TP_all - TP_without) - (FP_all - FP_without)) / |F|, over the frames F of the ego's "
        "result at which the run without the agent left it out; TP and FP at the display "
        "threshold"
    ),
}
#: Why a scene of the clean run that has the agent is not in the agent's run.
NOT_RUN = {
    "ego": "the agent is the ego there",
    "agent type": "the model does not take the agent's type",
    "model ego": "the clean run's fused output there is not the run's ego's",
}
_RUN_WORD = re.compile(r"^[A-Za-z0-9._-]+$")
_MATCH_COLUMNS = (
    *("kind", "agent_id", "source", "time_us", "category", "row", "score", "status"),
    *("cx", "cy", "cz", "length"),
)
_REMAKE = "make the run with the command `coperceive eval contribution plan` prints"


class ContributionError(CoperceiveError):
    """The runs cannot be planned or compared as a contribution set. The message says why."""


def drop_spec(agent_id: str) -> PerturbationSpec:
    """The fault spec of the run without ``agent_id``: that agent is left out of every frame
    the spec is applied to."""
    return PerturbationSpec(agents=((agent_id, AgentFaults(drop=True)),))


def dropped_agent(perturbation: object) -> str | None:
    """The one agent a recorded fault spec drops; None when the spec does anything else."""
    if not isinstance(perturbation, dict):
        return None
    try:
        spec = PerturbationSpec.from_json(cast(dict[str, object], perturbation))
    except PerturbationError:
        return None
    if len(spec.agents) != 1:
        return None
    agent_id = spec.agents[0][0]
    return agent_id if spec == replace(drop_spec(agent_id), seed=spec.seed) else None


def leave_one_out_run_id(clean_run: str, agent_id: str) -> str:
    """``<clean run>-without-<agent>``. An agent id with a character a run id may not hold is
    written as ``agent-`` and the first 12 hex digits of its UTF-8 SHA-256."""
    word = agent_id
    if _RUN_WORD.fullmatch(agent_id) is None:
        word = "agent-" + hashlib.sha256(agent_id.encode("utf-8")).hexdigest()[:12]
    return f"{clean_run}-without-{word}"


# --- the plan --------------------------------------------------------------------------


@dataclass(frozen=True)
class PlannedScene:
    """One scene of the clean run: its ego, the agents the run includes and, when the clean
    run's fused output there is not the ego's, that output's agent (then nothing is planned)."""

    scene_id: str
    ego: str | None
    selected: tuple[str, ...]
    model_ego: str | None = None

    @property
    def dropped(self) -> tuple[str, ...]:
        """The agents left out in turn: every included agent except the ego."""
        return () if self.model_ego else tuple(a for a in self.selected if a != self.ego)

    def not_run(self, agent_id: str) -> str | None:
        """The key of :data:`NOT_RUN` that keeps ``agent_id``'s run out of this scene."""
        if agent_id not in self.selected:
            return "agent type"
        if agent_id == self.ego:
            return "ego"
        return "model ego" if self.model_ego else None


@dataclass(frozen=True)
class PlannedRun:
    agent_id: str
    run_id: str
    scene_ids: tuple[str, ...]
    command: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    clean_run: str
    scenes: tuple[PlannedScene, ...]
    runs: tuple[PlannedRun, ...]
    report: tuple[str, ...]
    notes: tuple[str, ...] = ()


def plan_runs(
    root: Path,
    predictions: Path,
    clean_run: str,
    *,
    manifest_file: Path | None = None,
    eval_config: Path | None = None,
    checkpoint: Path | None = None,
) -> Plan:
    """The leave-one-out runs of ``clean_run``: per agent id, the scenes in which it is a
    cooperating agent, its fault spec and the ``model run`` command. Runs nothing; reads
    ``checkpoint`` only to check its MD5."""
    provenance = _clean_provenance(predictions, clean_run)
    spec = _model_spec(clean_run, provenance, manifest_file)
    options, checkpoint_notes = _checkpoint_option(clean_run, spec, provenance, checkpoint)
    rows = _evaluated(root, predictions, clean_run)
    preset_id, protocol = _scoring(clean_run, rows, provenance, eval_config)
    recorded = _recorded_options(spec, provenance)
    scenes = tuple(_plan_scenes(_read_scenes(root, rows), rows, spec, recorded).values())
    by_agent: dict[str, list[str]] = {}
    for scene in scenes:
        if "," in scene.scene_id:
            raise ContributionError(
                f"scene {scene.scene_id!r} has a comma in its id, which `model run "
                "--scene-ids` cannot pass; rename the scene folder to plan runs for it"
            )
        for agent_id in scene.dropped:
            by_agent.setdefault(agent_id, []).append(scene.scene_id)
    if not by_agent:
        raise ContributionError(
            f"no evaluated scene of run {clean_run!r} has an agent besides its ego that can be "
            "left out (a scene whose fused output is not the ego's is not planned)"
        )
    # Every value as --flag=value, so an id or a path that starts with "-" stays a value.
    target = str(provenance["plugin"]) if manifest_file is None else f"--manifest={manifest_file}"
    head = ["coperceive", "model", "run", target, f"--model={spec.key}"]
    head += [f"--scenes={root}", f"--out={predictions}"]
    source, notes = _unrecorded(spec, rows)
    notes = checkpoint_notes + unrecorded_agents(predictions, [clean_run]) + notes
    tail = _option_flags(spec.options, options) + source
    python = provenance.get("plugin_python")
    tail += [f"--plugin-python={python}"] if isinstance(python, str) else []
    tail += [f"--protocol={protocol}"] if protocol is not None else []
    tail += ["--evaluate"] + ([f"--eval-preset={preset_id}"] if preset_id is not None else [])
    tail += [f"--eval-config={eval_config}"] if eval_config is not None else []
    runs: list[PlannedRun] = []
    for agent_id in sorted(by_agent):
        run_id = leave_one_out_run_id(clean_run, agent_id)
        if run_id in {run.run_id for run in runs}:
            raise ContributionError(
                f"two agents would share the run id {run_id!r}; change --run-id in one of the "
                "printed commands and pass that id to `eval contribution report`"
            )
        argv = [*head, f"--run-id={run_id}", f"--scene-ids={','.join(by_agent[agent_id])}"]
        argv += [f"--perturb={drop_spec(agent_id).canonical()}", *tail]
        runs.append(PlannedRun(agent_id, run_id, tuple(by_agent[agent_id]), tuple(argv)))
    report = ["coperceive", "eval", "contribution", "report", f"--root={root}"]
    report += [f"--predictions={predictions}"]
    report += [f"--manifest={manifest_file}"] if manifest_file is not None else []
    report += ["--json=contribution.json", "--csv=contribution.csv", "--", clean_run]
    report += [run.run_id for run in runs]
    return Plan(clean_run, scenes, tuple(runs), tuple(report), tuple(notes))


def _option_flags(declared: Mapping[str, object], recorded: object) -> list[str]:
    """``--option K=V`` for every recorded option whose value is not the manifest default."""
    flags: list[str] = []
    values = cast(dict[str, object], recorded) if isinstance(recorded, dict) else {}
    for name, value in sorted(values.items()):
        option = declared.get(name)
        if value is None or option is None or value == getattr(option, "default", None):
            continue
        text = ("true" if value else "false") if isinstance(value, bool) else str(value)
        flags.append(f"--option={name}={text}")
    return flags


def _recorded_md5(provenance: Mapping[str, object]) -> str | None:
    checkpoint = provenance.get("checkpoint")
    found = cast(dict[str, object], checkpoint) if isinstance(checkpoint, dict) else {}
    md5 = found.get("md5")
    return md5 if isinstance(md5, str) else None


def _checkpoint_option(
    run_id: str, spec: ModelSpec, provenance: Mapping[str, object], checkpoint: Path | None
) -> tuple[dict[str, object], list[str]]:
    """The clean run's options for the printed commands, and a note when one is left out.

    The model's declared checkpoint option is ``checkpoint``, whose MD5 must be the recorded
    one, else the recorded value while it is a file with that MD5. ``model run --slurm``
    gives the run the copy it staged into the job's scratch and run.json records that path,
    so such a value is not copied."""
    recorded = provenance.get("options")
    options = dict(cast(dict[str, object], recorded)) if isinstance(recorded, dict) else {}
    declared = spec.checkpoint
    if declared is None:
        if checkpoint is not None:
            raise ContributionError(
                f"model {spec.key} declares no checkpoint option, so --checkpoint has nothing "
                "to set; leave it out"
            )
        return options, []
    from coperceive.models.cache import CacheError, checkpoint_info

    md5 = _recorded_md5(provenance)
    if checkpoint is not None:
        path = checkpoint.resolve()
        try:
            found = checkpoint_info(path, None).md5
        except (CacheError, OSError) as error:
            raise ContributionError(
                f"--checkpoint {checkpoint} cannot be read ({error}); give the checkpoint file "
                f"run {run_id!r} was made with"
            ) from None
        if found != md5:
            raise ContributionError(
                f"--checkpoint {checkpoint} is not the checkpoint run {run_id!r} was made with "
                f"(its MD5 is {found}, run.json records {md5 or 'none'}); give that file"
            )
        options[declared.option] = str(path)
        return options, []
    value = options.get(declared.option)
    if not isinstance(value, str) or not value:
        return options, []
    stored = provenance.get("checkpoint")
    previous = cast(dict[str, object], stored) if isinstance(stored, dict) else None
    try:
        # Hashes the file only when its size or time differs from the recorded ones.
        here: str | None = checkpoint_info(Path(value), previous).md5
    except (CacheError, OSError):
        here = None
    if md5 is not None and here == md5:
        return options, []
    options.pop(declared.option, None)
    note = (
        f"the checkpoint path run.json records for --option={declared.option} is not a file "
        f"with the recorded MD5 ({md5 or 'none'}; a run made with --slurm records the copy in "
        "its job's scratch), so the commands leave that option out: plan again with "
        "--checkpoint FILE, the checkpoint file the clean run was given"
    )
    return options, [note]


def _unrecorded(spec: ModelSpec, rows: Sequence[Row]) -> tuple[list[str], list[str]]:
    """``--source`` when the clean run's outputs show a source other than the default, and a
    note for each input option of the clean run that run.json does not record."""
    names = [name for name, _ in spec.outputs.sources]
    used = sorted({row.source for row in rows})
    known = len(used) == 1 and used[0] in names
    flags = [f"--source={used[0]}"] if known and used[0] != names[0] else []
    notes: list[str] = []
    if len(names) > 1 and not known:
        notes.append("the model has more than one source: add the clean run's --source, if any")
    if "camera" in spec.inputs.modalities:
        notes.append(
            "the model reads camera images: add the clean run's --media-root options, if any; "
            "an image that cannot be found is left out of the frame"
        )
    if spec.inputs.raw:
        notes.append("the model reads raw files: add the clean run's --raw-root")
    return flags, notes


def render_plan(plan: Plan) -> str:
    """The plan as text that can be saved as a shell script: every line that is not a
    command starts with ``#``, and the ids in those lines are quoted."""
    lines = [f"# clean run {plan.clean_run!r}: {len(plan.scenes)} evaluated scenes"]
    for scene in plan.scenes:
        name = repr(scene.scene_id)
        if scene.model_ego is not None:
            lines.append(
                f"# scene {name}: not planned: its fused output is that of agent "
                f"{scene.model_ego!r}, while a faulted run keeps agent {scene.ego!r} as the ego"
            )
        elif not scene.dropped:
            lines.append(f"# scene {name}: no agent besides the ego, nothing to leave out")
        else:
            names = ", ".join(repr(agent_id) for agent_id in scene.dropped)
            lines.append(f"# scene {name}: ego {scene.ego!r} kept; left out in turn: {names}")
    lines += [f"# note (not in run.json): {note}" for note in plan.notes]
    lines.append(f"# {len(plan.runs)} leave-one-out runs; each drops one agent, never the ego:")
    for run in plan.runs:
        names = ", ".join(repr(scene_id) for scene_id in run.scene_ids)
        lines.append(f"# without agent {run.agent_id!r}: scenes {names}")
        lines.append(shlex.join(run.command))
    lines += ["# then, when every run above has finished:", shlex.join(plan.report)]
    return "\n".join(lines) + "\n"


# --- shared by the plan and the comparison ----------------------------------------------


def _clean_provenance(predictions: Path, run_id: str) -> dict[str, object]:
    provenance = dict(read_run_meta(predictions, run_id).provenance or {})
    if provenance.get("perturbation") is not None:
        raise ContributionError(
            f"run {run_id!r} was made with a fault spec; the clean run of a contribution set "
            "must have none. Name the run made without --perturb first"
        )
    if provenance.get("agents") is not None:
        raise ContributionError(
            f"run {run_id!r} was made with --agents {json.dumps(provenance['agents'])}; the clean "
            "run of a contribution set must leave the choice to the model. Make a run without "
            "--agents and name that one first"
        )
    return provenance


def unrecorded_agents(predictions: Path, run_ids: Sequence[str]) -> list[str]:
    """One note that names the runs whose run.json does not record ``--agents``, if any. Such
    a run is taken as made without the option, which nothing in it confirms."""
    missing = [
        run_id
        for run_id in run_ids
        if "agents" not in (read_run_meta(predictions, run_id).provenance or {})
    ]
    if not missing:
        return []
    names = ", ".join(repr(run_id) for run_id in missing)
    return [
        f"the agents of {names}: an earlier coperceive wrote the run, or its scenes were made "
        "with different --agents. It is taken as made without --agents; if that may be wrong, "
        "run its model run command again with --force and score it again"
    ]


def _model_spec(
    run_id: str, provenance: Mapping[str, object], manifest_file: Path | None
) -> ModelSpec:
    """The model the clean run was made with, from the installed plugin or ``manifest_file``."""
    from coperceive.models.registry import RegistryError, resolve_manifest
    from coperceive.models.spec import manifest_sha256, select_model

    name, key = provenance.get("plugin"), provenance.get("model")
    if not isinstance(name, str) or not isinstance(key, str):
        raise ContributionError(
            f"run {run_id!r} records no model (run.json has no provenance), so it cannot be "
            "the clean run of a contribution set; use a run made by `coperceive model run`"
        )
    try:
        manifest = resolve_manifest(name, manifest=manifest_file)
    except RegistryError as error:
        message = f"{error}; pass --manifest with the plugin's manifest file"
        raise ContributionError(message) from None
    if manifest.name != name or manifest_sha256(manifest) != provenance.get("manifest_sha256"):
        raise ContributionError(
            f"the manifest of plugin {manifest.name!r} is not the one run {run_id!r} was made "
            "with (name or manifest_sha256 differs); install the plugin version the run used, "
            "or pass --manifest with its manifest file"
        )
    return select_model(manifest, key)


def _evaluated(root: Path, predictions: Path, run_id: str) -> tuple[Row, ...]:
    rows = collect(root, predictions, run_id)
    if not rows:
        raise ContributionError(
            f"run {run_id!r} has no evaluated scene under {root}; run "
            f"`coperceive eval run {run_id}` first"
        )
    return rows


def _one_preset(run_id: str, rows: Sequence[Row]) -> tuple[str, str] | None:
    found = recorded_presets(rows)
    if len(found) != 1:
        raise ContributionError(
            f"the scenes of run {run_id!r} were not all scored under one evaluation preset; "
            f"run `coperceive eval run {run_id}` again over every scene first"
        )
    return found[0]


def _scoring(
    run_id: str, rows: Sequence[Row], provenance: Mapping[str, object], eval_config: Path | None
) -> tuple[str | None, str | None]:
    """The preset id and the protocol under which ``model run --evaluate`` scores the
    leave-one-out runs as the clean run was scored: the recorded preset, else the recorded
    protocol, else whichever protocol gives the clean run's config."""
    preset = _one_preset(run_id, rows)
    recorded = provenance.get("eval_protocol")
    first = recorded if isinstance(recorded, str) else None
    for protocol in [first] if preset else list(dict.fromkeys([first, *PROTOCOLS])):
        try:
            config, _ = resolve_scoring(
                eval_config,
                None if preset else protocol,
                None if preset is None else preset[0],
                preset_flag="--eval-preset",
                config_flag="--eval-config",
            )
        except ConfigError:
            continue
        if config_json(config) == rows[0].config:
            return (None if preset is None else preset[0]), (None if preset else protocol)
    raise ContributionError(
        f"the leave-one-out runs cannot be scored as run {run_id!r} was: neither its preset nor "
        "a protocol gives its config; pass --eval-config with the config file it was scored with"
    )


def _read_scenes(root: Path, rows: Sequence[Row]) -> dict[str, Scene]:
    directories = {path.name: path for path in scene_directories(root)}
    scene_ids = dict.fromkeys(row.scene_id for row in rows)
    return {scene_id: read_scene(directories[scene_id], points=False) for scene_id in scene_ids}


def _recorded_options(spec: ModelSpec, provenance: Mapping[str, object]) -> dict[str, object]:
    """The clean run's options as `model run` used them: the manifest's defaults, replaced
    by the values its run.json records."""
    defaults = {name: option.default for name, option in spec.options.items()}
    recorded = provenance.get("options")
    values = cast(dict[str, object], recorded) if isinstance(recorded, dict) else {}
    return {**defaults, **values}


def _plan_scenes(
    scenes: Mapping[str, Scene],
    rows: Sequence[Row],
    spec: ModelSpec,
    options: Mapping[str, object],
) -> dict[str, PlannedScene]:
    """Each scene's ego and agents. ``options`` are the clean run's recorded options."""
    from coperceive.models.batch import select_agents
    from coperceive.models.faults import FaultRefused, fault_ego

    planned: dict[str, PlannedScene] = {}
    for scene_id, scene in scenes.items():
        agents = select_agents(scene, spec, None)
        # The one ego rule of a faulted run, as `model run` applies it: the manifest's
        # inputs.ego rule read with the clean run's options, else the first agent the run
        # includes. So each planned run keeps the model's own ego. A scene the model takes
        # no agent of has nothing to plan and no ego, as before.
        try:
            ego = fault_ego(scene, spec, agents, options) if agents else None
        except FaultRefused as error:
            raise ContributionError(str(error)) from None
        here = [row for row in rows if row.scene_id == scene_id and row.source == SOURCE_FUSED]
        fused = sorted({row.agent_id for row in here if _has_boxes(row)})
        model_ego = fused[0] if fused and ego not in fused else None
        planned[scene_id] = PlannedScene(scene_id, ego, agents, model_ego)
    return planned


def _has_boxes(row: Row) -> bool:
    """Whether the output has a prediction in the scene. The evaluation scores every output
    of a run in each scene that has its agent, also one without any prediction there."""
    return bool(row.values.get("predictions"))


# --- the comparison --------------------------------------------------------------------


@dataclass(frozen=True)
class _Pred:
    row: int
    score: float
    status: str
    center: tuple[float, float, float]
    length: float


@dataclass(frozen=True)
class _Set:
    """The clean run of a comparison and what every leave-one-out run is checked against."""

    run_id: str
    rows: tuple[Row, ...]
    thresholds: tuple[float, ...]
    scenes: Mapping[str, Scene]
    planned: Mapping[str, PlannedScene]
    moved_m: float
    checkpoint_option: str | None


def contribution_report(
    root: Path,
    predictions: Path,
    clean_run: str,
    runs: Sequence[str],
    *,
    manifest_file: Path | None = None,
    moved_m: float = DEFAULT_MOVED_M,
) -> dict[str, object]:
    """The contribution document of ``clean_run`` and its leave-one-out ``runs``."""
    if not math.isfinite(moved_m) or moved_m < 0.0:
        raise ContributionError(f"--moved-m is {moved_m}; give a distance of at least 0 metres")
    if len(set(runs)) != len(runs) or clean_run in runs:
        raise ContributionError(
            "name the clean run once and each leave-one-out run once; "
            "`coperceive eval contribution plan` prints the command"
        )
    clean_provenance = _clean_provenance(predictions, clean_run)
    spec = _model_spec(clean_run, clean_provenance, manifest_file)
    rows = _evaluated(root, predictions, clean_run)
    preset = _one_preset(clean_run, rows)
    config = dict(rows[0].config or {})
    listed = cast(list[object], config.get("thresholds") or [])
    thresholds = tuple(float(cast(float, t)) for t in listed)
    scenes = _read_scenes(root, rows)
    planned = _plan_scenes(scenes, rows, spec, _recorded_options(spec, clean_provenance))
    option = None if spec.checkpoint is None else spec.checkpoint.option
    clean = _Set(clean_run, rows, thresholds, scenes, planned, moved_m, option)
    agents: list[dict[str, object]] = []
    seen: dict[str, str] = {}
    for run_id in runs:
        provenance = dict(read_run_meta(predictions, run_id).provenance or {})
        agent_id = dropped_agent(provenance.get("perturbation"))
        if agent_id is None:
            raise ContributionError(
                f"run {run_id!r} does not drop exactly one agent (its fault spec must be one "
                f"agents block with drop true and nothing else); {_REMAKE}"
            )
        if agent_id in seen:
            raise ContributionError(
                f"runs {seen[agent_id]!r} and {run_id!r} both drop agent {agent_id!r}; keep one"
            )
        seen[agent_id] = run_id
        run_rows = _evaluated(root, predictions, run_id)
        _refuse_unrelated(clean, clean_provenance, run_id, provenance, run_rows)
        _refuse_scenes(clean, run_id, agent_id, {row.scene_id for row in run_rows})
        agents.append(_agent(predictions, clean, run_id, agent_id, run_rows))
    agents.sort(key=lambda item: str(item["agent_id"]))
    document: dict[str, object] = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "clean_run": clean_run,
        "evaluation": {
            "protocol": protocol_label(rows),
            "preset": None if preset is None else {"id": preset[0], "sha256": preset[1]},
            "thresholds": list(thresholds),
            "display_threshold": config.get("display_threshold"),
        },
        "moved_m": float(moved_m),
        "difference": DIFFERENCE,
        "measure": dict(MEASURE),
        "agents": agents,
    }
    problems = check_document(document)
    if problems:
        raise ContributionError(
            f"the contribution document is not valid ({len(problems)} problems, first: "
            f"{problems[0]}); nothing was written. Please report this as a bug."
        )
    return document


def _identity(provenance: Mapping[str, object], checkpoint_option: str | None) -> dict[str, object]:
    """What two runs of one contribution set share. The declared checkpoint option names
    where the file was (a Slurm job records the copy staged into its own scratch), so it is
    left out when the run recorded the checkpoint's MD5, which is compared instead."""
    keys = (
        *("plugin", "plugin_version", "model", "manifest_sha256", "options", "plugin_python"),
        "agents",  # not recorded reads as the model's own choice; unrecorded_agents says so
    )
    out = {key: provenance.get(key) for key in keys}
    md5 = _recorded_md5(provenance)
    options = out["options"]
    if checkpoint_option is not None and md5 is not None and isinstance(options, dict):
        out["options"] = {
            key: value
            for key, value in cast(dict[str, object], options).items()
            if key != checkpoint_option
        }
    out["checkpoint md5"] = md5
    return out


def _refuse_unrelated(
    clean: _Set,
    clean_provenance: Mapping[str, object],
    run_id: str,
    provenance: Mapping[str, object],
    rows: Sequence[Row],
) -> None:
    """The refusals for a run that is not a leave-one-out run of the clean run."""
    pair = f"runs {clean.run_id!r} and {run_id!r} do not belong together"
    mine = _identity(clean_provenance, clean.checkpoint_option)
    theirs = _identity(provenance, clean.checkpoint_option)
    for key, value in mine.items():
        if value != theirs[key]:
            raise ContributionError(
                f"{pair}: their {key} differs ({json.dumps(value, sort_keys=True)} vs "
                f"{json.dumps(theirs[key], sort_keys=True)}); a leave-one-out run uses the "
                f"clean run's model, checkpoint and options: {_REMAKE}"
            )
    if rows[0].config != clean.rows[0].config:
        raise ContributionError(
            f"{pair}: they were evaluated under different configs ({protocol_label(clean.rows)} "
            f"vs {protocol_label(rows)}); score both with one config or preset"
        )
    if recorded_presets(rows) != recorded_presets(clean.rows):
        raise ContributionError(
            f"{pair}: they were not scored under the same evaluation preset; run "
            f"`coperceive eval run {run_id}` again with the clean run's preset"
        )
    if provenance.get("status") != "complete":
        raise ContributionError(
            f"run {run_id!r} did not run every scene it was given "
            f"({provenance.get('reason')}); run it again to completion"
        )
    evaluated = {row.scene_id for row in rows}
    completed = cast(list[object], provenance.get("completed_scenes") or [])
    for scene_id in sorted(str(item) for item in completed):
        if scene_id not in evaluated:
            raise ContributionError(
                f"scene {scene_id!r} of run {run_id!r} is not evaluated; run "
                f"`coperceive eval run {run_id}` again over every scene"
            )


def _refuse_scenes(clean: _Set, run_id: str, agent_id: str, ran: set[str]) -> None:
    """A leave-one-out run covers exactly the scenes the plan gives its agent."""
    for scene_id in sorted(ran | set(clean.planned)):
        planned = clean.planned.get(scene_id)
        if planned is None:
            raise ContributionError(
                f"runs {clean.run_id!r} and {run_id!r} do not belong together: scene "
                f"{scene_id!r} is not an evaluated scene of the clean run; evaluate it there "
                f"(`coperceive eval run {clean.run_id}`), or {_REMAKE}"
            )
        reason = planned.not_run(agent_id)
        if scene_id in ran and reason is not None:
            raise ContributionError(
                f"run {run_id!r} leaves agent {agent_id!r} out in scene {scene_id!r}, which the "
                f"plan does not do ({NOT_RUN[reason]}); {_REMAKE}"
            )
        if scene_id not in ran and reason is None:
            raise ContributionError(
                f"run {run_id!r} did not run scene {scene_id!r}, in which agent {agent_id!r} "
                "cooperates, so its result would cover fewer scenes than the clean run; run the "
                "plan's command for this agent again (it lists every such scene and skips the "
                "scenes already done)"
            )


def _recorded(
    predictions: Path, run_id: str, scene_id: str, agent_id: str
) -> tuple[str, frozenset[int]]:
    """The ego the faulted run kept in ``scene_id`` and the frame times at which it recorded
    ``agent_id`` as left out, from its ``frames.json``. ``model run`` applies a spec only at
    the ego's pose times; other frames are sent unchanged, so the agent is not dropped there."""
    path = predictions / run_id / "perturbed" / scene_id / "frames.json"
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ContributionError(
            f"run {run_id!r} has no readable perturbed/{scene_id}/frames.json ({error}); "
            "make the run with `coperceive model run`, which writes it"
        ) from None
    document = cast(dict[str, object], loaded) if isinstance(loaded, dict) else {}
    ego, frames = document.get("ego_agent_id"), document.get("frames")
    if not isinstance(ego, str) or not isinstance(frames, list):
        raise ContributionError(
            f"perturbed/{scene_id}/frames.json of run {run_id!r} names no ego or no frames; "
            "make the run again with `coperceive model run`"
        )
    times: set[int] = set()
    for frame in cast(list[object], frames):
        entry = cast(dict[str, object], frame) if isinstance(frame, dict) else {}
        listed = cast(list[object], entry.get("agents") or [])
        time_us = entry.get("time_us")
        for item in (cast(dict[str, object], x) for x in listed if isinstance(x, dict)):
            left_out = item.get("agent_id") == agent_id and item.get("present") is False
            if left_out and isinstance(time_us, int):
                times.add(time_us)
    return ego, frozenset(times)


def _agent(
    predictions: Path, clean: _Set, run_id: str, agent_id: str, rows: Sequence[Row]
) -> dict[str, object]:
    """One agent of the document: its scenes and their outputs, and the agent's totals over
    the ego's result (the ego's fused output, or every output of the ego when it has none)."""
    without = {row.key: row for row in rows}
    pooled_all: list[Row] = []
    pooled_without: list[Row] = []
    scene_items: list[dict[str, object]] = []
    counts: dict[str, int] = dict.fromkeys(COUNT_KEYS, 0)
    net = frames = 0
    for scene_id in dict.fromkeys(row.scene_id for row in rows):
        ego = clean.planned[scene_id].ego
        recorded, left_out = _recorded(predictions, run_id, scene_id, agent_id)
        if recorded != ego:
            raise ContributionError(
                f"run {run_id!r} kept agent {recorded!r} as the ego of scene {scene_id!r}, but "
                f"the plan keeps {ego!r} (the ego rule of `model run` for a fault spec); "
                f"{_REMAKE}, without --agents"
            )
        # The agent's own outputs are not compared: it still has boxes in frames where the
        # run's ego has no pose, which `model run` sends unchanged.
        # An output without a prediction in either run is compared only when both have it.
        kept = [row for row in clean.rows if row.scene_id == scene_id and row.agent_id != agent_id]
        kept = [row for row in kept if row.key in without or _has_boxes(row)]
        compared = {row.key for row in kept}
        theirs = [row for row in rows if row.scene_id == scene_id and row.agent_id != agent_id]
        extra = [row.output for row in theirs if row.key not in compared and _has_boxes(row)]
        missing = [row.output for row in kept if row.key not in without]
        if not kept or missing or extra:
            raise ContributionError(
                f"runs {clean.run_id!r} and {run_id!r} do not belong together: in scene "
                f"{scene_id!r} the scored outputs differ (only in the clean run: "
                f"{missing or 'none'}; only in {run_id!r}: {extra or 'none'}; outputs left "
                f"to compare: {len(kept)}); {_REMAKE}, with the clean run's --source"
            )
        mine = [row.key for row in kept if row.agent_id == ego]
        result = {key for key in mine if key[2] == SOURCE_FUSED} or set(mine)
        outputs: list[dict[str, object]] = []
        for row in kept:
            item = _output(predictions, clean, run_id, row, left_out, row.key in result)
            item.update(_triple(row.values, without[row.key].values, clean.thresholds))
            outputs.append(item)
            if row.key not in result:
                continue
            pooled_all.append(row)
            pooled_without.append(without[row.key])
            for name, value in cast(dict[str, int], item["counts"]).items():
                counts[name] += value
            net += cast(int, item["net_detections"])
            frames += cast(int, item["frames_with_agent"])
        scene_items.append({"scene_id": scene_id, "ego": ego, "outputs": outputs})
    not_run: list[dict[str, object]] = []
    for scene_id, planned in clean.planned.items():
        reason = planned.not_run(agent_id)
        if reason is not None and agent_id in {a.agent_id for a in clean.scenes[scene_id].agents}:
            not_run.append({"scene_id": scene_id, "reason": reason})
    pooled = _triple(
        aggregate(pooled_all, clean.thresholds),
        aggregate(pooled_without, clean.thresholds),
        clean.thresholds,
    )
    return {
        "agent_id": agent_id,
        "run": run_id,
        "frames_with_agent": frames,
        "net_detections": net,
        "measure": net / frames if frames else None,
        "counts": counts,
        **pooled,
        "scenes_not_run": not_run,
        "scenes": scene_items,
    }


def _output(
    predictions: Path,
    clean: _Set,
    run_id: str,
    row: Row,
    left_out: frozenset[int],
    ego_result: bool,
) -> dict[str, object]:
    """Box-by-box change and the measure's terms of one scored output of one scene.
    ``left_out`` holds the frame times at which the run left the agent out."""
    samples = clean.scenes[row.scene_id].pose_times(row.agent_id)
    left = _predictions(predictions, clean.run_id, row)
    right = _predictions(predictions, run_id, row)
    counts: dict[str, int] = dict.fromkeys(COUNT_KEYS, 0)
    changes: list[dict[str, object]] = []
    net = 0
    for key in sorted(set(left) | set(right)):
        time_us, category = key
        a, b = left.get(key, []), right.get(key, [])
        here = time_us in left_out
        if here:
            net += sum(_sign(p.status) for p in a) - sum(_sign(p.status) for p in b)
        for change, first, second, shift in _changes(a, b, clean.moved_m):
            counts[change] += 1
            status = tuple(None if box is None else box.status for box in (first, second))
            if change == "kept" and status[0] == status[1]:
                continue
            counts["changed_without_agent"] += 0 if here else 1
            changes.append(
                {
                    "time_us": time_us,
                    "category": category,
                    "change": change,
                    "agent_present": here,
                    "row_all": None if first is None else first.row,
                    "row_without": None if second is None else second.row,
                    "score_all": None if first is None else first.score,
                    "score_without": None if second is None else second.score,
                    "status_all": status[0],
                    "status_without": status[1],
                    "shift_m": shift,
                }
            )
    frames = sum(1 for time_us in samples if time_us in left_out)
    return {
        "agent_id": row.agent_id,
        "source": row.source,
        "ego_result": ego_result,
        "frames": len(samples),
        "frames_with_agent": frames,
        "net_detections": net,
        "measure": net / frames if frames else None,
        "counts": counts,
        "changes": changes,
    }


def _sign(status: str) -> int:
    return 1 if status == TP else -1


def _predictions(predictions: Path, run_id: str, row: Row) -> dict[tuple[int, str], list[_Pred]]:
    """The counted predictions (tp or fp) of one output, per time and class, in row order."""
    directory = scene_output_dir(predictions, run_id, row.scene_id)
    table = read_matches(directory, columns=_MATCH_COLUMNS)
    items = cast(list[dict[str, object]], table.to_pylist())
    out: dict[tuple[int, str], list[_Pred]] = {}
    for item in sorted(items, key=lambda entry: cast(int, entry["row"] or 0)):
        if item["kind"] != "prediction" or (item["agent_id"], item["source"]) != row.output:
            continue
        status = str(item["status"])
        if status not in (TP, FP):
            continue
        x, y, z = (float(cast(float, item[axis])) for axis in ("cx", "cy", "cz"))
        box = _Pred(
            int(cast(int, item["row"])),
            float(cast(float, item["score"])),
            status,
            (x, y, z),
            float(cast(float, item["length"])),
        )
        out.setdefault((int(cast(int, item["time_us"])), str(item["category"])), []).append(box)
    return out


Change = tuple[str, _Pred | None, _Pred | None, float | None]


def _changes(a: Sequence[_Pred], b: Sequence[_Pred], moved_m: float) -> list[Change]:
    """Pairs of the same object, nearest world centres first, within the evaluator's gate of a
    computed pair: ``max(2 m, half the longer length)``. Unpaired boxes are lost or gained."""
    candidates: list[tuple[float, int, int]] = []
    for i, first in enumerate(a):
        for j, second in enumerate(b):
            distance = math.dist(first.center, second.center)
            gate = max(PAIR_MIN_GATE_M, PAIR_SIZE_FRACTION * max(first.length, second.length))
            if distance <= gate:
                candidates.append((distance, i, j))
    candidates.sort()
    used_a: set[int] = set()
    used_b: set[int] = set()
    out: list[Change] = []
    for distance, i, j in candidates:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        out.append(("moved" if distance > moved_m else "kept", a[i], b[j], distance))
    out += [("lost", box, None, None) for i, box in enumerate(a) if i not in used_a]
    out += [("gained", None, box, None) for j, box in enumerate(b) if j not in used_b]
    return out


def _metrics(values: Mapping[str, object], thresholds: Sequence[float]) -> dict[str, object]:
    out: dict[str, object] = {key: values.get(key) for key in METRIC_KEYS}
    out["ap"] = {threshold_key(t): values.get(ap_column(t)) for t in thresholds}
    return out


def _triple(
    a: Mapping[str, object], b: Mapping[str, object], thresholds: Sequence[float]
) -> dict[str, object]:
    left, right = _metrics(a, thresholds), _metrics(b, thresholds)
    difference = {key: _minus(left[key], right[key]) for key in METRIC_KEYS}
    ap_a, ap_b = cast(dict[str, object], left["ap"]), cast(dict[str, object], right["ap"])
    difference["ap"] = {key: _minus(ap_a[key], ap_b[key]) for key in ap_a}
    return {"all": left, "without": right, "difference": difference}


def _minus(a: object, b: object) -> object:
    if isinstance(a, bool) or isinstance(b, bool):
        return None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a - b
    return None


# --- the document: checker, CSV, text --------------------------------------------------
#
# Kept by hand in step with docs/spec/contribution.schema.json. A string names a value
# rule, a tuple is a choice of values, a dict is an object with exactly those keys, and a
# one-item list is a list of that shape.


def _number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _integer(value: object) -> bool:
    return _number(value) and float(cast(float, value)).is_integer()


def _ap_table(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    items = cast(dict[object, object], value).items()
    return all(isinstance(key, str) and (item is None or _number(item)) for key, item in items)


_RULES: Mapping[str, Callable[[object], bool]] = {
    "int": _integer,
    "int?": lambda value: value is None or _integer(value),
    "count": lambda value: _integer(value) and cast(float, value) >= 0,
    "count?": lambda value: value is None or (_integer(value) and cast(float, value) >= 0),
    "num?": lambda value: value is None or _number(value),
    "amount": lambda value: _number(value) and cast(float, value) >= 0,
    "amount?": lambda value: value is None or (_number(value) and cast(float, value) >= 0),
    "text": lambda value: isinstance(value, str) and value != "",
    "bool": lambda value: isinstance(value, bool),
    "ap": _ap_table,
}
_METRICS: dict[str, object] = {"tp": "int?", "fp": "int?", "miss": "int?", "precision": "num?"}
_METRICS.update({"recall": "num?", "ap": "ap"})
_TRIPLE = dict.fromkeys(SIDES, _METRICS)
_CHANGE: dict[str, object] = {
    "time_us": "int",
    "category": "text",
    "change": CHANGES,
    "agent_present": "bool",
    "row_all": "count?",
    "row_without": "count?",
    "score_all": "num?",
    "score_without": "num?",
    "status_all": (TP, FP, None),
    "status_without": (TP, FP, None),
    "shift_m": "amount?",
}
_TERMS: dict[str, object] = {
    "frames_with_agent": "count",
    "net_detections": "int",
    "measure": "num?",
    "counts": dict.fromkeys(COUNT_KEYS, "count"),
}
_OUTPUT: dict[str, object] = {"agent_id": "text", "source": "text", "ego_result": "bool"}
_OUTPUT["frames"] = "count"
_OUTPUT.update({**_TERMS, **_TRIPLE, "changes": [_CHANGE]})
_SCENE = {"scene_id": "text", "ego": "text", "outputs": [_OUTPUT]}
_AGENT: dict[str, object] = {"agent_id": "text", "run": "text", **_TERMS, **_TRIPLE}
_AGENT["scenes_not_run"] = [{"scene_id": "text", "reason": tuple(NOT_RUN)}]
_AGENT["scenes"] = [_SCENE]
_DOCUMENT: dict[str, object] = {
    "format": (FORMAT,),
    "format_version": (FORMAT_VERSION,),
    "clean_run": "text",
    "evaluation": {
        "protocol": "text",
        "preset": "preset",
        "thresholds": ["amount"],
        "display_threshold": "amount",
    },
    "moved_m": "amount",
    "difference": (DIFFERENCE,),
    "measure": {key: (value,) for key, value in MEASURE.items()},
    "agents": [_AGENT],
}


def _check(value: object, shape: object, path: str, problems: list[str]) -> None:
    if shape == "preset":
        if value is not None:
            _check(value, {"id": "text", "sha256": "text"}, path, problems)
    elif isinstance(shape, str):
        if not _RULES[shape](value):
            problems.append(f"{path}: expected {shape}")
    elif isinstance(shape, tuple):
        choices = cast(tuple[object, ...], shape)
        if not any(value == choice and type(value) is type(choice) for choice in choices):
            problems.append(f"{path}: expected one of {list(choices)}")
    elif isinstance(shape, list):
        if not isinstance(value, list):
            problems.append(f"{path}: expected a list")
            return
        item_shape = cast(list[object], shape)[0]
        for index, item in enumerate(cast(list[object], value)):
            _check(item, item_shape, f"{path}[{index}]", problems)
    else:
        keys = cast(dict[str, object], shape)
        if not isinstance(value, dict):
            problems.append(f"{path}: expected an object")
            return
        table = cast(dict[str, object], value)
        problems += [f"{path}: missing {key}" for key in keys if key not in table]
        problems += [f"{path}: unexpected {key}" for key in table if key not in keys]
        for key, child in keys.items():
            if key in table:
                _check(table[key], child, f"{path}.{key}", problems)


def check_document(document: object) -> list[str]:
    """Problems that stop a reader of a version 1 contribution document; empty when none."""
    problems: list[str] = []
    _check(document, _DOCUMENT, "$", problems)
    return problems


def document_text(document: Mapping[str, object]) -> str:
    return json.dumps(document, indent=2, allow_nan=False) + "\n"


def _threshold_keys(document: Mapping[str, object]) -> list[str]:
    evaluation = cast(dict[str, object], document["evaluation"])
    return [threshold_key(t) for t in cast(list[float], evaluation["thresholds"])]


def csv_header(keys: Sequence[str]) -> list[str]:
    """The columns of the table export; ``keys`` are the evaluation's threshold keys."""
    head = ["agent_id", "run", "scene_id", "output_agent_id", "source", "ego_result", "frames"]
    head += ["frames_with_agent", "net_detections", "measure", *COUNT_KEYS]
    names = [*METRIC_KEYS, *(f"ap_{key}" for key in keys)]
    return head + [f"{name}_{side}" for name in names for side in SIDES]


def csv_text(document: Mapping[str, object]) -> str:
    """One row per agent, scene and scored output, then the agent's ``all`` row: its totals
    over the ego's result."""
    keys = _threshold_keys(document)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(csv_header(keys))
    for agent in cast(list[dict[str, object]], document["agents"]):
        lines: list[tuple[str, dict[str, object]]] = []
        for scene in cast(list[dict[str, object]], agent["scenes"]):
            for output in cast(list[dict[str, object]], scene["outputs"]):
                lines.append((str(scene["scene_id"]), output))
        frames = sum(cast(int, item["frames"]) for _scene, item in lines if item["ego_result"])
        total = {**agent, "agent_id": "", "source": "", "ego_result": None, "frames": frames}
        for scene_id, item in [*lines, ("all", total)]:
            cells: list[object] = [agent["agent_id"], agent["run"], scene_id, item["agent_id"]]
            cells += [item[key] for key in ("source", "ego_result", "frames", "frames_with_agent")]
            cells += [item["net_detections"], item["measure"]]
            cells += [cast(dict[str, object], item["counts"])[key] for key in COUNT_KEYS]
            sides = [cast(dict[str, object], item[side]) for side in SIDES]
            cells += [side[name] for name in METRIC_KEYS for side in sides]
            for key in keys:
                cells += [cast(dict[str, object], side["ap"])[key] for side in sides]
            writer.writerow([_cell(value) for value in cells])
    return buffer.getvalue()


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value) if isinstance(value, (int, float)) else str(value)


def render_summary(document: Mapping[str, object]) -> str:
    keys = _threshold_keys(document)
    evaluation = cast(dict[str, object], document["evaluation"])
    lines = [
        f"clean run {document['clean_run']}; protocol: {evaluation['protocol']}",
        f"measure: {MEASURE['name']}, in {MEASURE['unit']} = {MEASURE['formula']}",
        f"differences: {DIFFERENCE}; a box that moved more than {document['moved_m']} m is moved",
        "per agent, over the ego's result:",
    ]
    columns = ["agent", "run", "frames with agent", *CHANGES, "measure"]
    lines.append("\t".join(columns + [f"mAP@{key} all/without/difference" for key in keys]))
    for agent in cast(list[dict[str, object]], document["agents"]):
        counts = cast(dict[str, int], agent["counts"])
        aps = [cast(dict[str, object], cast(dict[str, object], agent[s])["ap"]) for s in SIDES]
        cells = [str(agent["agent_id"]), str(agent["run"]), str(agent["frames_with_agent"])]
        cells += [str(counts[name]) for name in CHANGES] + [_short(agent["measure"])]
        cells += ["/".join(_short(ap[key]) for ap in aps) for key in keys]
        lines.append("\t".join(cells))
        if counts["changed_without_agent"]:
            lines.append(
                f"note: {counts['changed_without_agent']} listed boxes changed in frames where "
                f"agent {agent['agent_id']!r} was not left out: from inference that does not "
                "repeat, or from a model that carries state between frames"
            )
    return "\n".join(lines) + "\n"


def _short(value: object) -> str:
    return f"{cast(float, value):.3f}" if _number(value) else "n/a"
