# SPDX-License-Identifier: Apache-2.0
"""``coperceive repro rerun``: plan the cluster job of a capsule again, and submit it on request.

A capsule's ``job`` block holds what the job script was written from, with every path as a
named binding. A rerun binds each name to a path on this machine, compares the fingerprints
the capsule records of the job's inputs with the bound files and with how this coperceive
would score the run, rebuilds the options of ``coperceive model run`` from the block and
renders the job with the same reference renderer (``plan_sbatch``, ADR 0021), with the time
limit and the estimate pinned from the capsule. So the same bindings and the same run id give
the same script, byte for byte; by default the rerun gets a new run id.

Nothing is written before every check has passed. A fingerprint that does not match refuses
the rerun and names the field, unless its binding (or ``evaluation``, for the scoring step)
was named with ``--accept-changed``; each accepted change is then printed and written into
the new run's rerun record (``<out>/.slurm/<run_id>.rerun.json``). A fingerprint that the
bound files cannot answer is printed as a note and listed in the record. A rerun never adds
``--force`` by itself, and it submits only when asked, through the same ``sbatch`` call as
``model run --slurm --submit``.

This is not ``coperceive export rerun``, which writes a recording for the Rerun viewer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from coperceive.code_state import recorded_code, rerun_notes, tree_code
from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import ConfigError
from coperceive.evaluation.scoring import config_sha256, resolve_scoring
from coperceive.models.batch import RunOptions
from coperceive.models.jobspec import JOB_SPEC_SUFFIX
from coperceive.models.registry import resolve_manifest
from coperceive.models.runner import check_plugin_python
from coperceive.models.slurm import (
    SLURM_DIR,
    EstimatePart,
    PinnedTime,
    PlanFiles,
    SlurmPlan,
    plan_sbatch,
    plan_scenes,
    submit,
    write_plan_files,
)
from coperceive.models.spec import ModelSpec, check_options, select_model
from coperceive.repro.capsule_export import CHECKPOINT_LIMIT, FileDigest, digest_file
from coperceive.repro.experiment import ArrayTaskRef, Binding, BindingRef, JobSpec, scratch_text
from coperceive.repro.export import check_card, repo_commit
from coperceive.repro.schema import CAPSULE_VERSION, ReproError, fits
from coperceive.robustness.repair import RepairSelection
from coperceive.robustness.spec import load_perturbation
from coperceive.viewdata import pose_times

#: The largest capsule file a rerun reads.
CAPSULE_LIMIT = 64 << 20
RECORD_SUFFIX = ".rerun.json"
RECORD_SCHEMA = "coperceive-rerun"
RECORD_VERSION = 1
# The names a job spec gives its paths (docs/spec/repro-card.md). `option-<name>` is a model
# option; `media-<n>` the n-th media root.
_FIXED = frozenset(
    {
        "manifest",
        "scenes",
        "out",
        "python",
        "logs",
        "results",
        "coperceive",
        "raw",
        "artifacts",
        "eval_config",
        "plugin_python",
    }
)
_MEDIA = re.compile(r"media-([1-9][0-9]*)")
# The job writes these folders, so they need not exist before it runs.
_OUTPUTS = frozenset({"out", "logs", "results"})
# Folders whose hash is the sha256 of the listing of files the job stages from them.
_LISTINGS = ("scenes", "raw")
_KINDS = {"file": "a file", "dir": "a folder", "interpreter": "an interpreter"}
# Not a binding: the name `--accept-changed` takes for how the job scores the run.
EVALUATION = "evaluation"
# The same for the repair method of the job, as it is installed here.
REPAIR = "repair"
DATASET_FILE = "dataset.json"


@dataclass(frozen=True)
class RerunRequest:
    """What ``repro rerun`` was given: the capsule, a path for each binding name (as typed),
    the run id (``None``: a new one) and the names accepted as changed (bindings,
    ``evaluation`` or ``repair``)."""

    capsule: Path
    bindings: Mapping[str, str]
    run_id: str | None = None
    accept_changed: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Check:
    """One fact the capsule records, beside what the bound files give now. ``binding`` is the
    name ``--accept-changed`` takes for it; ``why`` says, where it helps, how the two can
    differ (it is part of the refusal, not of the rerun record)."""

    binding: str
    field: str
    recorded: object
    found: object
    why: str | None = None

    @property
    def matches(self) -> bool:
        return self.recorded == self.found


@dataclass(frozen=True)
class Rerun:
    """The planned job of a capsule, before anything is written."""

    plan: SlurmPlan
    run_id: str
    out_root: Path
    capsule_id: str
    experiment_id: str
    rerun_of: str
    accepted: tuple[Check, ...]
    unchecked: tuple[str, ...]
    # Whether the script is the one the capsule records; None for another run id.
    same_script: bool | None
    # The task of a job array that the capsule's run was; None when it had a job of its own.
    array: ArrayTaskRef | None = None
    # What is known of the code of the capsule's run beside the bound coperceive tree.
    notes: tuple[str, ...] = ()

    def record(self) -> str:
        """The text of the rerun record: which capsule this run comes from, and every
        recorded fact that was accepted as changed. It holds ids, hashes and field names,
        never a path."""
        document: dict[str, object] = {
            "schema": RECORD_SCHEMA,
            "schema_version": RECORD_VERSION,
            "capsule_id": self.capsule_id,
            "experiment_id": self.experiment_id,
            "rerun_of": self.rerun_of,
            "run_id": self.run_id,
            "script_sha256": _sha256(self.plan.script),
            "same_script": self.same_script,
            "accepted_changes": [
                {
                    "binding": check.binding,
                    "field": check.field,
                    "recorded": check.recorded,
                    "found": _storable(check),
                }
                for check in self.accepted
            ],
            "unchecked": list(self.unchecked),
        }
        if self.notes:
            document["notes"] = list(self.notes)
        return json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"

    def messages(self) -> list[str]:
        """The warning and note lines a rerun prints beside the script."""
        lines = [
            f"warning: {check.field} is {_shown(check.recorded)} in the capsule and "
            f"{_shown(check.found)} now; {check.binding} was accepted as changed with "
            "--accept-changed, and the rerun record says so"
            for check in self.accepted
        ]
        if self.array is not None:
            task = self.array
            number = "" if task.job_id is None else f" (job {task.job_id})"
            lines.append(
                f"note: {self.rerun_of} was task {task.task_index} of the {task.tasks} tasks of "
                f"the job array of the {task.kind} {task.run_id}{number}. This script runs that "
                "one cell as a single job, with the same model command; it is not the array's "
                "script and submits no other cell"
            )
        lines.extend(f"note: {text}" for text in self.notes)
        lines.extend(f"note: not checked: {text}" for text in self.unchecked)
        if self.same_script is False:
            lines.append(
                "warning: the script is not the one the capsule records: the bindings name "
                "other paths than the job was planned with, a change was accepted, or this "
                "coperceive writes job scripts differently from the one that planned it"
            )
        return lines


def parse_bindings(values: Sequence[str]) -> dict[str, str]:
    """``--bind NAME=PATH`` values as a mapping, each path as typed. A leading ``~`` is
    expanded later, once, for every use of the path (a shell leaves it in ``NAME=~/x``)."""
    bound: dict[str, str] = {}
    for value in values:
        name, sep, path = value.partition("=")
        if not sep or not name or not path:
            raise ReproError(f"--bind expects NAME=PATH, got {value!r}.")
        if name in bound:
            raise ReproError(f"--bind {name} is given twice; give each name one path.")
        bound[name] = path
    return bound


def plan_rerun(request: RerunRequest) -> Rerun:
    """The capsule's job, planned again with ``request``'s bindings. Raises ``ReproError``,
    which says what to change, when a binding is missing or does not fit, or a recorded
    fingerprint differs from the bound file and its binding was not accepted as changed."""
    try:
        return _plan(request)
    except ReproError:
        raise
    except (CoperceiveError, OSError) as error:
        raise ReproError(f"The capsule's job cannot be planned again: {error}") from None


def _plan(request: RerunRequest) -> Rerun:
    card = _read_capsule(request.capsule)
    job = JobSpec.from_json(card["job"])
    if job.renderer.name != "cli":
        raise ReproError(
            "The capsule's job was written by the desktop app, whose job script differs "
            "from the command line's on the lines ADR 0021 lists, so this command cannot "
            "write it again byte for byte. Run it again from the app."
        )
    bound = _bind(job, request.bindings)
    unknown = sorted(
        request.accept_changed - set(bound) - {EVALUATION} - ({REPAIR} if job.repair else set())
    )
    if unknown:
        method = f", and {REPAIR} for its repair method" if job.repair else ""
        raise ReproError(
            f"--accept-changed {unknown[0]}: the capsule's job has no binding of that name. "
            f"Its names are: {', '.join(bound)}, and {EVALUATION} for how the job scores "
            f"the run{method}."
        )
    manifest = resolve_manifest(None, manifest=Path(bound["manifest"]))
    spec = select_model(manifest, job.model)
    options = _options(job, bound)
    experiment = cast(dict[str, object], card["experiment"])
    checks, unchecked = _file_checks(experiment, job, bound, spec, options)
    scoring, not_scored = _scoring_checks(experiment, options)
    checks.extend(scoring)
    unchecked.extend(not_scored)
    _refuse(checks, request.accept_changed)
    out_root = Path(bound["out"])
    run_id = request.run_id if request.run_id is not None else _new_run_id(job.run_id, out_root)
    scenes = plan_scenes(Path(bound["scenes"]), job.scene_ids)
    slurm = job.slurm
    parts = tuple(
        EstimatePart(part.model, part.source, part.staging_s, part.conversion_s, part.per_sample_s)
        for part in slurm.estimate.models
    )
    plan = plan_sbatch(
        manifest,
        spec,
        scenes_root=Path(bound["scenes"]),
        scenes=scenes,
        run_id=run_id,
        out_root=out_root,
        options=options,
        python=Path(bound["python"]),
        logs_dir=Path(bound["logs"]),
        results_dir=Path(bound["results"]),
        partition=slurm.partition,
        scratch_template=scratch_text(slurm.scratch_template),
        repo_root=Path(bound["coperceive"]),
        gres=slurm.gres if slurm.own_gres else None,
        constraint=slurm.constraint if slurm.own_constraint else None,
        pinned=PinnedTime(time=slurm.time, samples=slurm.estimate.samples, parts=parts),
    )
    samples = sum(len(pose_times(scene)) for scene in scenes.values())
    later = _plan_checks(experiment, job, plan, manifest.name, samples)
    _refuse(later, request.accept_changed)
    same: bool | None = None
    if run_id == job.run_id and job.script_sha256 is not None:
        same = _sha256(plan.script) == job.script_sha256
    ran = recorded_code(cast(dict[str, dict[str, object]], card["run"])["code"])
    return Rerun(
        plan=plan,
        run_id=run_id,
        out_root=out_root,
        capsule_id=str(card["id"]),
        experiment_id=str(experiment["id"]),
        rerun_of=job.run_id,
        accepted=tuple(check for check in (*checks, *later) if not check.matches),
        unchecked=tuple(unchecked),
        same_script=same,
        array=job.array,
        notes=rerun_notes(ran, tree_code(Path(bound["coperceive"]))),
    )


def _read_capsule(path: Path) -> dict[str, object]:
    """The capsule at ``path``, after the whole card check; refused when it has no job."""
    try:
        if path.stat().st_size > CAPSULE_LIMIT:
            raise ReproError(f"The capsule {path} is over {CAPSULE_LIMIT} bytes.")
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReproError(f"Could not read the capsule {path}: {error}.") from None
    document = cast(dict[str, object], loaded) if isinstance(loaded, dict) else {}
    if document.get("schema_version") != CAPSULE_VERSION:
        raise ReproError(
            f"{path} is not a capsule (repro card version 2), and only a capsule records the "
            "job of a run. Export one with coperceive repro export --capsule."
        )
    problems = check_card(document)
    if problems:
        raise ReproError(f"The capsule {path} does not pass its check: {problems[0]}")
    if document["job"] is None:
        raise ReproError(
            f"The capsule {path} records no job, so there is no job script to write again. "
            "The common cause is a run an earlier version of the desktop app submitted; a run "
            "made on one machine, or planned before job specs were written (or, for a task of a "
            "job array, before arrays kept them), has none either. To run it again, plan it with "
            "coperceive model run --slurm."
        )
    return document


def _bind(job: JobSpec, given: Mapping[str, str]) -> dict[str, str]:
    """A path for every binding of the job, in the job's order. A name the job does not
    have, a binding without a path and a path of the wrong kind are refused. A leading
    ``~`` is expanded here, once, as a shell expands it in a plain argument when the job is
    planned with ``model run``; every check and the script then use that one text."""
    names = [binding.name for binding in job.bindings]
    extra = sorted(set(given) - set(names))
    if extra:
        raise ReproError(
            f"--bind {extra[0]}: the capsule's job has no binding of that name. Its names "
            f"are: {', '.join(names)}."
        )
    referenced = {row.value.binding for row in job.options if isinstance(row.value, BindingRef)}
    for name in names:
        if name not in _FIXED and name not in referenced and _MEDIA.fullmatch(name) is None:
            raise ReproError(
                f"The capsule's job has a binding {name} that this coperceive does not know "
                "how to use, so it cannot write that job again. Use the coperceive the job "
                "was planned with."
            )
    missing = [binding for binding in job.bindings if binding.name not in given]
    if missing:
        raise ReproError(
            "A rerun needs a path for every name the capsule's job records and never guesses "
            f"one. Not bound: {'; '.join(map(_hint, missing))}. Add --bind NAME=PATH for each."
        )
    bound = {name: os.path.expanduser(given[name]) for name in names}
    for binding in job.bindings:
        _check_kind(binding, bound[binding.name], binding.name in referenced)
    return bound


def _hint(binding: Binding) -> str:
    named = "" if binding.file_name is None else f", named {binding.file_name} when planned"
    return f"{binding.name} ({_KINDS.get(binding.kind, binding.kind)}{named})"


def _check_kind(binding: Binding, text: str, option: bool) -> None:
    """The bound path must be of the binding's kind. A folder the job writes need not exist
    yet; an interpreter for the compute node is passed on as typed and not looked at, except
    the plugin's, which ``model run`` checks too."""
    path = Path(text)
    wrong = f"--bind {binding.name}={text}: the job's {binding.name} is {_KINDS[binding.kind]}"
    if option and not path.is_absolute():
        raise ReproError(
            f"{wrong}, given as an absolute path when the job was planned. Give an absolute "
            "path: the job passes the option's value on as typed."
        )
    if binding.kind == "dir":
        if binding.name in _OUTPUTS and not path.exists():
            return
        if not path.is_dir():
            raise ReproError(f"{wrong}, and there is no folder there.")
    elif binding.kind == "file":
        if not path.is_file():
            raise ReproError(f"{wrong}, and there is no file there.")
    elif binding.name == "plugin_python":
        check_plugin_python(path)


