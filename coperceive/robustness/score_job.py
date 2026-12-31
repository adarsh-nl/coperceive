# SPDX-License-Identifier: Apache-2.0
"""``coperceive robustness sweep --slurm --score-only``: score a finished sweep in one short job.

The tasks of a job array run the model and score nothing, and ``sweep.json`` needs every cell,
so the scoring is a step of its own. It matches every box of every frame of every cell in one
Python process: too much for a login node, and nothing a GPU helps with. This module writes one
job that asks for no GPU and one CPU and runs the same ``robustness sweep`` command with
``--score-only``, so the model never runs and each cell's ``run.json`` keeps the job that made
its boxes.

Beside the script, ``<out>/.slurm/<run-id>.score.json`` (format ``coperceive-sweep-score-job``
version 1) holds the job id of the last submission: a second ``--submit`` is refused until the
scheduler says that this job has ended, and the desktop app reads the job's state from it.
``<run-id>.score.submitting`` is there from just before ``sbatch`` until the record holds the id.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import shlex
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from coperceive.hpc.scheduler import JobState, SchedulerError, SlurmAdapter
from coperceive.models.slurm import (
    SLURM_DIR,
    JobIdUnreadError,
    SlurmError,
    check_header_values,
    coperceive_root,
    interpreter_module,
    module_lines,
    pythonpath_line,
    sbatch_header,
    submit,
    validate_logs_dir,
    validate_run_id,
    write_text_atomic,
)
from coperceive.models.spec import select_model
from coperceive.models.train import check_time_limit
from coperceive.robustness.array import run_scheduler
from coperceive.robustness.sweep import SweepError, SweepOptions, check_scorable

RECORD_FORMAT = "coperceive-sweep-score-job"
RECORD_VERSION = 1
#: The job's time limit when none is given: a bound, not an estimate.
DEFAULT_SCORE_TIME = "04:00:00"
SCORE_CPUS = 1

#: The options of ``robustness sweep`` the job's command repeats, by kind and in this order.
VALUES = (
    "manifest model scenes scene_ids out run_id agents source raw_root plugin_python "
    "frame_timeout run_timeout work preset repair max_cells"
).split()
LISTS = ("media_root", "option", "config", "repair_option")
SWITCHES = ("no_cache", "hash_inputs")
#: Options that have no meaning for the scoring job: refused, never dropped in silence.
REFUSED = (
    "slurm_array slurm_array_limit slurm_gres slurm_constraint slurm_results slurm_scratch_template"
).split()


def _flag(name: str) -> str:
    return "--" + name.replace("_", "-")


def check_score_flags(args: argparse.Namespace) -> None:
    """The flags beside ``--score-only``; a wrong combination is refused before any work."""
    for name in REFUSED:
        if getattr(args, name) not in (None, False):
            raise SweepError(
                f"{_flag(name)} cannot be used with --score-only: scoring runs no model, needs "
                f"no GPU and no scratch folder. Leave out {_flag(name)}."
            )
    for name in ("submit", "slurm_time"):
        if getattr(args, name) and not args.slurm:
            raise SweepError(
                f"{_flag(name)} needs --slurm: without it --score-only scores the cells on this "
                f"machine. Add --slurm to write the scoring job, or leave out {_flag(name)}."
            )


def score_argv(args: argparse.Namespace) -> list[str]:
    """The arguments of the job's command: this sweep's own options with ``--score-only`` and
    without the Slurm options. A value is one word with its flag, so one that starts with a
    dash stays a value."""
    words = ["robustness", "sweep"]
    for name in VALUES:
        value = getattr(args, name)
        if value is not None:
            words.append(f"{_flag(name)}={value}")
    for name in LISTS:
        words += [f"{_flag(name)}={value}" for value in cast(list[object], getattr(args, name))]
    words += [_flag(name) for name in SWITCHES if getattr(args, name)]
    words += ["--score-only", "--", str(args.definition)]
    if args.plugin is not None:
        words.append(str(args.plugin))
    return words


def _record_path(out: Path, run_id: str) -> Path:
    return out / SLURM_DIR / f"{run_id}.score.json"


def _recorded_job(out: Path, run_id: str) -> str | None:
    """The job id of the last submission; None without a record this module wrote."""
    try:
        raw: object = json.loads(_record_path(out, run_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    node: Mapping[str, object] = cast(Mapping[str, object], raw) if isinstance(raw, dict) else {}
    job_id = node.get("job_id")
    known = (node.get("format"), node.get("format_version")) == (RECORD_FORMAT, RECORD_VERSION)
    if known and isinstance(job_id, str) and job_id.isascii() and job_id.isdigit():
        return job_id
    return None


def _marker_path(out: Path, run_id: str) -> Path:
    return out / SLURM_DIR / f"{run_id}.score.submitting"


def _open_submission(out: Path, run_id: str) -> str:
    """What to do about a submission whose job id is in no record."""
    marker = _marker_path(out, run_id)
    return (
        f"A submission of the scoring job of run id {run_id!r} was started and its job id is not "
        f"recorded, so that job may be queued. Look for the job name score-{run_id} with squeue. "
        "If it is there, wait until it has ended or cancel it with scancel. When no such job is "
        f"queued, delete {marker} and run the command again."
    )


def _scoring_state(job_id: str) -> JobState | None:
    """The state of the recorded job; None when the queue answered that it does not hold the
    job and the accounting has no word for it, so it has ended. A queue that did not answer is
    not that: the state is then ``unknown``, unless the accounting knows it."""
    answered = False

    def ask(argv: Sequence[str], *, stdin: str | None = None) -> str:
        nonlocal answered
        queue = argv[0] == "squeue"
        try:
            text = run_scheduler(argv, stdin=stdin)
        except SchedulerError as error:
            # squeue fails for a job it has forgotten, and that is an answer.
            answered = answered or (queue and "invalid job id" in str(error).lower())
            raise
        answered = answered or queue
        return text

    try:
        state, word = SlurmAdapter(ask).job_state(job_id)
    except SchedulerError:
        state, word = JobState.UNKNOWN, ""
    return None if answered and not word else state


def _check_no_scoring_job(out: Path, run_id: str) -> str | None:
    """Refuse a second scoring job unless the first has ended: both would write the same files
    at the same time. Returns the id of the job that has ended; None without a record."""
    if _marker_path(out, run_id).exists():
        raise SweepError(f"Nothing was submitted. {_open_submission(out, run_id)}")
    job_id = _recorded_job(out, run_id)
    if job_id is None:
        return None
    state = _scoring_state(job_id)
    if state is JobState.PENDING or state is JobState.RUNNING:
        raise SweepError(
            f"Nothing was submitted. Scoring job {job_id} of run id {run_id!r} is {state.value}. "
            f"Wait until it has ended, or cancel it with scancel {job_id}, then run the command "
            "again."
        )
    if state is JobState.UNKNOWN:
        raise SweepError(
            f"Nothing was submitted. The scheduler did not say whether scoring job {job_id} of "
            f"run id {run_id!r} has ended. Run the command again in a moment. If squeue on this "
            f"machine does not list that job, delete {_record_path(out, run_id)} first."
        )
    return job_id


def write_score_job(
    args: argparse.Namespace, options: SweepOptions, partition: str, *, submit: bool
) -> None:
    """Check that every cell is complete, write the job script, print it; ``sbatch`` it only
    with ``submit`` and then record its job id."""
    run_id = validate_run_id(options.run_id)
    limit = check_time_limit(str(args.slurm_time or "").strip() or DEFAULT_SCORE_TIME)
    python = Path(args.slurm_python) if args.slurm_python else Path(sys.executable)
    logs_dir = Path(args.slurm_logs) if args.slurm_logs else Path.home() / "logs"
    validate_logs_dir(logs_dir)
    model = select_model(options.manifest, options.model)
    check_header_values(options.manifest, model, run_id, python)
    cells = check_scorable(options)
    ended = _check_no_scoring_job(options.out, run_id) if submit else None
    name = f"score-{run_id}"
    # The scenes are read whole, as each cell's own job reads them: its memory is enough.
    memory = model.resources.memory_gb
    header = sbatch_header(
        name,
        partition=partition,
        request=None,
        cpus=SCORE_CPUS,
        mem_gb=memory,
        limit=limit,
        features=None,
        logs_dir=logs_dir,
        own_gres=False,
        own_constraint=False,
    )
    command = shlex.join([str(python), "-m", "coperceive", *score_argv(args)])
    lines = [
        "#!/bin/bash",
        f"# {name}: emitted by coperceive robustness sweep --slurm --score-only. It scores the",
        "# finished cells and writes sweep.json. No model runs, so it asks for no GPU.",
        *header,
        "",
        "set -euo pipefail",
        *module_lines(python, interpreter_module(python), ()),
        pythonpath_line(coperceive_root()),
        "# The folder the command was typed in: its relative paths mean the same here.",
        f"cd -- {shlex.quote(str(Path.cwd()))}",
        command,
        "",
    ]
    script = options.out / SLURM_DIR / f"{run_id}.score.sbatch"
    script.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(script, "\n".join(lines))
    count = "1 cell" if cells == 1 else f"{cells} cells"
    print(f"score job {name}: {count}, {SCORE_CPUS} CPU, {memory} GB of memory, no GPU")
    print(f"time limit: {limit}")
    print(f"wrote {script}")
    print("\n".join(lines), end="")
    if not submit:
        print(f"emitted 1 score job for {count}; no job submitted")
        return
    _submit(options.out, run_id, script, ended)
    print(f"submitted 1 score job for {count}; it writes {options.out / 'sweep.json'}")


def _submit(out: Path, run_id: str, script: Path, ended: str | None) -> None:
    """``sbatch`` the script once and record its job id. The marker is made before and removed
    after, so a submission that was cut off stops the next one; as a new file, it also stops
    one of two commands started at the same time. The other of the two may have finished
    before this marker: the record then names another job than ``ended``, the one this command
    looked at."""
    marker = _marker_path(out, run_id)
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        raise SweepError(f"Nothing was submitted. {_open_submission(out, run_id)}") from None
    except OSError as error:
        raise SweepError(
            f"Nothing was submitted: {marker.parent} cannot be written ({error}). Free space or "
            "fix the folder, then run the command again."
        ) from None
    other = _recorded_job(out, run_id)
    if other not in (None, ended):
        with contextlib.suppress(OSError):
            marker.unlink(missing_ok=True)
        raise SweepError(
            f"Nothing was submitted. Another command has just submitted scoring job {other} of "
            f"run id {run_id!r}. Wait until it has ended before you run the command again."
        )
    try:
        job_id = submit(script)
    except JobIdUnreadError as error:
        raise SweepError(
            f"sbatch gave no job id ({error}). {_open_submission(out, run_id)}"
        ) from None
    except SlurmError:
        with contextlib.suppress(OSError):
            marker.unlink(missing_ok=True)
        raise
    # The id is on the screen before the record is written, so it is never lost.
    print(f"job {job_id}", flush=True)
    document = {
        "format": RECORD_FORMAT,
        "format_version": RECORD_VERSION,
        "script": f"{SLURM_DIR}/{script.name}",
        "job_id": job_id,
    }
    path = _record_path(out, run_id)
    try:
        write_text_atomic(path, json.dumps(document, indent=2) + "\n")
        marker.unlink()
    except OSError as error:
        raise SweepError(
            f"Scoring job {job_id} was submitted, but its record {path} could not be completed "
            f"({error}). When that job has ended, delete {marker}. Until that file is gone the "
            "scoring is not submitted again."
        ) from None


__all__ = [
    "DEFAULT_SCORE_TIME",
    "check_score_flags",
    "score_argv",
    "write_score_job",
]
