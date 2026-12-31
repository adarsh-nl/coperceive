# SPDX-License-Identifier: Apache-2.0
"""The job spec of a planned ``coperceive model run --slurm`` job.

A job spec is the ``job`` block of a capsule (docs/spec/repro-card.md, "Version 2"),
written beside the job script when the job is planned. It holds the values the script
was rendered from that are not in a file the job names: the selection, the model
options in order, the flags, the resolved values of the job header with the time limit
pinned, the estimate the script's opening comment states, and one named binding for
every path the plan was given. No path is stored, only the name, the kind, the last
segment of a file's path and, for the two small files that are cheap to hash, the
sha256. Together with the files behind the bindings (the manifest and the scenes among
them) these values give the same script again; ``script_sha256`` is there to confirm it.

The values of the job header and of the estimate are read from the finished plan, not
from the command line, so a plan that resolves them from another source needs no change
here.

A job spec is written only when every value fits the format. Otherwise the caller gets
one line that says which value does not fit, why, and what to change; the job script is
the same either way. The fixed words of that line never hold the word "job" followed by
a space: the command prints ``job <id>`` for a submitted job, and callers look for that.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, cast

from coperceive.models.batch import RunOptions
from coperceive.models.spec import Manifest, ModelSpecError, manifest_sha256
from coperceive.repro.experiment import (
    Binding,
    BindingRef,
    Capture,
    Estimate,
    EstimateModel,
    Flags,
    JobOption,
    JobRepair,
    JobSpec,
    Renderer,
    Slurm,
    scratch_segments,
)
from coperceive.repro.export import repo_commit
from coperceive.repro.schema import ReproError, fits, rule_text

if TYPE_CHECKING:
    from coperceive.models.slurm import SlurmPlan

JOB_SPEC_SUFFIX = ".job.json"
_STEP = re.compile(r"\.([A-Za-z0-9_]+)|\[([0-9]+)\]")
_OPTION = re.compile(r"options\[([0-9]+)\]")
_REPAIR_OPTION = re.compile(r"repair\.(options|given)\[([0-9]+)\]")
_TEXT, _MISSING = "text", "missing"
_MISMATCH = "does not match "


def plan_job_spec(
    plan: SlurmPlan,
    *,
    manifest: Manifest,
    model: str,
    run_id: str,
    scenes_root: Path,
    out_root: Path,
    options: RunOptions,
    python: Path,
    logs_dir: Path,
    results_dir: Path,
    repo_root: Path,
) -> tuple[str | None, str]:
    """The text of ``<run_id>.job.json`` for ``plan``, or ``None`` and one line that says
    which value does not fit the format, why, and what to change. It never raises for a
    plan that was rendered."""
    repaired = options.repair is not None
    try:
        return _job_spec(
            plan,
            model=model,
            run_id=run_id,
            options=options,
            repo_root=repo_root,
            bindings=_input_bindings(
                manifest,
                options,
                scenes_root=scenes_root,
                out_root=out_root,
                python=python,
                logs_dir=logs_dir,
                results_dir=results_dir,
                repo_root=repo_root,
            ),
        )
    except OSError as error:
        reason = f"a file it needs could not be read ({_one_line(error)})"
        return None, _note(run_id, repaired, reason, "make that file readable and plan again")
    except ModelSpecError as error:
        reason = f"the plugin manifest could not be hashed ({_one_line(error)})"
        remedy = "load the manifest from its file and plan again"
        return None, _note(run_id, repaired, reason, remedy)
    except ReproError as error:
        reason = f"the capsule format in this coperceive could not be used ({_one_line(error)})"
        return None, _note(run_id, repaired, reason, "install coperceive again and plan again")


def _job_spec(
    plan: SlurmPlan,
    *,
    model: str,
    run_id: str,
    options: RunOptions,
    repo_root: Path,
    bindings: list[Binding],
) -> tuple[str | None, str]:
    repaired = options.repair is not None
    segments = scratch_segments(plan.scratch_template)
    if segments is None or "" in segments or "." in segments:
        return None, _note(
            run_id,
            repaired,
            f"the scratch template {plan.scratch_template!r} cannot be stored as path "
            "segments with the first '/' implied: it has to start with '/' and have no "
            "empty or '.' segment (no doubled '/' and none at the end)",
            "use a template of that form and plan again",
        )
    for flag, seconds in (
        ("--frame-timeout", options.frame_timeout_s),
        ("--run-timeout", options.run_timeout_s),
    ):
        if seconds is not None and not math.isfinite(seconds):
            reason = f"{flag} is {seconds!r}, which is not a finite number"
            return None, _note(run_id, repaired, reason, "pass a number of seconds and plan again")
    staged = {option for option, _source, _staged in plan.checkpoints}
    rows: list[JobOption] = []
    for name, value in options.options.items():
        kind = _option_kind(name, value, staged)
        if kind == _MISSING:
            return None, _note(
                run_id,
                repaired,
                f"option {name} is {value!r}, a path that does not exist on this machine, so "
                "it cannot be recorded as a file or as a folder",
                "pass a path that exists here, or a value that is not spelled as an absolute "
                "or '~' path, and plan again",
            )
        if kind == _TEXT:
            rows.append(JobOption(name, value))
            continue
        rows.append(JobOption(name, BindingRef(f"option-{name}")))
        bindings.append(_binding(f"option-{name}", kind, Path(value)))
    repair: JobRepair | None = None
    if options.repair is not None and plan.repair is not None:
        repair = JobRepair.of(plan.repair, options.repair.options)
    job = JobSpec(
        renderer=Renderer(name="cli", coperceive_commit=_checkout_commit(repo_root)),
        run_id=run_id,
        model=model,
        scene_ids=options.scene_ids,
        agents=options.agent_ids,
        source=options.source,
        options=tuple(rows),
        flags=Flags(
            evaluate=options.evaluate,
            eval_protocol=options.eval_protocol,
            cache=options.cache,
            hash_inputs=options.hash_inputs,
            auto_dependencies=options.auto_dependencies,
            force=options.force,
            frame_timeout_s=options.frame_timeout_s,
            run_timeout_s=options.run_timeout_s,
            eval_preset=options.eval_preset,
            capture=Capture(options.capture_max_bytes) if options.capture_features else None,
        ),
        perturbation=None if options.perturbation is None else options.perturbation.canonical(),
        slurm=Slurm(
            job_name=plan.job_name,
            partition=plan.partition,
            gres=plan.gres,
            own_gres=plan.own_gres,
            constraint=plan.constraint,
            own_constraint=plan.own_constraint,
            cpus=plan.cpus,
            mem_gb=plan.mem_gb,
            time=plan.time,
            modules=plan.modules,
            interpreter_module=plan.interpreter_module,
            scratch_template=segments,
            estimate=Estimate(
                samples=plan.estimate_samples,
                models=tuple(
                    EstimateModel(
                        model=part.model,
                        source=part.source,
                        staging_s=part.staging_s,
                        conversion_s=part.conversion_s,
                        per_sample_s=part.per_sample_s,
                    )
                    for part in plan.estimate_parts
                ),
            ),
        ),
        bindings=tuple(bindings),
        script_sha256=hashlib.sha256(plan.script.encode("utf-8")).hexdigest(),
        repair=repair,
    )
    problems = job.problems()
    if problems:
        reason = _unfit(job, problems)
        return None, _note(run_id, repaired, reason, "change that value and plan again")
    return json.dumps(job.to_json(), indent=2, sort_keys=True, allow_nan=False) + "\n", ""


def _input_bindings(
    manifest: Manifest,
    options: RunOptions,
    *,
    scenes_root: Path,
    out_root: Path,
    python: Path,
    logs_dir: Path,
    results_dir: Path,
    repo_root: Path,
) -> list[Binding]:
    """One binding for every path ``plan_sbatch`` was given, under the names the format
    reserves. ``media-1`` is the first ``--media-root``. A path that is written in the
    manifest itself (the default of a checkpoint option, for one) is not an input of the
    plan and has no binding: it is covered by the manifest's own binding and hash."""
    manifest_digest = manifest_sha256(manifest)  # refuses a manifest that is not a file
    assert manifest.source is not None
    bindings = [
        _binding("manifest", "file", manifest.source, manifest_digest),
        _binding("scenes", "dir", scenes_root),
        _binding("out", "dir", out_root),
        _binding("python", "interpreter", python),
        _binding("logs", "dir", logs_dir),
        _binding("results", "dir", results_dir),
        _binding("coperceive", "dir", repo_root),
    ]
    if options.raw_root is not None:
        bindings.append(_binding("raw", "dir", options.raw_root))
    for number, root in enumerate(options.media_roots, start=1):
        bindings.append(_binding(f"media-{number}", "dir", root))
    if options.artifacts_dir is not None:
        bindings.append(_binding("artifacts", "dir", options.artifacts_dir))
    if options.eval_config is not None:
        digest = hashlib.sha256(options.eval_config.read_bytes()).hexdigest()
        bindings.append(_binding("eval_config", "file", options.eval_config, digest))
    if options.plugin_python is not None:
        bindings.append(_binding("plugin_python", "interpreter", options.plugin_python))
    return bindings