def _options(job: JobSpec, bound: Mapping[str, str]) -> RunOptions:
    """The options of ``coperceive model run`` that the job spec was written from."""

    def path(name: str) -> Path | None:
        return Path(bound[name]) if name in bound else None

    values = {
        row.name: row.value if isinstance(row.value, str) else bound[row.value.binding]
        for row in job.options
    }
    media = sorted(
        (int(match.group(1)), Path(bound[name]))
        for name in bound
        if (match := _MEDIA.fullmatch(name)) is not None
    )
    perturbation = None
    if job.perturbation is not None:
        perturbation = load_perturbation(job.perturbation)
        if perturbation.canonical() != job.perturbation:
            raise ReproError(
                "job.perturbation reads back as another fault spec in this coperceive, so the "
                "job would not run the same faults. Use the coperceive the job was planned with."
            )
    repair = None
    if job.repair is not None:
        given = tuple((row.name, str(row.value)) for row in job.repair.given)
        repair = RepairSelection(job.repair.name, given)
    flags = job.flags
    return RunOptions(
        model=job.model,
        agent_ids=job.agents,
        source=job.source,
        scene_ids=job.scene_ids,
        raw_root=path("raw"),
        media_roots=tuple(root for _number, root in media),
        artifacts_dir=path("artifacts"),
        auto_dependencies=flags.auto_dependencies,
        options=values,
        frame_timeout_s=flags.frame_timeout_s,
        run_timeout_s=flags.run_timeout_s,
        cache=flags.cache,
        hash_inputs=flags.hash_inputs,
        force=flags.force,
        perturbation=perturbation,
        repair=repair,
        eval_protocol=flags.eval_protocol,
        evaluate=flags.evaluate,
        eval_config=path("eval_config"),
        eval_preset=flags.eval_preset,
        plugin_python=path("plugin_python"),
        capture_features=flags.capture is not None,
        capture_max_bytes=None if flags.capture is None else flags.capture.max_bytes,
    )


