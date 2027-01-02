# SPDX-License-Identifier: Apache-2.0
"""``coperceive model run --slurm``: emit (and on request submit) the Slurm job for the same
batch run (ADR 0011 decision 5).

The script stages exactly the scene files and raw files the selected scenes need into the
cluster profile's ``scratch_template`` (for example ``/scratch/$USER/$SLURM_JOB_ID``) with
``rsync --files-from``, runs the same ``coperceive model run`` there, and copies the run home
before the trap wipes the scratch, then the trap removes it. Without ``--force`` it also stages
the run folder when there is one, so a job goes on with the scenes that are not finished. The
scheduler is asked for a signal before the time limit (``stop_notice_s``), so that a run that
needs longer still brings its finished scenes home. Both the scratch template and
the partition come from the server profile: ``--slurm-scratch-template`` /
``COPERCEIVE_SLURM_SCRATCH_TEMPLATE`` and ``--slurm-partition`` /
``COPERCEIVE_SLURM_PARTITION``. There is no hard-coded site name, node or path; the profile
value is passed through until pipeline submission uses the profile directly. ``--time``
comes from the manifest's
``seconds_per_sample`` and ``staging_seconds`` until a run of the same plugin and model under
``--out`` exists, then from that run's ``provenance.timings``. The script carries no value
from the parent's environment: secret names appear in one comment, nothing else; compute
nodes install nothing and reach no index.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import shlex
import subprocess
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.evaluate import MATCHES_FILE, METRICS_FILE
from coperceive.evaluation.outcomes import OUTCOMES_FILE
from coperceive.evaluation.predictions import (
    EVALUATION_FILE,
    FAILURE_FILE,
    list_runs,
    read_run_meta,
)
from coperceive.model import Scene
from coperceive.models.array_jobs import ARRAY_JOBS_SUFFIX, array_jobs_text
from coperceive.models.batch import (
    EXIT_EVAL,
    BatchError,
    RunOptions,
    check_agent_list,
    check_capture,
    select_agents,
)
from coperceive.models.faults import FaultRefused, check_fault_target, fault_ego
from coperceive.models.inputs import raw_files, selected_sensors
from coperceive.models.jobspec import JOB_SPEC_SUFFIX, plan_job_spec, write_job_spec
from coperceive.models.spec import (
    Manifest,
    ModelSpec,
    ModelSpecError,
    check_artifact_name,
    check_model_key,
    check_module_name,
    check_options,
    check_secret_name,
    check_slurm_constraint,
    code_folder,
)
from coperceive.repro.environment import environment_capture_lines
from coperceive.robustness.apply import check_agents
from coperceive.robustness.repair import RepairError, activate
from coperceive.store import read_scene
from coperceive.viewdata import pose_times, scene_directories

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg"})
SLURM_DIR = ".slurm"
# `<run id>.array.*` under SLURM_DIR are the files of a sweep's job array.
ARRAY_SUFFIX = ".array"
# What of the work directory comes home: every *.log at any depth and the artefacts, not the
# inputs or a toolkit copy. `--include='*/'` keeps directories traversable (an `--exclude='*'`
# alone would drop them) and `--prune-empty-dirs` drops the ones that end up empty.
WORK_COPY_FILTER = (
    "--include='*/'",
    "--include='*.log'",
    "--include='artifacts/***'",
    "--exclude='*'",
    "--prune-empty-dirs",
)
_SOFTWARE_PYTHON = re.compile(r"/software/python/([^/]+)/")


_SLURM_PARTITION_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.,"
)


def validate_partition(partition: str) -> str:
    """Check the profile/CLI partition name before it is embedded in a script."""
    if not partition or not partition.strip():
        raise SlurmError(
            "Choose a Slurm partition for this run with --slurm-partition (or set "
            "COPERCEIVE_SLURM_PARTITION). Coperceive never guesses a site partition."
        )
    if any(ch.isspace() or ord(ch) < 32 for ch in partition):
        raise SlurmError(
            f"partition {partition!r} must not contain spaces, newlines or control characters."
        )
    if any(ch not in _SLURM_PARTITION_CHARS for ch in partition):
        raise SlurmError(
            f"partition {partition!r} has characters a Slurm partition name cannot contain; "
            "use the name the cluster lists (letters, digits, '-', '_', '.' and ',')."
        )
    return partition


# A run's own GPU request and node features (--slurm-gres, --slurm-constraint). Both are
# written into `#SBATCH` lines, which honour no quoting, so anything outside this small
# grammar is refused, never quoted. The desktop app applies the same rule
# (src-tauri/src/hpc.rs validate_gres_override, validate_constraint_override); both test
# suites read tests/fixtures/slurm_resources/vectors.json, which also holds these two texts.
GRES_ALLOWED = (
    "Use gpu:<count> or gpu:<type>:<count>, for example gpu:1 or gpu:typea:1. A type is up "
    "to 64 letters, digits, '_', '.' or '-', starting with a letter or digit; a count is 1 "
    "to 999."
)
CONSTRAINT_ALLOWED = (
    "Use node feature names joined by '&' (all of them) or by '|' (any of them), not both, "
    "for example feata|featb. A name is up to 64 letters, digits, '_', '.' or '-', starting "
    "with a letter or digit; at most 16 names."
)
# A GPU type and a node feature name share one form and one length.
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"
_GRES_OVERRIDE = re.compile(rf"gpu(?::{_NAME})?:[1-9][0-9]{{0,2}}")
_CONSTRAINT_OVERRIDE = re.compile(rf"{_NAME}(?:&{_NAME}){{0,15}}|{_NAME}(?:\|{_NAME}){{0,15}}")
_FEATURE_SEPARATORS = re.compile(r"[^A-Za-z0-9_.-]+")


def validate_gres(value: str, label: str = "--slurm-gres") -> str:
    """``value`` when it is a GPU request this module writes as ``#SBATCH --gres=``; a
    SlurmError naming ``label`` (the flag or variable it came from) and the forms allowed."""
    if _GRES_OVERRIDE.fullmatch(value) is None:
        raise SlurmError(
            f"{label}: {value!r} is not a GPU request coperceive writes into a job script. "
            f"{GRES_ALLOWED}"
        )
    return value


def validate_constraint(value: str, label: str = "--slurm-constraint") -> str:
    """``value`` when it is a node feature expression this module writes as ``#SBATCH
    --constraint="..."``; a SlurmError naming ``label`` and the forms allowed."""
    if _CONSTRAINT_OVERRIDE.fullmatch(value) is None:
        raise SlurmError(
            f"{label}: {value!r} is not a node feature constraint coperceive writes into a "
            f"job script. {CONSTRAINT_ALLOWED}"
        )
    return value


def check_gres_type(gres: str, manifest_constraint: str) -> None:
    """A typed GPU request (``gpu:<type>:<count>``) beside the manifest's own constraint must
    be a type that constraint names, as the desktop app requires (job_submit.rs
    check_gres_type). A run that also sets its own constraint is not checked: that pair is
    the user's statement, and the scheduler judges it."""
    parts = gres.split(":")
    if len(parts) != 3:
        return
    gpu_type = parts[1]
    named = {feature.lower() for feature in _FEATURE_SEPARATORS.split(manifest_constraint)}
    if gpu_type.lower() not in named:
        raise SlurmError(
            f"The GPU request {gres} asks for {gpu_type}, but the model's manifest pins the "
            f'GPU with --constraint="{manifest_constraint}", which does not name it, so no '
            "node may fit. Choose gpu:1 (the constraint picks the type) or a type it names; "
            "if this site names GPU types and node features differently, pass "
            "--slurm-constraint as well. No job script was written."
        )


# The header comment for a value the run set itself. No flag name here: the script never
# contains the text "--slurm" (the inner command must not), and the CLI prints the source.
OWN_GRES_NOTE = ("# --gres is this run's own request, not the manifest's default.",)
OWN_CONSTRAINT_NOTE = (
    "# --constraint is this run's own request, not the manifest's slurm_constraint.",
)

# The batch shell runs the script as a plain, non-login bash: it has the `module` function
# only when the submitting shell exported it or a start-up file defines it. A job that loads
# modules stops with a message instead of `module: command not found` (exit 127); a job that
# loads none skips the purge. No start-up file is guessed and sourced: their paths differ per
# site, and the app's plan check already tests `module` in the same kind of shell. The app's
# job writes MODULE_GUARD word for word (src-tauri/src/run_plan.rs), held by plan parity; its
# generic profile job has guarded its module lines the same way (src-tauri/src/slurm_adapter.rs).
# The message serves a script submitted by hand, by this command and by the app alike.
_MODULE_MISSING = (
    "coperceive: this script loads environment modules, but its shell has no 'module' command. "
    "Nothing was run. Submit it again from a login shell (bash -l), by hand or by running "
    "coperceive there. If the desktop app submitted it, or the login shell has no 'module' "
    "either, ask the cluster's administrators how batch shells get 'module'."
)
MODULE_GUARD = (
    "# 'module' is a shell function: a batch shell has it only when the submitting shell",
    "# exported it or a start-up file defines it. Without it the loads below cannot work.",
    "if ! command -v module >/dev/null 2>&1; then",
    f'  echo "{_MODULE_MISSING}" >&2',
    "  exit 1",
    "fi",
)
# Only this command writes these lines: the app's job that loads no modules has no module
# line at all. That one-sided line is a row of the plan parity ledger
# (tests/fixtures/plan_parity/allowed_differences.json, case `no_modules`).
MODULE_PURGE_IF_PRESENT = (
    "# No modules to load: 'module purge' only clears what the submitting shell had loaded,",
    "# so a batch shell without the 'module' function skips it.",
    "if command -v module >/dev/null 2>&1; then module purge; fi",
)


_SCRATCH_PLAIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./-")
# The variables a scratch template may name, as $NAME or ${NAME}: the same two the desktop
# app's validator (src-tauri/src/hpc.rs) and scripts/griffin/stage_viewer.py expand.
_SCRATCH_VARIABLES = frozenset({"USER", "SLURM_JOB_ID"})
_SHELL_NAME = re.compile(r"[A-Za-z0-9_]*")