def _binding(name: str, kind: str, path: Path, sha256: str | None = None) -> Binding:
    """A binding without its path. A folder keeps no name at all; a file or an interpreter
    keeps its last segment, as a hint for whoever binds the name again, when that segment
    fits the format's rule for a name."""
    hint = path.name if kind != "dir" and fits(path.name, "name") else None
    return Binding(name=name, kind=kind, file_name=hint, sha256=sha256)


def _option_kind(name: str, value: str, staged: set[str]) -> str:
    """``file`` or ``dir`` when an option's value names a path, ``_TEXT`` when it is text,
    ``_MISSING`` when it is spelled as a path and nothing is there.

    The checkpoint option that the job stages is a file whatever its spelling. Any other
    value is a path only when it is absolute or starts with ``~``: the inner command gets
    a relative value as the text it was given. Such a path has to exist on this machine,
    because only then is it known to be a file or a folder.
    """
    if name in staged:
        return "file"
    if not value.startswith(("/", "~")):
        return _TEXT
    try:
        path = Path(value).expanduser()
    except RuntimeError:  # "~name" of an account this machine does not have
        return _MISSING
    if path.is_dir():
        return "dir"
    return "file" if path.is_file() else _MISSING


@cache
def _checkout_commit(root: Path) -> str | None:
    """The commit checked out in the coperceive tree at ``root``, asked once for the process:
    each ask is a ``git`` call, and a sweep plans one job for each cell. Changes in that
    tree that are not committed are not looked for."""
    return repo_commit(root)