def _file_checks(
    experiment: Mapping[str, object],
    job: JobSpec,
    bound: Mapping[str, str],
    spec: ModelSpec,
    options: RunOptions,
) -> tuple[list[Check], list[str]]:
    """Every fingerprint that the bound files answer before the job is planned: the hash of
    each file binding, the plugin manifest, the dataset file beside the scenes, the
    checkpoint and the coperceive commit. The second list names what is recorded but has no
    file here to be checked against (the model's code and its config among them)."""
    digests: dict[Path, FileDigest] = {}

    def digest(name: str, path: Path) -> FileDigest:
        if path not in digests:
            digests[path] = digest_file(
                path,
                CHECKPOINT_LIMIT,
                f"The file bound to {name}",
                "Bind the file the capsule's job was planned with.",
            )
        return digests[path]

    checks: list[Check] = []
    unchecked: list[str] = []
    for binding in job.bindings:
        if binding.sha256 is None or binding.name in _LISTINGS:
            continue
        if binding.kind == "dir":
            unchecked.append(
                f"job.bindings {binding.name}: only the hash of the scenes and raw folders, "
                "the listing of the files the job stages, can be computed again"
            )
            continue
        found = digest(binding.name, Path(bound[binding.name])).sha256
        field = f"job.bindings {binding.name} sha256"
        checks.append(Check(binding.name, field, binding.sha256, found))
    model = cast(dict[str, object], experiment["model"])
    if model["manifest_sha256"] is not None:
        found = digest("manifest", Path(bound["manifest"])).sha256
        checks.append(
            Check("manifest", "experiment.model.manifest_sha256", model["manifest_sha256"], found)
        )
    dataset = cast(dict[str, object], experiment["dataset"])
    if dataset["manifest_sha256"] is not None:
        file = Path(bound["scenes"]) / DATASET_FILE
        listed = digest("scenes", file).sha256 if file.is_file() else None
        field = "experiment.dataset.manifest_sha256"
        checks.append(Check("scenes", field, dataset["manifest_sha256"], listed))
    if model.get("code") is not None:
        unchecked.append(
            "experiment.model.code: where the model's code came from is not compared with "
            "anything bound here"
        )
    config = cast(dict[str, object], experiment["config"])
    if config.get("base_sha256") is not None or config.get("overrides"):
        # The capsule check holds the job's config_overrides option to the overrides, so
        # they run again; only the checkpoint's own config is not compared.
        rerun = (
            "; its overrides run again from the job's config_overrides option, and the "
            "model's plugin checks them against the checkpoint's own config when the job "
            "loads the model"
            if config.get("overrides")
            else ""
        )
        unchecked.append(
            "experiment.config: the model's base config is not compared with anything bound "
            f"here{rerun}"
        )
    recorded = cast(dict[str, object], experiment["checkpoint"])
    keys = [key for key in ("sha256", "md5", "size_bytes") if recorded[key] is not None]
    where = _checkpoint_file(job, bound, spec, options) if keys else None
    if keys and where is None:
        unchecked.append(
            "experiment.checkpoint: the model stages no checkpoint file, so which file the run "
            "loaded is not known here"
        )
    elif where is not None:
        name, path = where
        file = digest(name, path)
        now = {"sha256": file.sha256, "md5": file.md5, "size_bytes": file.size}
        checks.extend(
            Check(name, f"experiment.checkpoint.{key}", recorded[key], now[key]) for key in keys
        )
    commit = job.renderer.coperceive_commit
    if commit is not None:
        found_commit = repo_commit(Path(bound["coperceive"]).resolve())
        checks.append(Check("coperceive", "job.renderer.coperceive_commit", commit, found_commit))
    return checks, unchecked