def validate_scratch_template(template: str) -> str:
    """Check a cluster profile's scratch template before it is embedded in a script.

    The template is the user/profile choice (for example
    ``/scratch/$USER/$SLURM_JOB_ID``); it must be a safe shell word with a
    per-job variable so parallel jobs never share a directory. The job's EXIT trap
    removes this directory, so it may name only ``$USER`` and ``$SLURM_JOB_ID`` (or
    ``${USER}``/``${SLURM_JOB_ID}``), never a ``..`` segment or a ``~`` (which stays
    literal inside the job's double quotes): those could make the trap remove a parent.
    """
    if not template or not template.strip():
        raise SlurmError(
            "No scratch template for the job. Set the cluster profile's scratch_template "
            "(for example /scratch/$USER/$SLURM_JOB_ID) and pass it with "
            "--slurm-scratch-template or COPERCEIVE_SLURM_SCRATCH_TEMPLATE."
        )
    names = _scratch_variables(template)
    if any(segment == ".." for segment in template.split("/")):
        raise SlurmError(
            f"scratch template {template!r} has a '..' segment; the job's EXIT trap removes "
            "the scratch directory, so it must not climb to a parent."
        )
    if "SLURM_JOB_ID" not in names:
        raise SlurmError(
            f"scratch template {template!r} needs $SLURM_JOB_ID so each job gets its own "
            "directory (for example /scratch/$USER/$SLURM_JOB_ID)."
        )
    return template


def _scratch_variables(template: str) -> list[str]:
    """The variable names ``template`` uses, in order; a SlurmError for any other text
    than plain path characters, ``$USER``/``${USER}`` and ``$SLURM_JOB_ID``/``${SLURM_JOB_ID}``.
    A ``$NAME`` takes the longest name, as bash does: ``$USER_x`` is ``USER_x``."""
    names: list[str] = []
    rest = template
    while True:
        index = rest.find("$")
        plain = rest if index < 0 else rest[:index]
        for ch in plain:
            if ch in _SCRATCH_PLAIN:
                continue
            hint = (
                " A '~' is not expanded inside the job's quotes; give the absolute path."
                if ch == "~"
                else ""
            )
            raise SlurmError(
                f"scratch template {template!r} contains {ch!r}, which is unsafe in a job "
                "script. Use letters, digits, '_', '.', '/', '-' and the tokens $USER, "
                f"${{USER}}, $SLURM_JOB_ID, ${{SLURM_JOB_ID}}.{hint}"
            )
        if index < 0:
            return names
        after = rest[index + 1 :]
        if after.startswith("{"):
            end = after.find("}")
            if end < 0:
                raise SlurmError(
                    f"scratch template {template!r} has an unterminated ${{...}} token; "
                    "close it with '}'."
                )
            name = after[1:end]
            token = "${" + name + "}"
            rest = after[end + 1 :]
        else:
            match = _SHELL_NAME.match(after)
            name = "" if match is None else match.group(0)
            token = "$" + name
            rest = after[len(name) :]
        if name not in _SCRATCH_VARIABLES:
            raise SlurmError(
                f"scratch template {template!r} uses {token!r}, which the job does not "
                "expand for scratch. Use $USER or $SLURM_JOB_ID."
            )
        names.append(name)


_RUN_ID = re.compile(r"[A-Za-z0-9._-]+")


def validate_run_id(run_id: str) -> str:
    """Check a run id before it is written into ``#SBATCH --job-name``, the header comment
    and the ``.slurm/<run_id>.*`` file names: the rule ``coperceive model run`` applies."""
    if run_id in {"", ".", ".."} or _RUN_ID.fullmatch(run_id) is None:
        raise SlurmError(
            f"run id {run_id!r} cannot go into a job script; a run id may contain only "
            "letters, digits, '.', '_' and '-'."
        )
    return run_id


def check_single_run_id(run_id: str) -> str:
    """Refuse a single job whose files under ``.slurm`` would be those of a job array:
    ``<run id>.array.sbatch`` and its lists belong to the array of the sweep ``<run id>``."""
    if run_id.endswith(ARRAY_SUFFIX):
        raise SlurmError(
            f"run id {run_id!r} ends in {ARRAY_SUFFIX!r}, and the job script of such a run "
            "would take the file names of a sweep's job array. Choose a run id that does not "
            f"end in {ARRAY_SUFFIX!r}."
        )
    return run_id


def _has_control_character(text: str) -> bool:
    """A line break or any other control character (Unicode category Cc)."""
    return any(unicodedata.category(ch) == "Cc" for ch in text)


class SlurmError(CoperceiveError):
    """The job could not be planned or submitted."""


class JobIdUnreadError(SlurmError):
    """``sbatch`` ended well without a job id that can be read: a job may be queued."""


def validate_logs_dir(logs_dir: Path) -> Path:
    """Check the ``--slurm-logs`` folder before it becomes ``#SBATCH --output=``/``--error=``.

    Slurm reads an ``#SBATCH`` value up to the first blank, so a folder with a space, a tab
    or a line break would send the job's logs to another path (or break the script). It is
    refused with the reason instead of being quoted, which ``#SBATCH`` lines do not honour.
    """
    text = str(logs_dir.resolve())
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 0x7F for ch in text):
        raise SlurmError(
            f"The Slurm log folder {text!r} (--slurm-logs) contains a space or a control "
            "character; #SBATCH --output/--error cannot hold one. Choose a log folder whose "
            "path has no spaces."
        )
    return logs_dir


def interpreter_module(python: Path) -> str | None:
    """The ``module load`` the interpreter needs on a compute node, from the venv's
    ``pyvenv.cfg`` (``home = /software/python/<version>/bin`` on this cluster, else the
    ``version`` line); None when ``python`` is not inside a venv (Adarsh, 2026-10-18)."""
    # The venv's bin/python is itself a symlink to the base interpreter, so resolve the
    # directory, not the file: <venv>/bin -> <venv>/pyvenv.cfg.
    cfg = python.parent.resolve().parent / "pyvenv.cfg"
    if not cfg.is_file():
        cfg = python.resolve().parent.parent / "pyvenv.cfg"
    if not cfg.is_file():
        return None
    home = version = None
    for line in cfg.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        if key.strip() == "home":
            home = value.strip()
        elif key.strip() == "version":
            version = value.strip()
    if home is not None:
        match = _SOFTWARE_PYTHON.search(home + "/")
        if match is not None:
            return f"python/{match.group(1)}"
    if version:
        return f"python/{version}"
    return None


def coperceive_root() -> Path:
    """The repository root of the running coperceive, for the job's PYTHONPATH: the shared
    venv's editable install points at the main checkout, not at a worktree."""
    import coperceive

    return Path(coperceive.__file__).resolve().parents[1]


def model_closure(manifest: Manifest, spec: ModelSpec, options: RunOptions) -> list[ModelSpec]:
    """``spec`` and, unless ``--artifacts`` supplies them or auto dependencies are off, the
    models its ``depends_on`` entries need (recursively), each once, dependencies first."""
    out: list[ModelSpec] = []
    seen: set[str] = set()

    def visit(current: ModelSpec) -> None:
        if current.key in seen:
            return
        seen.add(current.key)
        if options.artifacts_dir is None and options.auto_dependencies:
            for dependency in current.depends_on:
                visit(manifest.models[dependency.model])
        out.append(current)

    visit(spec)
    return out


def work_copy_filter(transient: Sequence[tuple[str, str]] = ()) -> tuple[str, ...]:
    """The rsync filter for the work directory's logs and artefacts. Transient artefacts
    (``(model, name)`` pairs) are excluded first: rsync takes the first rule that matches."""
    excludes = tuple(f"--exclude='artifacts/{model}/{name}/***'" for model, name in transient)
    return excludes + WORK_COPY_FILTER


def time_limit(
    seconds_per_sample: float,
    staging_seconds: float,
    samples: int,
    conversion_seconds: float = 0.0,
) -> str:
    """``staging + conversion + per_sample × samples``, rounded up to the next 600 s, doubled,
    ``HH:MM:SS``. Never the whole worker time over the samples (Adarsh, 2026-10-19)."""
    estimate = staging_seconds + conversion_seconds + seconds_per_sample * samples
    rounded = max(600, int(math.ceil(estimate / 600.0)) * 600)
    total = rounded * 2
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def estimate_from_runs(
    out_root: Path, plugin: str, model: str
) -> tuple[float, float, float] | None:
    """``(per_sample_s, staging_s, conversion_s)`` of the newest run of ``plugin``/``model``
    under ``out_root``, by ``provenance.ended_utc``; None without one. Only a run whose child
    reported ``inference_s`` and ``conversion_s`` counts: ``per_sample_s`` of any other run
    is the whole worker time over its frames, which must never become an estimate."""
    best: tuple[str, float, float, float] | None = None
    for run_id in list_runs(out_root):
        try:
            provenance = read_run_meta(out_root, run_id).provenance
        except CoperceiveError:
            continue
        if provenance is None or provenance.get("plugin") != plugin:
            continue
        if provenance.get("model") != model:
            continue
        raw_timings = provenance.get("timings")
        if not isinstance(raw_timings, Mapping):
            continue
        timings = cast(Mapping[str, object], raw_timings)
        per_sample = timings.get("per_sample_s")
        staging = timings.get("staging_s")
        conversion = timings.get("conversion_s")
        inference = timings.get("inference_s")
        ended = str(provenance.get("ended_utc") or "")
        numbers = (per_sample, staging, conversion, inference)
        if not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in numbers):
            continue
        assert isinstance(per_sample, (int, float)) and isinstance(staging, (int, float))
        assert isinstance(conversion, (int, float))
        if per_sample <= 0:
            continue
        if best is None or ended > best[0]:
            best = (ended, float(per_sample), float(staging), float(conversion))
    return None if best is None else (best[1], best[2], best[3])


def staged_files(
    scenes_root: Path,
    scenes: Mapping[str, Scene],
    spec: ModelSpec,
    *,
    raw_root: Path | None,
    agent_ids: Mapping[str, Sequence[str]],
) -> tuple[list[str], list[str]]:
    """Scene files (every file except image bytes, and except ``points.bin`` when ``lidar``
    is not a modality) and raw files, relative, sorted, unique."""
    scene_files: set[str] = set()
    raw: set[str] = set()
    lidar = "lidar" in spec.inputs.modalities
    for scene_id, scene in scenes.items():
        directory = scenes_root / scene_id
        for path in directory.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            if path.suffix.lower() in IMAGE_SUFFIXES:
                continue
            if path.name == "points.bin" and not lidar:
                continue
            scene_files.add(str(path.relative_to(scenes_root)))
        if raw_root is None or not spec.inputs.raw:
            continue
        by_id = {agent.agent_id: agent for agent in scene.agents}
        ids = agent_ids.get(scene_id, ())
        sensors = selected_sensors(scene, spec, ids)
        for agent_id in ids:
            agent = by_id[agent_id]
            sensor_ids = [s.sensor_id for s in sensors if s.agent_id == agent_id]
            for time_us in pose_times(scene):
                for item in raw_files(
                    spec,
                    scene_id=scene_id,
                    agent_id=agent_id,
                    agent_type=agent.agent_type.value,
                    sensor_ids=sensor_ids,
                    time_us=time_us,
                    raw_root=raw_root,
                ):
                    raw.add(item.relative)
    return sorted(scene_files), sorted(raw)