def _unfit(job: JobSpec, problems: Sequence[str]) -> str:
    """The first value the schema refuses, named so that a person can find it, with the
    reason: the schema's description of the rule for a string it refuses, otherwise the
    words of the check."""
    place, _, words = problems[0].partition(": ")
    where = place.removeprefix("$")
    current: object = job
    for name, index in _STEP.findall(where):
        current = _step(current, name, index)
    subject = where.removeprefix(".")
    option = _OPTION.match(subject)
    if option is not None:
        subject = f"option {job.options[int(option.group(1))].name}"
    repair_option = _REPAIR_OPTION.match(subject)
    if repair_option is not None and job.repair is not None:
        rows = job.repair.given if repair_option.group(1) == "given" else job.repair.options
        subject = f"repair option {rows[int(repair_option.group(2))].name}"
    rule = rule_text(words.removeprefix(_MISMATCH)) if words.startswith(_MISMATCH) else None
    detail = words if rule is None else f"the rule: {rule.rstrip('.')}"
    count = len(problems)
    more = "" if count == 1 else f" (the first of {count} values that do not fit)"
    return f"{subject} is {current!r}, which the capsule format cannot hold ({detail}){more}"


def _step(current: object, name: str, index: str) -> object:
    """One step of a problem's path into the job: a field by name, or an item by position."""
    if name:
        return cast(object, getattr(current, name, None))
    items = cast(Sequence[object], current) if isinstance(current, tuple) else ()
    return items[int(index)] if int(index) < len(items) else None


def write_job_spec(
    path: Path, run_id: str, text: str | None, note: str, *, repaired: bool
) -> tuple[Path | None, str]:
    """Write the job spec ``text`` to ``path``. Without one, remove the file an earlier plan
    of the run id left there: it would describe another script.

    Returns the path written, or ``None`` and the one line to show (``note``, the plan's
    own reason, when there was no text). It never raises ``OSError``: the job script is
    written before this is called, and a job spec that cannot be written or removed must
    not stop the plan there.
    """
    if text is not None:
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as error:
            reason = f"the file could not be written ({_one_line(error)})"
            remedy = "make that path writable, or move what is there, and plan again"
            note = _note(run_id, repaired, reason, remedy)
        else:
            return path, ""
    return None, " ".join(part for part in (note, _remove(path)) if part)


def _remove(path: Path) -> str:
    """Remove a job spec that does not describe the script beside it (a file or a link,
    never a folder). Empty when nothing of that name is left; otherwise one sentence."""
    try:
        if path.is_file() or path.is_symlink():
            path.unlink()
    except OSError as error:
        return (
            f"The {path.name} that is there was written for another script and could not "
            f"be removed ({_one_line(error)}); delete it."
        )
    return ""


def _one_line(error: Exception) -> str:
    return " ".join(str(error).split())


def _note(run_id: str, repaired: bool, reason: str, remedy: str) -> str:
    """``repaired``: the run has a repair method, which the exporter takes from the job spec
    alone, so without one it refuses the run instead of describing it without its job."""
    name = f"{run_id}{JOB_SPEC_SUFFIX}"
    loss = "only a capsule of this run cannot be used to run it again"
    if repaired:
        loss = f"no capsule of this run can be written: a capsule takes the repair from {name}"
    return (
        f"no {name} written: {reason}. The script is complete and is not affected; {loss}. "
        f"To get one, {remedy}."
    )