def _scoring_checks(
    experiment: Mapping[str, object], options: RunOptions
) -> tuple[list[Check], list[str]]:
    """How the job scores the run, beside how the capsule's scores were made. The scoring
    step is checked first as ``model run --slurm`` checks it before it writes a job, so a
    preset this coperceive does not know, or a config that disagrees with the preset, is
    refused here and not on the compute node. The preset and the config are this
    coperceive's; the job scores with the bound coperceive tree, whose commit is compared
    too."""
    recorded = cast(dict[str, object], experiment["eval"])
    if not options.evaluate:
        if recorded["config_sha256"] is None:
            return [], []
        note = (
            "experiment.eval: the job does not score the run, so how the capsule's scores "
            "were made later is not part of the job"
        )
        return [], [note]
    try:
        config, preset = resolve_scoring(
            options.eval_config,
            options.eval_protocol,
            options.eval_preset,
            preset_flag="--eval-preset",
            config_flag="--eval-config",
        )
    except (ConfigError, OSError) as error:
        raise ReproError(
            "The capsule's job cannot score the run with this coperceive, so nothing was "
            f"written: {error}"
        ) from None
    if recorded["config_sha256"] is None:
        return [], []  # No scene of the run records a score.
    found = None if preset is None else preset.reference
    preset_block = recorded["preset"]
    was = cast(dict[str, object], preset_block) if isinstance(preset_block, dict) else None
    was_id = None if was is None else was.get("id")
    why = None
    if was_id is not None and options.eval_preset is None:
        why = (
            "job.flags.eval_preset is not recorded, so the job scores the run without a "
            "preset: its job spec was written before job specs recorded the preset, or the "
            "run was scored again later with one"
        )
    elif found is not None and was_id == found["id"]:
        why = "this coperceive defines the preset of that id otherwise"
    return [
        Check(EVALUATION, "experiment.eval.preset", was, found, why),
        Check(
            EVALUATION,
            "experiment.eval.config_sha256",
            recorded["config_sha256"],
            config_sha256(config),
        ),
    ], []