def plan_scenes(scenes_root: Path, scene_ids: Sequence[str] | None) -> dict[str, Scene]:
    """The scenes a job is planned over: the named ones, or every scene folder under
    ``scenes_root``, each read in full; a ``BatchError`` for a name with no folder."""
    directories = {path.name: path for path in scene_directories(scenes_root)}
    selected = list(directories) if scene_ids is None else list(scene_ids)
    scenes: dict[str, Scene] = {}
    for scene_id in selected:
        if scene_id not in directories:
            raise BatchError(f"no scene directory {scene_id!r} under {scenes_root}")
        scenes[scene_id] = read_scene(directories[scene_id])
    return scenes


@dataclass(frozen=True)
class EstimatePart:
    """What one model of the job adds to the ``--time`` estimate, as the script's opening
    comment states it. ``source`` is ``earlier-run`` when the seconds are the timings of the
    newest earlier run under ``--out``, and ``manifest`` when they are the plugin's own."""

    model: str
    source: str
    staging_s: float
    conversion_s: float
    per_sample_s: float


@dataclass(frozen=True)
class PinnedTime:
    """A time limit and the estimate it was computed from, as a job spec records them
    (``job.slurm.time`` and ``job.slurm.estimate``). Given to ``plan_sbatch``, they are
    written into the header's ``--time`` and the script's opening comment, and no earlier
    run under ``--out`` is read: ``coperceive repro rerun`` writes the same script whichever
    runs lie there today. ``parts`` has one entry for each model the job runs, in order."""

    time: str
    samples: int
    parts: tuple[EstimatePart, ...]


# The forms of `--time` a job spec pins (the capsule schema's rule for `job.slurm.time`).
_PINNED_TIME = re.compile(r"(?:[0-9]{1,3}-[0-9]{2}|[0-9]{2,4}):[0-5][0-9]:[0-5][0-9]")


def _check_pinned(pinned: PinnedTime, closure: Sequence[ModelSpec]) -> None:
    """A pinned time goes into an ``#SBATCH`` line and its parts into the opening comment:
    the limit must be one of the forms a job spec holds, and the parts must name the models
    this job runs, in the order it runs them."""
    if _PINNED_TIME.fullmatch(pinned.time) is None:
        raise SlurmError(
            f"The pinned time limit {pinned.time!r} is not HH:MM:SS or D-HH:MM:SS, so it "
            "cannot go into #SBATCH --time. Export the capsule again from its run."
        )
    for part in pinned.parts:
        if part.source not in ("manifest", "earlier-run"):
            raise SlurmError(
                f"The pinned estimate of {part.model} names its source {part.source!r}; a job "
                "spec says manifest or earlier-run. Export the capsule again from its run."
            )
    planned = [part.model for part in pinned.parts]
    running = [member.key for member in closure]
    if planned != running:
        raise SlurmError(
            f"The pinned estimate is for the models {', '.join(planned) or 'none'}, but this "
            f"job runs {', '.join(running)}: the plugin manifest now gives the model other "
            "dependencies, so the opening comment of the script cannot be written as planned. "
            "Bind the manifest the job was planned with."
        )


def _member_estimate(
    manifest: Manifest, member: ModelSpec, out_root: Path, pinned: EstimatePart | None
) -> tuple[bool, float, float, float]:
    """``(from an earlier run, per_sample_s, staging_s, conversion_s)`` of one model: the
    pinned part when there is one, else the newest earlier run under ``out_root``, else the
    manifest's resources."""
    if pinned is not None:
        earlier = pinned.source == "earlier-run"
        return earlier, pinned.per_sample_s, pinned.staging_s, pinned.conversion_s
    measured = estimate_from_runs(out_root, manifest.name, member.key)
    if measured is not None:
        return True, *measured
    resources = member.resources
    return (
        False,
        resources.seconds_per_sample,
        resources.staging_seconds,
        resources.conversion_seconds,
    )


@dataclass(frozen=True)
class SlurmPlan:
    job_name: str
    scratch_template: str
    partition: str
    gres: str | None
    cpus: int
    mem_gb: int
    interpreter_module: str | None
    time: str
    constraint: str | None
    modules: tuple[str, ...]
    scene_files: tuple[str, ...]
    raw_files: tuple[str, ...]
    command: tuple[str, ...]
    script: str
    estimate_source: str
    # (option name, absolute source path, staged shell path) for a model whose checkpoint is
    # a file named by an option. `checkpoint: {option: NAME}` in the manifest.
    checkpoints: tuple[tuple[str, str, str], ...] = ()
    # The text of `<run_id>.job.json`, the job spec `write_plan` puts beside the script
    # (docs/spec/repro-card.md, `job`). None when a value of the job does not fit that
    # format; `job_spec_note` is then the one line that says which. The script is the same.
    # A job array has none and no note: each of its tasks has its own, in `array.job_specs`.
    job_spec: str | None = None
    job_spec_note: str = ""
    # What the opening comment of the script was written from: the sample count and one
    # part for each model of the closure, in order. The job spec records them, because the
    # earlier runs they may come from are not the same on another day.
    estimate_samples: int = 0
    estimate_parts: tuple[EstimatePart, ...] = ()
    # Whether the run passed its own GPU request and its own node features. Each writes one
    # comment line into the header, also when the value equals the manifest's, so `gres`
    # and `constraint` alone cannot say whether that line is there. The job spec records both.
    own_gres: bool = False
    own_constraint: bool = False
    # Set when the script is one job array: `write_plan` then writes the task map too.
    array: ArrayJob | None = None
    # What the run will record as `provenance.repair`, as the method here checked it. The job
    # spec holds it; None without `--repair`.
    repair: Mapping[str, object] | None = None


# --- one job array instead of one job per run ---------------------------------------------
# The array's script is the script of one run with an `#SBATCH --array` line, log names per
# task, and a run id and arguments that each task reads from a task map beside the script:
# plain text, one value per line, read by the shell with `read -r` and never evaluated.

ARRAY_TASKS_HEADER = "coperceive-array-tasks 1"
# Version 2: after its arguments, each task has one more line, the checkpoint file it stages.
ARRAY_TASKS_HEADER_2 = "coperceive-array-tasks 2"
ARRAY_LIMIT_MAX = 8
_CLOCK = re.compile(r"([0-9]{2,5}):([0-5][0-9]):([0-5][0-9])")
_TASK_LINE = re.compile(r"task\t(0|[1-9][0-9]{0,5})\t([^\t]+)\t([1-9][0-9]{0,3})")


@dataclass(frozen=True)
class ArrayTask:
    """One task of a job array: the run id of its run, the arguments only its run takes and,
    in an array whose tasks run different models, the checkpoint file it stages (an
    absolute path; ``None`` in every other array)."""

    run_id: str
    argv: tuple[str, ...]
    checkpoint: str | None = None


@dataclass(frozen=True)
class ArrayJob:
    """The tasks of one job array in task order, how many of them may run at once, and the
    ``--time`` every task gets (None: the plan's own estimate).

    ``model_per_task``: each task names its model in its own arguments, so the shared run
    line has no ``--model``. ``checkpoint_option``: each task stages its own checkpoint file
    (``ArrayTask.checkpoint``) and the shared run line points this option at it.
    ``transient``: ``(model, artifact)`` pairs no task copies home, besides those of the
    shared plan's own models; in an array whose tasks choose their model, those of every
    task's model. ``kind`` says what the tasks are cells of. ``job_specs``: each task's own
    ``SlurmPlan.job_spec`` and ``job_spec_note``, in task order, which ``write_plan`` keeps in
    one file for the capsules of the runs; neither changes the script or the task map."""

    tasks: tuple[ArrayTask, ...]
    limit: int
    time: str | None = None
    model_per_task: bool = False
    checkpoint_option: str | None = None
    transient: tuple[tuple[str, str], ...] = ()
    kind: str = "sweep"
    job_specs: tuple[tuple[str | None, str], ...] = ()