def _checkpoint_file(
    job: JobSpec, bound: Mapping[str, str], spec: ModelSpec, options: RunOptions
) -> tuple[str, Path] | None:
    """The binding and the file of the checkpoint the job stages: the option's binding, or,
    when the option was not given, the file the manifest names (its binding is the
    manifest's). None for a model that stages no checkpoint."""
    if spec.checkpoint is None:
        return None
    option = spec.checkpoint.option
    row = next((row for row in job.options if row.name == option), None)
    if row is not None:
        if isinstance(row.value, BindingRef):
            return row.value.binding, Path(bound[row.value.binding])
        return None
    value = check_options(spec, options.options).get(option)
    return ("manifest", Path(value).expanduser()) if isinstance(value, str) and value else None


def _plan_checks(
    experiment: Mapping[str, object],
    job: JobSpec,
    plan: SlurmPlan,
    plugin: str,
    samples: int,
) -> list[Check]:
    """What the new plan says beside what the capsule records: the listings of the staged
    files, the sample count, the header values that come from the manifest and the
    interpreter (the others are passed in from the capsule), and the repair method as the
    one installed here checked its options."""
    slurm = job.slurm
    split = cast(dict[str, object], experiment["split"])
    listings = {"scenes": _listing(plan.scene_files), "raw": _listing(plan.raw_files)}
    checks = [
        Check(name, f"job.bindings {name} sha256", binding.sha256, listings[name])
        for binding in job.bindings
        if (name := binding.name) in _LISTINGS and binding.sha256 is not None
    ]
    recorded = split["listing_sha256"]
    if recorded is not None:
        field = "experiment.split.listing_sha256"
        checks.append(Check("scenes", field, recorded, listings["scenes"]))
    checks.extend(
        [
            Check("scenes", "job.slurm.estimate.samples", slurm.estimate.samples, samples),
            Check("manifest", "job.slurm.job_name", slurm.job_name, f"model-{plugin}-{job.run_id}"),
            Check("manifest", "job.slurm.cpus", slurm.cpus, plan.cpus),
            Check("manifest", "job.slurm.mem_gb", slurm.mem_gb, plan.mem_gb),
            Check("manifest", "job.slurm.modules", list(slurm.modules), list(plan.modules)),
            Check("manifest", "job.slurm.gres", slurm.gres, plan.gres),
            Check("manifest", "job.slurm.constraint", slurm.constraint, plan.constraint),
            Check(
                "python",
                "job.slurm.interpreter_module",
                slurm.interpreter_module,
                plan.interpreter_module,
            ),
        ]
    )
    if job.repair is not None:
        was, now = job.repair.record(), plan.repair or {}
        checks.extend(
            Check(REPAIR, f"job.repair.{key}", was[key], now.get(key))
            for key in ("version", "options")
        )
    return checks