def clock_seconds(text: str) -> int:
    """The seconds of an ``HH:MM:SS`` time limit, the form ``time_limit`` writes."""
    match = _CLOCK.fullmatch(text)
    if match is None:
        raise SlurmError(f"time limit {text!r} is not HH:MM:SS")
    hours, minutes, seconds = (int(part) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


# A model run job gets its signal a tenth of its time limit before the limit, but at least
# STOP_NOTICE_MIN_S and at most STOP_NOTICE_MAX_S; a job below STOP_NOTICE_FLOOR_S gets none.
# The desktop app has the same numbers (src-tauri/src/job_submit.rs).
STOP_NOTICE_MIN_S = 60
STOP_NOTICE_MAX_S = 300
STOP_NOTICE_FLOOR_S = 300


def stop_notice_s(limit: str) -> int | None:
    """How many seconds before the time ``limit`` (``HH:MM:SS`` or ``D-HH:MM:SS``) a model run
    job is asked to stop; ``None`` for a limit too short to give some of it away."""
    days, _, clock = limit.rpartition("-")
    seconds = int(days or 0) * 86400 + clock_seconds(clock)
    if seconds < STOP_NOTICE_FLOOR_S:
        return None
    return min(STOP_NOTICE_MAX_S, max(STOP_NOTICE_MIN_S, seconds // 10))


# The stop of a model run job, word for word what the desktop app's job has. A step (the run,
# then the scoring) runs in the background: for a command in the foreground bash would run the
# trap only after that command has ended. The trap passes the stop on and the loop waits again,
# because a signal ends ``wait`` early; ``wait`` gives the exit status of a step that has ended
# already. INT is trapped as well: it would end the shell and leave the step running. rsync sets
# its own handlers, also for a signal that its shell ignores, so ``trap ''`` alone does not
# protect a copy from a cancel that reaches every process of the job.
STOP_LINES = (
    "# Before its time limit or after a cancel the job gets a signal. It is passed on to the step",
    "# that runs, which then ends early. Every finished scene is kept.",
    "STOPPED=",
    "STEP=",
    "on_stop() {",
    "  STOPPED=1",
    "  WAITING=1",
    '  [ -z "$STEP" ] || kill -TERM "$STEP" 2>/dev/null || true',
    '  echo "stop requested: this job ends early, its finished scenes are kept" >&2',
    "}",
    "run_step() {",
    '  "$@" &',
    "  STEP=$!",
    '  [ -z "$STOPPED" ] || kill -TERM "$STEP" 2>/dev/null || true',
    "  WAITING=1",
    '  while [ -n "$WAITING" ]; do',
    "    WAITING=",
    '    wait "$STEP"',
    "    STEP_RC=$?",
    "  done",
    "  STEP=",
    '  return "$STEP_RC"',
    "}",
    "# A signal ends rsync with 20 even when this shell ignores it: that copy is started again.",
    "rsync() {",
    "  local rc=20",
    '  while [ "$rc" -eq 20 ]; do',
    "    rc=0",
    '    command rsync "$@" || rc=$?',
    "  done",
    '  return "$rc"',
    "}",
    "trap on_stop TERM INT",
)


# What a scoring writes into the run folder. A job leaves the earlier ones at home, where a later
# scoring may replace them while it runs.
SCORE_FILES = (
    f"/{EVALUATION_FILE}",
    f"/{FAILURE_FILE}",
    f"/*/{METRICS_FILE}",
    f"/*/{MATCHES_FILE}",
    f"/*/{OUTCOMES_FILE}",
)


def check_array(array: ArrayJob) -> None:
    """Refuse an array that the script or its task map cannot carry, before either is written."""
    if not array.tasks:
        raise SlurmError("a job array needs at least one task")
    if not 1 <= array.limit <= ARRAY_LIMIT_MAX:
        raise SlurmError(
            f"a job array runs 1 to {ARRAY_LIMIT_MAX} tasks at once, not {array.limit}; "
            "choose a limit in that range"
        )
    if array.time is not None:
        clock_seconds(array.time)
    if len(array.job_specs) not in (0, len(array.tasks)):
        raise SlurmError(
            f"the array has {len(array.job_specs)} job specs for {len(array.tasks)} tasks"
        )
    seen: set[str] = set()
    for index, task in enumerate(array.tasks):
        validate_run_id(task.run_id)
        if task.run_id in seen:
            raise SlurmError(
                f"array task {index} repeats the run id {task.run_id!r}; two tasks would "
                "write one run directory"
            )
        seen.add(task.run_id)
        if not task.argv:
            raise SlurmError(f"array task {index} has no arguments of its own")
        for value in task.argv:
            if _has_control_character(value):
                raise SlurmError(
                    f"argument {value!r} of array task {index} has a line break or a control "
                    "character; the task map holds one argument per line"
                )
    try:  # the pairs reach the script's rsync filter, inside single quotes
        for model, name in array.transient:
            check_model_key(model, "the array's transient artifacts")
            check_artifact_name(name, "the array's transient artifacts")
    except ModelSpecError as error:
        raise SlurmError(str(error)) from None
    _check_task_checkpoints(array)


def _check_task_checkpoints(array: ArrayJob) -> None:
    """Every task names its checkpoint, or none does; ``checkpoint_option`` says which. A
    checkpoint is an absolute path to a file: the job's shell checks the same shape."""
    named = [task.checkpoint is not None for task in array.tasks]
    if array.checkpoint_option is None and any(named):
        raise SlurmError("array tasks name checkpoints, but the array has no checkpoint option")
    if array.checkpoint_option is not None:
        try:
            check_model_key(array.checkpoint_option, "the array's checkpoint option")
        except ModelSpecError as error:
            raise SlurmError(str(error)) from None
    for index, task in enumerate(array.tasks):
        path = task.checkpoint
        if array.checkpoint_option is not None and path is None:
            raise SlurmError(f"array task {index} names no checkpoint file to stage")
        if path is not None and (
            not path.startswith("/") or path.endswith("/") or _has_control_character(path)
        ):
            raise SlurmError(
                f"the checkpoint {path!r} of array task {index} is not an absolute file path "
                "without a line break or control character; the task map holds it as one line"
            )


def _faulted_tasks(array: ArrayJob | None) -> bool:
    """Whether every task of ``array`` takes a fault spec of its own (``--perturb=<spec>``),
    as each cell of a sweep's array does: the arguments every task shares then have none, yet
    every run of the array is a faulted one, so a ``--repair`` they share has its fault."""
    return array is not None and all(
        any(word.startswith("--perturb=") for word in task.argv) for task in array.tasks
    )


def array_task_map(array: ArrayJob) -> str:
    """The task map: the header line, then per task one ``task<TAB>index<TAB>run id<TAB>count``
    line followed by ``count`` lines, each one argument exactly as the run receives it. In
    version 2 (tasks that stage their own checkpoint) one more line follows: that file."""
    check_array(array)
    staged = array.checkpoint_option is not None
    lines = [ARRAY_TASKS_HEADER_2 if staged else ARRAY_TASKS_HEADER]
    for index, task in enumerate(array.tasks):
        lines.append(f"task\t{index}\t{task.run_id}\t{len(task.argv)}")
        lines.extend(task.argv)
        if task.checkpoint is not None:
            lines.append(task.checkpoint)
    return "".join(f"{line}\n" for line in lines)


def read_array_task_map(text: str) -> tuple[ArrayTask, ...]:
    """The tasks of a task map, in task order; a SlurmError for any text ``array_task_map``
    does not write. This reader is stricter than the job's shell (``array_select_lines``):
    it also refuses extra tabs in a task line, indices that are not 0, 1, 2, ..., a repeated
    run id and a control character in an argument. The shell stops on a damaged header, task
    line, number or run id and on a missing line, and evaluates nothing it reads."""
    damaged = SlurmError(
        "the task map is not what coperceive writes; emit the job again and leave the file as it is"
    )
    # Only "\n" ends a line, as for the shell's `read`: an argument may hold other separators.
    lines = text.split("\n")
    if lines[0] not in (ARRAY_TASKS_HEADER, ARRAY_TASKS_HEADER_2) or lines[-1] != "":
        raise damaged
    staged = lines[0] == ARRAY_TASKS_HEADER_2
    tasks: list[ArrayTask] = []
    position, end = 1, len(lines) - 1
    while position < end:
        match = _TASK_LINE.fullmatch(lines[position])
        if match is None or int(match.group(1)) != len(tasks):
            raise damaged
        first = position + 1
        position = first + int(match.group(3)) + int(staged)
        if position > end:
            raise damaged
        argv = tuple(lines[first : position - int(staged)])
        tasks.append(ArrayTask(match.group(2), argv, lines[position - 1] if staged else None))
    # The option name is the script's, not the map's: any valid name checks the paths.
    try:
        check_array(ArrayJob(tuple(tasks), 1, checkpoint_option="checkpoint" if staged else None))
    except SlurmError:
        raise damaged from None
    return tuple(tasks)


def array_select_lines(
    task_map: Path, tasks: int, record: Path, *, checkpoints: bool = False
) -> list[str]:
    """The script lines with which one array task finds its run id and its own arguments.

    They stand where a single job has its ``RUN_ID=`` line, before the scratch directory is
    made, so a task that cannot be found creates nothing. Every value of the map reaches a
    variable through ``read -r`` and is used only inside double quotes; the two numbers and the
    run id are matched against fixed patterns before they are compared or used in a path.

    ``record`` is the array's record (``<run-id>.array.json``). A submitted array's files are
    not written again while the record holds its job id, so a task that cannot use its map
    says to delete the record, once no task of the array is waiting or running, and emit
    the job again.

    With ``checkpoints`` the map is version 2: after its arguments each task has one line,
    the checkpoint file it stages, read into ``CELL_CHECKPOINT`` and checked to be an absolute
    path to a file; ``CELL_CHECKPOINT_NAME`` is its last part. The lines of version 1 are
    unchanged without it.
    """
    damaged = "the task map $TASK_MAP is not what coperceive wrote; do not edit it by hand. $AGAIN"
    header = ARRAY_TASKS_HEADER_2 if checkpoints else ARRAY_TASKS_HEADER
    return [
        "# One task of a job array. Its run id and the arguments only its run takes come from",
        "# the task map beside this script, read line by line with `read -r`: a line is kept",
        "# as one word and is never evaluated, expanded or split.",
        f"TASK_MAP={shlex.quote(str(task_map))}",
        f"TASK_RECORD={shlex.quote(str(record))}",
        'TASK="${SLURM_ARRAY_TASK_ID:-}"',
        'RUN_ID=""',
        "CELL_ARGV=()",
        *(['CELL_CHECKPOINT=""'] if checkpoints else []),
        "cell_stop() {",
        "  printf 'coperceive: %s Nothing was run.\\n' \"$1\" >&2",
        "  exit 1",
        "}",
        'AGAIN="Once no task of this job array is waiting or running, delete its record '
        '$TASK_RECORD and emit the job again."',
        f'MAP_DAMAGED="{damaged}"',
        'case "$TASK" in',
        "  '' | *[!0-9]*)",
        '    cell_stop "this script is one task of a job array, but SLURM_ARRAY_TASK_ID is not '
        'a task number. Submit it with sbatch, which reads its --array line."',
        "    ;;",
        "esac",
        '[ -r "$TASK_MAP" ] || cell_stop "the task map $TASK_MAP cannot be read. $AGAIN"',
        "{",
        '  IFS= read -r LINE || LINE=""',
        f'  [ "$LINE" = "{header}" ] || cell_stop "$MAP_DAMAGED"',
        "  while IFS=$'\\t' read -r WORD INDEX NAME COUNT; do",
        '    [ "$WORD" = task ] || cell_stop "$MAP_DAMAGED"',
        '    case "$INDEX" in \'\' | *[!0-9]*) cell_stop "$MAP_DAMAGED" ;; esac',
        '    case "$COUNT" in \'\' | *[!0-9]*) cell_stop "$MAP_DAMAGED" ;; esac',
        "    ARGS=()",
        "    N=0",
        '    while [ "$N" -lt "$COUNT" ]; do',
        '      IFS= read -r LINE || cell_stop "$MAP_DAMAGED"',
        '      ARGS+=("$LINE")',
        "      N=$((N + 1))",
        "    done",
        '    [ "${#ARGS[@]}" -ge 1 ] || cell_stop "$MAP_DAMAGED"',
        *(['    IFS= read -r CHECKPOINT || cell_stop "$MAP_DAMAGED"'] if checkpoints else []),
        '    if [ "$INDEX" = "$TASK" ]; then',
        '      RUN_ID="$NAME"',
        '      CELL_ARGV=("${ARGS[@]}")',
        *(['      CELL_CHECKPOINT="$CHECKPOINT"'] if checkpoints else []),
        "      break",
        "    fi",
        "  done",
        '} < "$TASK_MAP"',
        'case "$RUN_ID" in',
        "  '')",
        f'    cell_stop "array task $TASK is not in the task map $TASK_MAP, which lists tasks 0 '
        f"to {tasks - 1}. Submit the script as it was written; if it was, the map belongs to "
        'another array. $AGAIN"',
        "    ;;",
        '  . | .. | *[!A-Za-z0-9._-]*) cell_stop "$MAP_DAMAGED" ;;',
        "esac",
        *(
            [
                # An absolute path that does not end in "/": the file the task stages.
                'case "$CELL_CHECKPOINT" in /*[!/]) ;; *) cell_stop "$MAP_DAMAGED" ;; esac',
                'CELL_CHECKPOINT_NAME="${CELL_CHECKPOINT##*/}"',
            ]
            if checkpoints
            else []
        ),
    ]


def _per_task_words(array: ArrayJob | None) -> str:
    """What each task of ``array`` takes from its task map besides its run id."""
    model = array is not None and array.model_per_task
    checkpoint = array is not None and array.checkpoint_option is not None
    if model and checkpoint:
        return "model and checkpoint come"
    return "model comes" if model else "checkpoint comes"


def _check_per_task(
    spec: ModelSpec, closure: Sequence[ModelSpec], options: RunOptions, array: ArrayJob
) -> None:
    """Refuse an array whose tasks choose their model or checkpoint where the shared script
    could not follow: a model with dependencies (their runs and copy lines are the model's
    own), and a checkpoint option that is not the model's or has no value to replace."""
    if len(closure) > 1:
        raise SlurmError(
            f"model {spec.key} needs {closure[0].key} to run first, and a job array whose tasks "
            "choose their model runs no dependencies; run such a model as its own job"
        )
    option = array.checkpoint_option
    if option is None:
        return
    declared = None if spec.checkpoint is None else spec.checkpoint.option
    if declared != option or option not in options.options:
        raise SlurmError(
            f"the array's tasks stage checkpoint option {option!r}, but model {spec.key} "
            f"declares {declared!r}; every model of one array must take its checkpoint through "
            "the same option"
        )


def checkpoint_files(
    manifest: Manifest, spec: ModelSpec, options: RunOptions
) -> tuple[tuple[str, str, str], ...]:
    """The checkpoint file a model's `checkpoint` key names, staged for scratch.

    Returns ``(option name, absolute source path, staged shell path)``. The staged path is a
    shell word under ``$SCRATCH/checkpoints/<option>/``; the inner command's
    ``--option <name>=<staged>`` points at it. A model without the key stages nothing.
    """
    checkpoint = spec.checkpoint
    if checkpoint is None:
        return ()
    # Only the models this job would start: the requested one and its dependencies. Another
    # model of the manifest that is not run here may declare a checkpoint of its own (the
    # OpenCOOD plugin registers one model per checkpoint family).
    for member in model_closure(manifest, spec, options):
        if member is not spec and member.checkpoint is not None:
            raise SlurmError(
                f"model {member.key} declares a checkpoint option, but only the requested "
                f"model's checkpoint is staged; run {member.key} as its own --slurm job"
            )
    effective = check_options(spec, options.options)
    value = effective.get(checkpoint.option)
    if not isinstance(value, str) or not value:
        raise SlurmError(
            f"model {spec.key} needs --option {checkpoint.option}=FILE (declared by "
            f"models.{spec.key}.checkpoint); it is staged into the job's scratch"
        )
    source = Path(value).expanduser()
    if not source.is_file():
        raise SlurmError(f"--option {checkpoint.option}={value!r} is not a file to stage")
    name = source.name
    # The staged path sits inside "..." in the job script: a backslash there would escape
    # the closing quote, and a control character has no place in a script line.
    if not name or any(
        ch.isspace() or ch in "\"'`$&;|<>()\\" or unicodedata.category(ch) == "Cc" for ch in name
    ):
        raise SlurmError(
            f"checkpoint file name {name!r} has characters a shell word cannot carry safely"
        )
    staged = f"$SCRATCH/checkpoints/{checkpoint.option}/{name}"
    return ((checkpoint.option, str(source.resolve()), staged),)


def check_header_values(manifest: Manifest, spec: ModelSpec, run_id: str, python: Path) -> None:
    """Every manifest string and CLI value the script writes outside ``shlex.quote``.

    ``parse_manifest`` already refuses these; a Manifest built in code skips the parser,
    so the emitter checks again before any of them reaches a script line: the job name,
    the constraint, secret names, module names, the key of every model the job runs (header
    comment, ``"$SCRATCH/out/<run_id>-<key>/"``), their transient artefact names (inside
    ``--exclude='artifacts/<key>/<name>/***'``) and the checkpoint option name (inside
    ``"$SCRATCH/checkpoints/<option>"``).
    """
    job_name = f"model-{manifest.name}-{run_id}"
    if _RUN_ID.fullmatch(job_name) is None:
        raise SlurmError(
            f"job name {job_name!r} cannot go into #SBATCH --job-name; the manifest name "
            f"{manifest.name!r} must be [a-z0-9_-]+."
        )
    if spec.resources.slurm_constraint is not None:
        check_slurm_constraint(
            spec.resources.slurm_constraint, f"models.{spec.key}.resources.slurm_constraint"
        )
    for secret in manifest.environment.secrets:
        check_secret_name(secret, "environment.secrets")
    try:
        for module in manifest.environment.modules:
            check_module_name(module, "environment.modules")
        for key, member in manifest.models.items():
            check_model_key(key, "models")
            check_model_key(member.key, "models")
            for name in member.outputs.transient_artifacts:
                check_artifact_name(name, f"models.{key}.outputs.transient_artifacts")
            for dependency in member.depends_on:
                check_model_key(dependency.model, f"models.{key}.depends_on")
                check_artifact_name(dependency.artifact, f"models.{key}.depends_on")
            if member.checkpoint is not None:
                check_model_key(member.checkpoint.option, f"models.{key}.checkpoint.option")
    except ModelSpecError as error:
        raise SlurmError(f"{error}; this manifest value cannot go into a job script") from None
    if _has_control_character(str(python)):
        raise SlurmError(
            f"the interpreter path {str(python)!r} has a line break or control character; "
            "it cannot go into a job script (pass --slurm-python with a plain path)."
        )


def resource_request(
    gpu: bool, manifest_constraint: str | None, gres: str | None, constraint: str | None
) -> tuple[str | None, str | None]:
    """A job's ``--gres`` and ``--constraint``: the run's own request first, then the
    manifest's constraint, then the default (``gpu:1`` when the manifest asks for a GPU)."""
    if gres is not None:
        gres = validate_gres(gres)
    if constraint is not None:
        constraint = validate_constraint(constraint)
    if gres is not None and constraint is None and manifest_constraint is not None:
        check_gres_type(gres, manifest_constraint)
    request = gres if gres is not None else ("gpu:1" if gpu else None)
    return request, constraint if constraint is not None else manifest_constraint


def sbatch_header(
    job_name: str,
    *,
    partition: str,
    request: str | None,
    cpus: int,
    mem_gb: int,
    limit: str,
    features: str | None,
    logs_dir: Path,
    own_gres: bool,
    own_constraint: bool,
    secrets: Sequence[str] = (),
    array: ArrayJob | None = None,
    notice: int | None = None,
) -> list[str]:
    """The header every job script of this package shares (``model run`` and ``model
    train``): the notes for a value the run set itself, the ``#SBATCH`` lines, and the
    comment that names secret variables. Every value is validated by the caller. With
    ``array`` (a sweep's job array) it adds the ``--array`` line and names the logs per task.
    ``notice`` is how many seconds before the limit the job's shell gets a TERM; without it
    there is no such line."""
    lines = [
        *(OWN_GRES_NOTE if own_gres else ()),
        *(OWN_CONSTRAINT_NOTE if own_constraint else ()),
        f"#SBATCH --job-name={job_name}",
        *([f"#SBATCH --array=0-{len(array.tasks) - 1}%{array.limit}"] if array is not None else []),
        f"#SBATCH --partition={partition}",
    ]
    if request is not None:
        lines.append(f"#SBATCH --gres={request}")
    lines.append(f"#SBATCH --cpus-per-task={cpus}")
    lines.append(f"#SBATCH --mem={mem_gb}G")
    lines.append(f"#SBATCH --time={limit}")
    if notice is not None:
        # B: the job's shell alone, whose trap passes it on (STOP_LINES).
        lines.append(f"#SBATCH --signal=B:TERM@{notice}")
    if features is not None:
        lines.append(f'#SBATCH --constraint="{features}"')
    # %j is the job id; in an array %A is the array's job id and %a the task index.
    log_id = "%j" if array is None else "%A_%a"
    lines.append(f"#SBATCH --output={logs_dir.resolve()}/%x-{log_id}.out")
    lines.append(f"#SBATCH --error={logs_dir.resolve()}/%x-{log_id}.err")
    lines.append("#SBATCH --mail-type=END,FAIL")
    if secrets:
        lines.append("# secrets read from the job environment: " + ", ".join(secrets))
    return lines


def module_lines(python: Path, interpreter: str | None, modules: Sequence[str]) -> list[str]:
    """The module block: the guard, the purge and the loads; or, for a job that loads
    nothing, a purge only where ``module`` exists."""
    lines: list[str] = []
    if interpreter is not None or modules:
        lines.extend(MODULE_GUARD)
        lines.append("module purge")
    else:
        lines.extend(MODULE_PURGE_IF_PRESENT)
    if interpreter is not None:
        lines.append(f"module load {shlex.quote(interpreter)}  # the interpreter of {python}")
    for name in modules:
        lines.append(f"module load {shlex.quote(name)}")
    return lines


def pythonpath_line(root: Path) -> str:
    """The job's ``PYTHONPATH``: the repository root of the coperceive that wrote the job."""
    return (
        f"export PYTHONPATH={shlex.quote(str(root))}  # the coperceive that emitted this job, "
        "not the venv's editable target"
    )


def plan_sbatch(
    manifest: Manifest,
    spec: ModelSpec,
    *,
    scenes_root: Path,
    scenes: Mapping[str, Scene],
    run_id: str,
    out_root: Path,
    options: RunOptions,
    python: Path,
    logs_dir: Path,
    results_dir: Path,
    partition: str,
    scratch_template: str,
    repo_root: Path | None = None,
    gres: str | None = None,
    constraint: str | None = None,
    array: ArrayJob | None = None,
    pinned: PinnedTime | None = None,
) -> SlurmPlan:
    """The sbatch of ADR 0011 decision 5 for ``coperceive model run`` over ``scenes``.

    ``gres`` and ``constraint`` are the run's own GPU request and node features. Each wins
    over the manifest: without ``gres`` a model with ``gpu: true`` asks for ``gpu:1`` and
    any other model for none; without ``constraint`` the manifest's ``slurm_constraint``
    is written, if it has one.

    With ``array`` the script is one job array: the same header, staging and run, but
    ``run_id`` names the array (job name and file names), and each task takes its own run
    id and arguments from the task map (``array_select_lines``). ``options`` then holds
    what every task shares.

    The job stages the run folder under ``--out`` when there is one (not with ``--force``), as
    ``check_job_run`` expects, and ``--signal`` asks for a TERM before the time limit.

    ``pinned`` is the time limit and estimate of a job spec. With it, ``--time`` and the
    opening comment are written from those values and not estimated again. A job spec
    plans one run, also when that run was a task of a job array, so the two are never given
    together.
    """
    run_id = validate_run_id(run_id)
    if array is not None and pinned is not None:
        raise SlurmError(
            "A job array cannot take a pinned time limit: a pinned limit comes from the job "
            "spec of one run. Plan the array without it, or rerun "
            "the one run whose capsule holds the limit."
        )
    if array is not None:
        check_array(array)
    else:
        check_single_run_id(run_id)
    scratch_template = validate_scratch_template(scratch_template)
    if gres is not None:
        gres = validate_gres(gres)
    if constraint is not None:
        constraint = validate_constraint(constraint)
    if options.eval_protocol not in (None, "default", "legacy"):
        raise SlurmError(
            f"model run --protocol must be default or legacy, got {options.eval_protocol!r}"
        )
    check_agent_list(options)
    # Validate every option before anything is written: an unknown option, a bad value or a
    # required option with no value (a manifest option with no default) is refused here,
    # naming the option, instead of on the compute node after the job was submitted.
    effective = check_options(spec, options.options)
    try:
        check_capture(spec, options)  # as model run refuses it, before the job exists
    except BatchError as error:
        raise SlurmError(str(error)) from None
    if options.perturbation is not None:
        try:
            # A fault that cannot reach the model is refused here, not on the compute node.
            check_fault_target(manifest, spec)
        except FaultRefused as error:
            raise SlurmError(str(error)) from None
    repair: Mapping[str, object] | None = None
    if options.repair is not None:
        try:
            # An unknown method or a bad option is refused here, not on the compute node.
            repair = activate(
                options.repair,
                perturbed=options.perturbation is not None or _faulted_tasks(array),
                modalities=spec.inputs.modalities,
            ).record()
        except RepairError as error:
            raise SlurmError(str(error)) from None
    check_header_values(manifest, spec, run_id, python)
    validate_logs_dir(logs_dir)
    samples = sum(len(pose_times(scene)) for scene in scenes.values())
    closure = model_closure(manifest, spec, options)
    if pinned is not None:
        _check_pinned(pinned, closure)
        samples = pinned.samples
    scene_set: set[str] = set()
    raw_set: set[str] = set()
    per_sample = staging = conversion = 0.0
    parts: list[str] = []
    sources: list[str] = []
    estimate: list[EstimatePart] = []
    for index, member in enumerate(closure):
        requested = options.agent_ids if member is spec else None
        member_agents = {
            sid: select_agents(scene, member, requested) for sid, scene in scenes.items()
        }
        if member is spec and options.perturbation is not None:
            # A fault spec that a scene cannot honour (no ego for the model, a block for the
            # ego, an agent or a sensor the scene lacks) is refused here too, not on the
            # compute node. The ego is the run's own (coperceive.models.faults.fault_ego).
            for sid, scene in scenes.items():
                try:
                    ego = fault_ego(scene, spec, member_agents[sid], effective)
                except FaultRefused as error:
                    raise SlurmError(str(error)) from None
                if ego is not None:
                    check_agents(scene, options.perturbation, ego)
        scene_files_m, raw_m = staged_files(
            scenes_root, scenes, member, raw_root=options.raw_root, agent_ids=member_agents
        )
        scene_set.update(scene_files_m)
        raw_set.update(raw_m)
        earlier, m_per, m_stage, m_conv = _member_estimate(
            manifest, member, out_root, None if pinned is None else pinned.parts[index]
        )
        if earlier:
            newest = f"{manifest.name} {member.key}"
            sources.append(f"provenance.timings of the newest {newest} run under {out_root}")
        else:
            sources.append(
                "the manifest's resources (no earlier run with a timing split under --out)"
            )
        per_sample += m_per
        staging += m_stage
        conversion += m_conv
        parts.append(
            f"{member.key} {m_stage:g} s staging + {m_conv:g} s conversion + {m_per:g} s/sample"
        )
        origin = "earlier-run" if earlier else "manifest"
        estimate.append(EstimatePart(member.key, origin, m_stage, m_conv, m_per))
    scene_files = sorted(scene_set)
    raw = sorted(raw_set)
    source = (
        sources[0]
        if len(sources) == 1
        else "; ".join(
            f"{member.key}: {text}" for member, text in zip(closure, sources, strict=True)
        )
    )
    transient = [
        (member.key, name) for member in closure for name in member.outputs.transient_artifacts
    ]
    if array is not None:
        transient += [pair for pair in array.transient if pair not in transient]
    limit = time_limit(per_sample, staging, samples, conversion) if pinned is None else pinned.time
    if array is not None and array.time is not None:
        limit = array.time
    # The run's own request first, then the manifest, then the default.
    request, features = resource_request(
        spec.resources.gpu, spec.resources.slurm_constraint or None, gres, constraint
    )
    partition = validate_partition(partition)
    job_name = f"model-{manifest.name}-{run_id}"
    slurm_dir = out_root.resolve() / SLURM_DIR
    # An array's files are named after the array; its runs are named by the task map.
    stem = run_id if array is None else run_id + ARRAY_SUFFIX
    scratch_id = run_id if array is None else "$RUN_ID"
    out_word = shlex.quote(str(out_root.resolve()))

    def home_word(suffix: str = "") -> str:
        """The shell word of ``<out>/<run id><suffix>``; in an array the task's own run id."""
        if array is None:
            return shlex.quote(str(out_root.resolve() / f"{run_id}{suffix}"))
        return f'{out_word}/"$RUN_ID{suffix}"'

    per_task = array is not None and (array.model_per_task or array.checkpoint_option is not None)
    if array is not None and per_task:
        _check_per_task(spec, closure, options, array)
    task_option = None if array is None else array.checkpoint_option
    if task_option is None:
        checkpoints = checkpoint_files(manifest, spec, options)
        staged_checkpoints = {option: staged for option, _source, staged in checkpoints}
    else:
        # Each task stages the checkpoint its task map names; nothing is staged for all.
        checkpoints = ()
        task_staged = f"$SCRATCH/checkpoints/{task_option}/$CELL_CHECKPOINT_NAME"
        staged_checkpoints = {task_option: task_staged}
    command = _run_command(
        manifest,
        spec,
        run_id=run_id,
        options=options,
        python=python,
        raw=bool(raw),
        staged_checkpoints=staged_checkpoints,
        array=array is not None,
        model=not (array is not None and array.model_per_task),
    )
    lines: list[str] = [
        "#!/bin/bash",
        f"# {job_name}: emitted by coperceive model run in Slurm mode; --time from {source}:",
        f"#   {staging:g} s staging + {conversion:g} s conversion + {per_sample:g} s/sample x "
        f"{samples} samples, rounded up to 10 min, doubled.",
        *(
            [f"#   summed over the models this run needs: {'; '.join(parts)}."]
            if len(closure) > 1
            else []
        ),
        *(
            [
                f"# One job array of {len(array.tasks)} tasks, at most {array.limit} running at "
                f"once. Every task has the --time of the slowest one, {limit}.",
                *(
                    [f"# Each task's {_per_task_words(array)} from the task map, like its run id."]
                    if per_task
                    else []
                ),
            ]
            if array is not None
            else []
        ),
        "# Compute nodes install nothing and reach no index; the plugin is already in the .venv.",
        *sbatch_header(
            job_name,
            partition=partition,
            request=request,
            cpus=spec.resources.cpus,
            mem_gb=spec.resources.memory_gb,
            limit=limit,
            features=features,
            logs_dir=logs_dir,
            own_gres=gres is not None,
            own_constraint=constraint is not None,
            secrets=manifest.environment.secrets,
            array=array,
            notice=stop_notice_s(limit),
        ),
    ]
    lines.extend(
        [
            "",
            "set -euo pipefail",
            f'SCRATCH="{scratch_template}"',
            *(
                [f"RUN_ID={shlex.quote(run_id)}"]
                if array is None
                else array_select_lines(
                    slurm_dir / f"{stem}.tasks.txt",
                    len(array.tasks),
                    slurm_dir / f"{stem}.json",
                    checkpoints=task_option is not None,
                )
            ),
            'mkdir -p "$SCRATCH"',
            "trap 'rm -rf \"$SCRATCH\"' EXIT",
            'export TMPDIR="$SCRATCH/tmp"',
            'mkdir -p "$TMPDIR" "$SCRATCH/scenes" "$SCRATCH/out" "$SCRATCH/work"',
            "",
        ]
    )
    interpreter = interpreter_module(python)
    lines.extend(module_lines(python, interpreter, manifest.environment.modules))
    root = coperceive_root() if repo_root is None else repo_root.resolve()
    lines.append("")
    lines.append(pythonpath_line(root))
    lines.append("")
    lines.append("STAGE_START=$SECONDS")
    lines.append(
        f"rsync -a --files-from={shlex.quote(str(slurm_dir / f'{stem}.scenes.txt'))} "
        f'{shlex.quote(str(scenes_root.resolve()) + "/")} "$SCRATCH/scenes/"'
    )
    if raw and options.raw_root is not None:
        lines.append('mkdir -p "$SCRATCH/raw"')
        lines.append(
            f"rsync -a --files-from={shlex.quote(str(slurm_dir / f'{stem}.raw.txt'))} "
            f'{shlex.quote(str(options.raw_root.resolve()) + "/")} "$SCRATCH/raw/"'
        )
    if checkpoints:
        lines.append("# The checkpoint archive is staged with the inputs; the run below reads it")
        lines.append("# from scratch through the rewritten --option, never from the shared path.")
        for option, source, _staged in checkpoints:
            lines.append(f'mkdir -p "$SCRATCH/checkpoints/{option}"')
            lines.append(f"rsync -a {shlex.quote(source)} " + f'"$SCRATCH/checkpoints/{option}/"')
    if task_option is not None:
        lines.append("# This task's checkpoint, named in the task map, is staged with the inputs;")
        lines.append("# the run below reads it from scratch, never from the shared path.")
        lines.append(f'mkdir -p "$SCRATCH/checkpoints/{task_option}"')
        lines.append(f'rsync -a "$CELL_CHECKPOINT" "$SCRATCH/checkpoints/{task_option}/"')
    lines.append("STAGING=$((SECONDS - STAGE_START))  # rsync wall time -> timings.staging_s")
    if not options.force:
        lines.extend(
            [
                "# What this run has already: its finished scenes are kept and not run again. Its",
                "# scores stay there.",
                f"if [ -d {home_word()} ]; then",
                '  mkdir -p "$SCRATCH/out/$RUN_ID"',
                "  rsync -a "
                + " ".join(f"--exclude='{name}'" for name in SCORE_FILES)
                + f' {home_word()}/ "$SCRATCH/out/$RUN_ID/"',
                "fi",
            ]
        )
    lines.append("")
    results = results_dir.resolve()
    target = out_root.resolve() / run_id
    lines.extend(
        [
            *STOP_LINES,
            "# The run's exit status is kept: a partial run (3 or 4) still comes home below.",
            "set +e",
            "run_step \\",
            " ".join(command),
            "RC=$?",
            "set -e",
            'echo "model run exit $RC"',
            "",
            "(  # A second signal ends no copy: only this job's shell notes it.",
            "trap '' TERM INT",
            'mkdir -p "$SCRATCH/out/$RUN_ID"',
            f"mkdir -p {home_word()}",
            # Without --force the job only adds scenes.
            *(_outdated_record_lines("$SCRATCH/out/$RUN_ID", home_word()) if options.force else []),
            "# The finished scenes first and then run.json, which names them, in case the job is",
            "# ended before all the rest is copied.",
            "rsync -a --include='/*/' --include='/*/boxes.parquet' --exclude='*' "
            f'--prune-empty-dirs "$SCRATCH/out/$RUN_ID/" {home_word()}/',
            _copy_if_there_line("$SCRATCH/out/$RUN_ID/run.json", home_word()),
            f'rsync -a "$SCRATCH/out/$RUN_ID/" {home_word()}/',
            *[
                line
                for member in closure
                # A dependency is a run of its own: <run_id>-<model>. It is not there when the
                # job was stopped before it, or had no scene left to run.
                if member is not spec
                for line in (
                    f'if [ -d "$SCRATCH/out/{scratch_id}-{member.key}" ]; then',
                    f"  mkdir -p {home_word(f'-{member.key}')}",
                    *(
                        f"  {line}"
                        for line in _outdated_record_lines(
                            f"$SCRATCH/out/{scratch_id}-{member.key}",
                            home_word(f"-{member.key}"),
                        )
                    ),
                    f'  rsync -a "$SCRATCH/out/{scratch_id}-{member.key}/" '
                    f"{home_word(f'-{member.key}')}/",
                    "fi",
                )
            ],
            *environment_capture_lines(
                '"$SCRATCH/out/$RUN_ID/environment.json"',
                python=shlex.quote(str(python)),
            ),
            "",
            f'mkdir -p {shlex.quote(str(results))}/"$SLURM_JOB_ID"',
            f'rsync -a "$SCRATCH/out/" {shlex.quote(str(results))}/"$SLURM_JOB_ID"/',
            "# The work directory's logs and artefacts, not its inputs or any toolkit copy.",
            "rsync -a " + " ".join(work_copy_filter(transient)) + " "
            f'"$SCRATCH/work/" {shlex.quote(str(results))}/"$SLURM_JOB_ID"/work/',
            _copy_if_there_line("$SCRATCH/out/$RUN_ID/environment.json", home_word()),
            ")",
            *(
                evaluate_lines(python, options, results=results, target=target, home=home_word())
                if options.evaluate
                else []
            ),
            # The path is its own shell word: a quoted word inside "..." would not be.
            f'echo "done:" {home_word()} "(exit $RC)"',
            'exit "$RC"',
            "",
        ]
    )
    plan = SlurmPlan(
        job_name=job_name,
        scratch_template=scratch_template,
        partition=partition,
        gres=request,
        cpus=spec.resources.cpus,
        mem_gb=spec.resources.memory_gb,
        interpreter_module=interpreter,
        time=limit,
        constraint=features,
        modules=manifest.environment.modules,
        scene_files=tuple(scene_files),
        raw_files=tuple(raw),
        command=tuple(command),
        script="\n".join(lines),
        estimate_source=source,
        checkpoints=checkpoints,
        estimate_samples=samples,
        estimate_parts=tuple(estimate),
        own_gres=gres is not None,
        own_constraint=constraint is not None,
        array=array,
        repair=repair,
    )
    if array is not None:
        # No job spec for the array itself: the format describes one run, and the array's run
        # id names none. Its tasks' job specs are in ``array.job_specs``.
        return plan
    # The job spec is made from the finished plan and never changes it: a job whose values
    # do not fit the format keeps its script and gets a note in place of the spec.
    job_spec, note = plan_job_spec(
        plan,
        manifest=manifest,
        model=spec.key,
        run_id=run_id,
        scenes_root=scenes_root,
        out_root=out_root,
        options=options,
        python=python,
        logs_dir=logs_dir,
        results_dir=results_dir,
        repo_root=root,
    )
    return replace(plan, job_spec=job_spec, job_spec_note=note)


def _copy_if_there_line(source: str, home: str) -> str:
    return f'[ ! -f "{source}" ] || rsync -a "{source}" {home}/'


def _outdated_record_lines(source: str, home: str) -> list[str]:
    """Remove the scoring records of the run at ``home`` when ``source`` holds new boxes for a
    scene that has boxes there, as ``write_run`` does for a run that is written in place."""
    return [
        "# Scores at home are those of the boxes that are replaced now: their record goes first.",
        f'for boxes in "{source}"/*/boxes.parquet; do',
        "  scene=${boxes%/boxes.parquet}",
        "  scene=${scene##*/}",
        f'  [ ! -e {home}/"$scene"/boxes.parquet ] || '
        f"rm -f {home}/{EVALUATION_FILE} {home}/{FAILURE_FILE}",
        "done",
    ]


def evaluate_lines(
    python: Path,
    options: RunOptions,
    *,
    results: Path,
    target: Path,
    home: str | None = None,
) -> list[str]:
    """``--evaluate`` in the job: score the run after it has come home.

    The model's run line is unchanged. Its output is copied home first (above), so a
    scoring step stopped by ``--time`` or memory never costs a finished run. Then
    ``eval run`` scores it on the scenes this job staged, and the run directory, now with
    ``metrics.json`` and ``evaluation.json``, is copied home again. ``evaluation.json`` comes
    last, and one at home that this scoring replaces goes first, so a copy that is cut short
    leaves a run that is not scored there. ``eval run`` sees the record that is at home now, and
    when it leaves that one in place, only its ``evaluation.failed.json`` goes home. A run without
    ``run.json`` counts as a scoring failure, not a skip, and so does a job that was asked to
    stop, which starts no scoring. A model failure keeps its code; a complete run whose
    scoring failed exits 5 (spec §Exit codes). ``home`` is the shell word of the run's
    directory when it is not the plain ``target`` path (a job array). ``run_step`` and
    ``STOPPED`` are those of ``STOP_LINES``.
    """
    home_word = shlex.quote(str(target)) if home is None else home
    results_word = shlex.quote(str(results))
    run = "$SCRATCH/out/$RUN_ID"
    argv = [
        shlex.quote(str(python)),
        "-m",
        "coperceive",
        "eval",
        "run",
        '"$RUN_ID"',
        "--root",
        '"$SCRATCH/scenes"',
        "--predictions",
        '"$SCRATCH/out"',
    ]
    if options.eval_protocol is not None:
        argv.extend(["--protocol", shlex.quote(options.eval_protocol)])
    if options.eval_config is not None:
        argv.extend(["--config", shlex.quote(str(options.eval_config.resolve()))])
    if options.eval_preset is not None:
        argv.extend(["--preset", shlex.quote(options.eval_preset)])
    return [
        "",
        "# --evaluate: score the run, as 'eval run' does, on the scenes staged above.",
        "EVAL_RC=0",
        'if [ -n "$STOPPED" ]; then',
        '  echo "eval run skipped: the job was asked to stop; submit it again to go on" >&2',
        "  EVAL_RC=1",
        'elif [ -f "$SCRATCH/out/$RUN_ID/run.json" ]; then',
        "  set +e",
        "  # The record at home, so that a scoring that fails does not replace a good one.",
        f'  [ ! -f {home_word}/{EVALUATION_FILE} ] || cp -p {home_word}/{EVALUATION_FILE} "{run}/"',
        "  run_step \\",
        "  " + " ".join(argv),
        "  EVAL_RC=$?",
        "  set -e",
        "  trap '' TERM INT  # only the last copies are left",
        '  echo "eval run exit $EVAL_RC"',
        "  # A scoring that failed beside a good one brings its reason home and nothing else. One",
        "  # that was stopped or killed (a status above 1) leaves files cut short: they stay here.",
        "  # A record at home that is replaced goes first, and the new one comes last.",
        f'  if [ -f "{run}/{FAILURE_FILE}" ]; then',
        f'    rsync -a "{run}/{FAILURE_FILE}" {home_word}/',
        f'    rsync -a "{run}/{FAILURE_FILE}" {results_word}/"$SLURM_JOB_ID"/"$RUN_ID"/',
        '  elif [ "$EVAL_RC" -le 1 ]; then',
        f'    rsync -a "$SCRATCH/out/" {results_word}/"$SLURM_JOB_ID"/',
        f'    cmp -s "{run}/{EVALUATION_FILE}" {home_word}/{EVALUATION_FILE} || '
        f"rm -f {home_word}/{EVALUATION_FILE} {home_word}/{FAILURE_FILE}",
        f"    rsync -a --exclude='/{EVALUATION_FILE}' \"{run}/\" {home_word}/",
        f'    rsync -a "{run}/" {home_word}/',
        "  fi",
        "else",
        "  # No run.json means nothing to score: a failure, never a silent skip.",
        '  echo "eval run skipped: no run.json for $RUN_ID" >&2',
        "  EVAL_RC=1",
        "fi",
        "# The model's own failure wins; a complete run whose scoring failed exits 5.",
        f'if [ "$RC" -eq 0 ] && [ "$EVAL_RC" -ne 0 ]; then RC={EXIT_EVAL}; fi',
    ]


def _run_command(
    manifest: Manifest,
    spec: ModelSpec,
    *,
    run_id: str,
    options: RunOptions,
    python: Path,
    raw: bool,
    staged_checkpoints: Mapping[str, str] | None = None,
    array: bool = False,
    model: bool = True,
) -> list[str]:
    """The same ``model run`` against the staged copy; never ``--slurm``.

    An option in ``staged_checkpoints`` is rendered as its staged path under ``$SCRATCH``
    (double-quoted so the job expands it); other option values are quoted as usual. In a
    job array the run id and the last arguments are the task's own, as two quoted
    expansions of what the task read from the task map. Without ``model`` the line has no
    ``--model``: each task of the array names its own among its arguments.
    """
    assert manifest.source is not None
    argv: list[str] = [
        shlex.quote(str(python)),
        "-m",
        "coperceive",
        "model",
        "run",
        "--manifest",
        shlex.quote(str(manifest.source.resolve())),
        "--scenes",
        '"$SCRATCH/scenes"',
        "--out",
        '"$SCRATCH/out"',
        "--run-id",
        '"$RUN_ID"' if array else shlex.quote(run_id),
        "--work",
        '"$SCRATCH/work"',
        "--staging-seconds",
        '"$STAGING"',
        *(["--model", shlex.quote(spec.key)] if model else []),
    ]
    if options.eval_protocol is not None:
        argv.extend(["--protocol", shlex.quote(options.eval_protocol)])
    if raw:
        argv.extend(["--raw-root", '"$SCRATCH/raw"'])
    if options.agent_ids:
        argv.extend(["--agents", shlex.quote(",".join(options.agent_ids))])
    if options.source:
        argv.extend(["--source", shlex.quote(options.source)])
    if options.scene_ids:
        argv.extend(["--scene-ids", shlex.quote(",".join(options.scene_ids))])
    for root in options.media_roots:
        argv.extend(["--media-root", shlex.quote(str(root.resolve()))])
    if options.artifacts_dir is not None:
        argv.extend(["--artifacts", shlex.quote(str(options.artifacts_dir.resolve()))])
    if not options.auto_dependencies:
        argv.append("--no-auto-dependencies")
    staged = staged_checkpoints or {}
    for key, value in options.options.items():
        if key in staged:
            argv.extend(["--option", f'"{key}={staged[key]}"'])
        else:
            argv.extend(["--option", shlex.quote(f"{key}={value}")])
    if options.frame_timeout_s is not None:
        argv.extend(["--frame-timeout", f"{options.frame_timeout_s:g}"])
    if options.run_timeout_s is not None:
        argv.extend(["--run-timeout", f"{options.run_timeout_s:g}"])
    if not options.cache:
        argv.append("--no-cache")
    if options.hash_inputs:
        argv.append("--hash-inputs")
    if options.force:
        argv.append("--force")
    if options.perturbation is not None:
        argv.extend(["--perturb", shlex.quote(options.perturbation.canonical())])
    if options.repair is not None:
        # One word each, so a value that starts with "-" is never read as a flag.
        argv.append(shlex.quote(f"--repair={options.repair.name}"))
        for key, value in options.repair.options:
            argv.append(shlex.quote(f"--repair-option={key}={value}"))
    if options.capture_features:
        argv.append("--capture-features")
    if options.capture_max_bytes is not None:
        argv.extend(["--capture-max-bytes", str(options.capture_max_bytes)])
    if options.plugin_python is not None:
        # Exactly as given: the node sees the path the user checked on the login node.
        argv.extend(["--plugin-python", shlex.quote(str(options.plugin_python))])
    elif code_folder(spec, options.options):
        # The plan took no interpreter from the clone's record, so the job never reads one:
        # it runs the manifest's interpreter, as its job spec says.
        argv.append("--no-recorded-python")
    if array:
        argv.append('"${CELL_ARGV[@]}"')
    return argv


def write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` to a new file beside ``path`` and rename it onto ``path``: a reader sees
    the earlier file or the whole new one, and a write that fails leaves the earlier file."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise


def job_spec_path(out_root: Path, run_id: str) -> Path:
    """Where ``write_plan`` puts the job spec of ``run_id``: beside its job script."""
    return out_root / SLURM_DIR / f"{validate_run_id(run_id)}{JOB_SPEC_SUFFIX}"


@dataclass(frozen=True)
class PlanFiles:
    """What ``write_plan_files`` wrote: the job script, and the job spec beside it. Without
    a job spec, ``job_spec`` is ``None`` and ``job_spec_note`` is the one line that says why
    (empty for a job array, whose tasks' job specs are in one file of their own)."""

    script: Path
    job_spec: Path | None
    job_spec_note: str


def write_plan(plan: SlurmPlan, out_root: Path, run_id: str) -> Path:
    """``<out_root>/.slurm/<run_id>.sbatch`` plus the two ``--files-from`` lists, and the
    job spec ``<run_id>.job.json`` when the plan has one; for a job array
    ``<run_id>.array.sbatch``, its lists, the task map ``<run_id>.array.tasks.txt`` and the
    tasks' job specs ``<run_id>.array.jobs.jsonl``.
    Returns the script's path; ``write_plan_files`` also says what became of the job spec."""
    return write_plan_files(plan, out_root, run_id).script


def write_plan_files(plan: SlurmPlan, out_root: Path, run_id: str) -> PlanFiles:
    """Write the files of ``plan`` and say which. The job script and its lists come first,
    as they always did. The job spec is written last and can never stop a plan: when the
    plan has none, or the file cannot be written, the script stays as written and the
    result carries one line to show.

    A task of an array reads the lists and the task map when it starts, so each file of an
    array is moved into place whole: the lists and the task map first, then the script. The
    job specs of its tasks come after it, in one file (``coperceive.models.array_jobs``);
    without them, that file of an earlier plan is removed.
    """
    run_id = validate_run_id(run_id)
    directory = out_root / SLURM_DIR
    directory.mkdir(parents=True, exist_ok=True)
    if plan.array is not None:
        stem = run_id + ARRAY_SUFFIX
        write_text_atomic(
            directory / f"{stem}.scenes.txt", "".join(f"{item}\n" for item in plan.scene_files)
        )
        if plan.raw_files:
            write_text_atomic(
                directory / f"{stem}.raw.txt", "".join(f"{item}\n" for item in plan.raw_files)
            )
        task_map = array_task_map(plan.array)
        write_text_atomic(directory / f"{stem}.tasks.txt", task_map)
        write_text_atomic(directory / f"{stem}.sbatch", plan.script)
        jobs = directory / f"{stem}{ARRAY_JOBS_SUFFIX}"
        if plan.array.job_specs:
            text = array_jobs_text(run_id, plan.array, plan.script, task_map)
            write_text_atomic(jobs, text)
        else:
            jobs.unlink(missing_ok=True)
        return PlanFiles(script=directory / f"{stem}.sbatch", job_spec=None, job_spec_note="")
    check_single_run_id(run_id)
    (directory / f"{run_id}.scenes.txt").write_text(
        "".join(f"{item}\n" for item in plan.scene_files), encoding="utf-8"
    )
    if plan.raw_files:
        (directory / f"{run_id}.raw.txt").write_text(
            "".join(f"{item}\n" for item in plan.raw_files), encoding="utf-8"
        )
    path = directory / f"{run_id}.sbatch"
    path.write_text(plan.script, encoding="utf-8")
    written, note = write_job_spec(
        job_spec_path(out_root, run_id),
        run_id,
        plan.job_spec,
        plan.job_spec_note,
        repaired=plan.repair is not None,
    )
    return PlanFiles(script=path, job_spec=written, job_spec_note=note)


def submit(path: Path) -> str:
    """``sbatch <path>`` as an argv list; returns the job id."""
    try:
        done = subprocess.run(  # noqa: S603 - argv list, no shell
            ["sbatch", str(path)], shell=False, capture_output=True, text=True, check=True
        )
    except FileNotFoundError:
        raise SlurmError("sbatch is not on PATH") from None
    except subprocess.CalledProcessError as exc:
        raise SlurmError(f"sbatch failed: {exc.stderr.strip() or exc}") from None
    match = re.search(r"Submitted batch job (\d+)", done.stdout)
    if match is None:
        raise JobIdUnreadError(f"unexpected sbatch output: {done.stdout.strip()!r}")
    return match.group(1)


__all__ = [
    "ARRAY_LIMIT_MAX",
    "ARRAY_SUFFIX",
    "ARRAY_TASKS_HEADER",
    "ARRAY_TASKS_HEADER_2",
    "CONSTRAINT_ALLOWED",
    "GRES_ALLOWED",
    "MODULE_GUARD",
    "MODULE_PURGE_IF_PRESENT",
    "SLURM_DIR",
    "STOP_LINES",
    "WORK_COPY_FILTER",
    "model_closure",
    "work_copy_filter",
    "ArrayJob",
    "ArrayTask",
    "EstimatePart",
    "JobIdUnreadError",
    "PinnedTime",
    "PlanFiles",
    "SlurmError",
    "SlurmPlan",
    "array_select_lines",
    "array_task_map",
    "check_array",
    "check_gres_type",
    "check_header_values",
    "check_single_run_id",
    "checkpoint_files",
    "clock_seconds",
    "coperceive_root",
    "estimate_from_runs",
    "interpreter_module",
    "job_spec_path",
    "module_lines",
    "plan_sbatch",
    "plan_scenes",
    "pythonpath_line",
    "read_array_task_map",
    "resource_request",
    "sbatch_header",
    "staged_files",
    "stop_notice_s",
    "submit",
    "time_limit",
    "validate_constraint",
    "validate_gres",
    "validate_logs_dir",
    "validate_run_id",
    "write_plan",
    "write_plan_files",
    "write_text_atomic",
]