def _refuse(checks: Sequence[Check], accepted: frozenset[str]) -> None:
    """Refuse, naming each field, when a check does not match and its binding was not
    accepted as changed."""
    refused = [check for check in checks if not check.matches and check.binding not in accepted]
    if not refused:
        return
    found = "; ".join(
        f"{check.field} is {_shown(check.recorded)} in the capsule and {_shown(check.found)} "
        f"{_source(check.binding)}{'' if check.why is None else f' ({check.why})'}"
        for check in refused
    )
    bindings = {check.binding for check in refused}
    names = " ".join(f"--accept-changed {name}" for name in sorted(bindings))
    differs = "The bound files are not the ones the capsule records"
    remedy, anyway = "Bind the files the job was planned with", "with these files anyway"
    version = "the version of the repair method's package that the run used"
    if bindings == {REPAIR}:  # no file is bound for a repair
        differs = "The repair method installed here is not the one the capsule records"
        remedy, anyway = f"Install {version}", "with the installed method"
    elif REPAIR in bindings:
        differs = "What is bound and installed here is not what the capsule records"
        remedy, anyway = f"{remedy} and install {version}", "with what is here anyway"
    raise ReproError(
        f"{differs}: {found}. Nothing was written. {remedy}, or pass {names} to plan the job "
        f"{anyway}; the new run's rerun record then lists each change."
    )


def _source(binding: str) -> str:
    if binding == EVALUATION:
        return "for how the job scores the run"
    if binding == REPAIR:
        return "for the repair method installed here"
    return f"for what is bound to {binding}"


def _new_run_id(base: str, out_root: Path) -> str:
    """``<base>-rerun-<n>`` with the smallest ``n`` that names no run and no file of a
    plan (its job script, job spec, scene list or rerun record) under ``out_root``."""
    number = 1
    while True:
        candidate = f"{base}-rerun-{number}"
        if not (out_root / candidate).exists() and not any(
            (out_root / SLURM_DIR).glob(f"{candidate}.*")
        ):
            return candidate
        number += 1


@dataclass(frozen=True)
class RerunFiles:
    """What ``write_rerun`` wrote: the files of the plan and the rerun record."""

    plan: PlanFiles
    record: Path


def write_rerun(rerun: Rerun, *, will_submit: bool = False) -> RerunFiles:
    """Write the job script, its lists and its job spec, and then, once they are written,
    the rerun record, so a record never names a script that was not written. Nothing is
    written when a file of that name already holds something else (a rerun never replaces
    another plan), or when ``will_submit`` is set and a folder of the run already exists
    under the bound ``out``, where the job would copy its results. A job that is still
    queued has made no such folder yet, so it cannot be seen here."""
    folder = rerun.out_root / SLURM_DIR
    run_folder = rerun.out_root / rerun.run_id
    if will_submit and (run_folder.exists() or run_folder.is_symlink()):
        raise ReproError(
            f"A folder of run {rerun.run_id} already exists under the bound out folder, and "
            "the job would copy its results into it. Nothing was written. Leave out --run-id "
            "for a new run id, or bind out to another folder."
        )
    plan = rerun.plan
    record = folder / f"{rerun.run_id}{RECORD_SUFFIX}"
    planned: list[tuple[Path, str | None]] = [
        (folder / f"{rerun.run_id}.scenes.txt", _lines(plan.scene_files)),
        (folder / f"{rerun.run_id}.sbatch", plan.script),
        (folder / f"{rerun.run_id}{JOB_SPEC_SUFFIX}", plan.job_spec),
        (record, rerun.record()),
    ]
    if plan.raw_files:
        planned.append((folder / f"{rerun.run_id}.raw.txt", _lines(plan.raw_files)))
    for path, text in planned:
        if (path.exists() or path.is_symlink()) and not _holds(path, text):
            raise ReproError(
                f"{path} already exists and holds something else, which the rerun would "
                "replace. Nothing was written. Leave out --run-id for a new run id, or move "
                "that file away."
            )
    try:
        written = write_plan_files(plan, rerun.out_root, rerun.run_id)
        record.write_text(rerun.record(), encoding="utf-8")
        return RerunFiles(plan=written, record=record)
    except OSError as error:
        raise ReproError(f"The rerun could not write its files under {folder}: {error}") from None


def submit_rerun(files: RerunFiles) -> str:
    """Submit the written job script with ``sbatch``, as ``model run --slurm --submit`` does;
    returns the job id."""
    try:
        return submit(files.plan.script)
    except CoperceiveError as error:
        raise ReproError(str(error)) from None


def _holds(path: Path, text: str | None) -> bool:
    """Whether the file at ``path`` holds ``text`` (``None``: the plan writes no such file
    and would remove it)."""
    if text is None or not path.is_file():
        return False
    try:
        return path.read_bytes() == text.encode("utf-8")
    except OSError:
        return False


def _listing(files: Sequence[str]) -> str:
    """The sha256 of a listing of staged files, as planning writes it beside the script."""
    return _sha256(_lines(files))


def _lines(files: Sequence[str]) -> str:
    return "".join(f"{item}\n" for item in files)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _storable(check: Check) -> object:
    """``check.found`` as the rerun record holds it: an option value of a changed repair
    method that is not free text, such as a path, is left out as null."""
    found = check.found
    if check.binding != REPAIR or not isinstance(found, dict):
        return found
    options = cast(dict[str, object], found)
    return {
        name: value if value == "" or fits(value, "label") else None
        for name, value in options.items()
    }


def _shown(value: object) -> str:
    if value is None:
        return "nothing"
    return value if isinstance(value, str) else json.dumps(value)
