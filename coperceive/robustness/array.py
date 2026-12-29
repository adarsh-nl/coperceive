# SPDX-License-Identifier: Apache-2.0
"""A sweep as one Slurm job array: its limits, the record of the job and per-cell status.

``coperceive robustness sweep --slurm --slurm-array`` writes one script for all cells
(``coperceive.models.slurm.plan_sbatch`` with an ``ArrayJob``) instead of one per cell. This
module holds what belongs to the array and not to the script:

* the limits printed before anything is written or submitted (``ArrayLimits``);
* the record ``<out>/.slurm/<run-id>.array.json`` (format ``coperceive-sweep-array`` version 1):
  the script, the task map, the task count, how many run at once, the time limit per task and,
  after a submission by ``--submit``, the array's job id. ``sweep.json`` repeats these as
  ``slurm_array``. A sweep's record also has ``made_from``: a fingerprint of everything but
  the fault spec that names its cells' runs, so that the scoring run can say what changed;
* the submission itself, with a marker file that outlives a record that could not be written;
* ``coperceive robustness status``: the scheduler's own state of every cell.

Paths in the record are relative to ``--out``, and ``made_from`` holds digests of the folders
and options, so the record names no home directory.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from coperceive.hpc.scheduler import JobState, SchedulerError, SlurmAdapter
from coperceive.models.slurm import (
    ARRAY_LIMIT_MAX,
    ARRAY_SUFFIX,
    SLURM_DIR,
    ArrayTask,
    SlurmError,
    SlurmPlan,
    clock_seconds,
    read_array_task_map,
    submit,
    validate_run_id,
    write_text_atomic,
)

RECORD_FORMAT = "coperceive-sweep-array"
RECORD_VERSION = 1
SCHEDULER_TIMEOUT_S = 60
MARKER_TEXT = (
    "A submission of this job array was started. This file is removed once the job id is in "
    "the record beside it.\n"
)


@dataclass(frozen=True)
class ArrayLimits:
    """What one job array can use at most. The upper bound is ``cells x time limit x
    per_task`` in hours of ``resource`` (GPU when a task asks for one, else CPU)."""

    job_name: str
    cells: int
    limit: int
    time: str
    resource: str
    per_task: int

    @property
    def seconds(self) -> int:
        """Seconds of ``resource`` the array can hold in all."""
        return self.cells * clock_seconds(self.time) * self.per_task

    @property
    def hours(self) -> float:
        return self.seconds / 3600

    def lines(self) -> tuple[str, ...]:
        cells = "1 cell" if self.cells == 1 else f"{self.cells} cells"
        tasks = "1 task" if self.cells == 1 else f"{self.cells} tasks"
        held = self.resource if self.per_task == 1 else f"{self.resource}s"
        # Rounded up to the next hundredth of an hour (36 s), in whole numbers: the printed
        # figure is never below the bound it names.
        hundredths = -(-self.seconds // 36)
        return (
            f"array job {self.job_name}: {cells}, at most {self.limit} running at once",
            f"time limit per task: {self.time}",
            f"upper bound: {hundredths // 100}.{hundredths % 100:02d} {self.resource} hours "
            f"({tasks} x {self.time} x {self.per_task} {held}); a task that ends earlier uses less",
        )


@dataclass(frozen=True)
class ArrayRecord:
    """The record of one emitted job array; ``job_id`` is None until ``--submit`` has
    submitted it. ``made_from`` is what a sweep's cells were made from, by name
    (``coperceive.robustness.sweep``); None in the record of a grid of experiments and in one
    written before the field existed."""

    script: str
    task_map: str
    tasks: int
    limit: int
    time_limit: str
    job_id: str | None = None
    made_from: Mapping[str, str] | None = None

    def to_json(self) -> dict[str, object]:
        """The fields ``sweep.json`` repeats as ``slurm_array``: all but ``made_from``."""
        return {
            "script": self.script,
            "task_map": self.task_map,
            "tasks": self.tasks,
            "limit": self.limit,
            "time_limit": self.time_limit,
            "job_id": self.job_id,
        }


def array_limits(plan: SlurmPlan, submitted: ArrayRecord | None = None) -> ArrayLimits:
    """The limits of an array plan, from its header values alone. With the record of the
    array already submitted for the plan's tasks, that array's own limit and time limit: its
    files are kept, and a newer estimate does not change a job that is already queued."""
    assert plan.array is not None
    if plan.gres is not None:  # gpu:<count> or gpu:<type>:<count>
        resource, per_task = "GPU", int(plan.gres.rsplit(":", 1)[1])
    else:
        resource, per_task = "CPU", plan.cpus
    limit, time = plan.array.limit, plan.time
    if submitted is not None:
        limit, time = submitted.limit, submitted.time_limit
    return ArrayLimits(plan.job_name, len(plan.array.tasks), limit, time, resource, per_task)


def record_path(out: Path, run_id: str) -> Path:
    return out / SLURM_DIR / f"{run_id}{ARRAY_SUFFIX}.json"


def submitting_path(out: Path, run_id: str) -> Path:
    """The marker of a submission that was started: there from just before ``sbatch`` until
    the record holds the job id."""
    return out / SLURM_DIR / f"{run_id}{ARRAY_SUFFIX}.submitting"


def record_for(
    plan: SlurmPlan,
    run_id: str,
    job_id: str | None = None,
    made_from: Mapping[str, str] | None = None,
) -> ArrayRecord:
    """The record of the array ``plan`` as ``write_plan`` names its files."""
    assert plan.array is not None
    stem = f"{SLURM_DIR}/{run_id}{ARRAY_SUFFIX}"
    return ArrayRecord(
        script=f"{stem}.sbatch",
        task_map=f"{stem}.tasks.txt",
        tasks=len(plan.array.tasks),
        limit=plan.array.limit,
        time_limit=plan.time,
        job_id=job_id,
        made_from=made_from,
    )


def write_array_record(out: Path, run_id: str, record: ArrayRecord) -> Path:
    """Write the record, moved into place whole: a write that fails leaves the earlier one."""
    path = record_path(out, run_id)
    document = {"format": RECORD_FORMAT, "format_version": RECORD_VERSION, **record.to_json()}
    if record.made_from is not None:
        document["made_from"] = dict(record.made_from)
    write_text_atomic(path, json.dumps(document, indent=2) + "\n")
    return path


def read_array_record(out: Path, run_id: str) -> ArrayRecord | None:
    """The record of the array emitted for ``run_id`` under ``out``; None when there is none.
    A file that is not a version 1 record of this run id is an error that names it: the two
    paths it holds must be the ones ``write_plan`` uses, so a changed record cannot point a
    reader at another file, and its numbers must be ones the writer can write."""
    path = record_path(out, validate_run_id(run_id))
    if not path.is_file():
        return None
    damaged = SlurmError(
        f"{path} is not a {RECORD_FORMAT} version {RECORD_VERSION} record. If no job array of "
        "this run id is waiting or running, delete that file and emit the job again; "
        "otherwise use another --run-id."
    )
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise damaged from None
    node: Mapping[str, object] = cast(Mapping[str, object], raw) if isinstance(raw, dict) else {}
    script, task_map, time_limit = node.get("script"), node.get("task_map"), node.get("time_limit")
    tasks, limit, job_id = node.get("tasks"), node.get("limit"), node.get("job_id")
    made_from = _made_from(node.get("made_from"))
    stem = f"{SLURM_DIR}/{run_id}{ARRAY_SUFFIX}"
    if (
        (node.get("format"), node.get("format_version")) != (RECORD_FORMAT, RECORD_VERSION)
        or script != f"{stem}.sbatch"
        or task_map != f"{stem}.tasks.txt"
        or not isinstance(time_limit, str)
        or not isinstance(tasks, int)
        or not isinstance(limit, int)
        or isinstance(tasks, bool)
        or isinstance(limit, bool)
        or tasks < 1
        or not 1 <= limit <= ARRAY_LIMIT_MAX
        or not (job_id is None or isinstance(job_id, str))
        or (isinstance(job_id, str) and not (job_id.isascii() and job_id.isdigit()))
        or (made_from is None and "made_from" in node)
    ):
        raise damaged
    try:
        clock_seconds(time_limit)
    except SlurmError:
        raise damaged from None
    return ArrayRecord(
        f"{stem}.sbatch", f"{stem}.tasks.txt", tasks, limit, time_limit, job_id, made_from
    )


def _made_from(raw: object) -> dict[str, str] | None:
    """The record's ``made_from``: names to text; None for anything else."""
    if not isinstance(raw, dict):
        return None
    node = cast(Mapping[str, object], raw)  # JSON object keys are text
    texts = {key: value for key, value in node.items() if isinstance(value, str)}
    return texts if len(texts) == len(node) else None


def read_tasks(out: Path, record: ArrayRecord) -> tuple[ArrayTask, ...]:
    """The tasks of the record's task map, which must list as many as the record says."""
    path = out / record.task_map
    advice = (
        "once no task of this job array is waiting or running, delete the record beside it "
        "and emit the job again"
    )
    try:
        tasks = read_array_task_map(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SlurmError(f"the task map {path} cannot be read; {advice}") from None
    except SlurmError:
        raise SlurmError(f"the task map {path} is not what coperceive writes; {advice}") from None
    if len(tasks) != record.tasks:
        raise SlurmError(
            f"the task map {path} lists {len(tasks)} tasks, the record {record.tasks}; {advice}"
        )
    return tasks


def check_no_open_submission(out: Path, run_id: str) -> None:
    """Refuse to go on while the marker of a started submission is there: ``sbatch`` may
    have queued an array whose job id never reached the record."""
    marker = submitting_path(out, validate_run_id(run_id))
    if marker.exists():
        raise SlurmError(
            f"A submission of the job array of run id {run_id!r} was started and did not "
            f"finish: {marker} is still there, so a job may be queued whose id is not in the "
            "record. Look for it with squeue. If it is there, put its id in place of null in "
            f'{record_path(out, run_id)} ("job_id": "<id>") or cancel it with scancel; then '
            f"delete {marker}. If it is not there, delete {marker} and run the command again."
        )


def submitted_record(out: Path, run_id: str, plan: SlurmPlan) -> ArrayRecord | None:
    """The record of the array already submitted for exactly the plan's tasks (the same run
    ids and arguments in the same order); None when none was submitted.

    The script's text does not count: its ``--time`` and opening comment follow the newest
    run under ``--out``, so they move as soon as a cell has come home. A submitted array of
    other tasks is refused: each task reads the task map when it starts, so replacing the
    files would change what a waiting task runs.
    """
    check_no_open_submission(out, run_id)
    record = read_array_record(out, run_id)
    if record is None or record.job_id is None or plan.array is None:
        return None
    try:
        same = read_tasks(out, record) == plan.array.tasks and (out / record.script).is_file()
    except SlurmError:
        same = False
    if same:
        return record
    raise SlurmError(
        f"Job array {record.job_id} was submitted for run id {run_id!r}, and each of its "
        "tasks reads the task map when it starts, so its files are not replaced: the cells "
        f"planned now are not the tasks of {out / record.task_map}, or that file or the "
        f"script is missing or damaged. Use another --run-id, or delete "
        f"{record_path(out, run_id)} once that job has ended. Export the capsules of its runs "
        "first: they need that record."
    )


def submit_array(
    out: Path,
    run_id: str,
    plan: SlurmPlan,
    announce: Callable[[str], None],
    made_from: Mapping[str, str] | None = None,
) -> str:
    """``sbatch`` the written array once and put its job id in the record; returns the id.

    A marker file is written first and removed once the record holds the id. If the record
    cannot be completed after ``sbatch`` has answered, the marker stays and every later
    command for this run id stops at it (``check_no_open_submission``), so a queued array is
    neither forgotten nor submitted a second time. ``announce`` gets the id before the
    record is touched. ``made_from`` is kept in the record as it was written.
    """
    record = record_for(plan, run_id, made_from=made_from)
    marker = submitting_path(out, run_id)
    try:
        write_text_atomic(marker, MARKER_TEXT)
    except OSError as error:
        raise SlurmError(
            f"Nothing was submitted: {marker.parent} cannot be written ({error}). Free space "
            "or fix the folder, then run the command again."
        ) from None
    try:
        job_id = submit(out / record.script)
    except SlurmError:
        with contextlib.suppress(OSError):
            marker.unlink(missing_ok=True)
        raise
    announce(job_id)
    path = record_path(out, run_id)
    try:
        write_array_record(out, run_id, replace(record, job_id=job_id))
        marker.unlink()
    except OSError as error:
        raise SlurmError(
            f"Job array {job_id} was submitted, but its record {path} could not be completed "
            f"({error}), so robustness status cannot find it yet. Either cancel it with "
            f'scancel {job_id}, or make sure {path} has "job_id": "{job_id}" in place of '
            f"null; then delete {marker}. Until that file is gone this array is not written "
            "or submitted again."
        ) from None
    return job_id


# --- status -----------------------------------------------------------------------------


@dataclass(frozen=True)
class CellStatus:
    """One cell's task: the mapped state and the scheduler's own word (None: not listed)."""

    index: int
    run_id: str
    state: JobState
    reported: str | None


@dataclass(frozen=True)
class ArrayStatus:
    job_id: str
    cells: tuple[CellStatus, ...]
    unanswered: tuple[str, ...]

    def lines(self) -> tuple[str, ...]:
        cells = "1 cell" if len(self.cells) == 1 else f"{len(self.cells)} cells"
        out = [f"array job {self.job_id}: {cells}"]
        counts: dict[str, int] = {}
        for cell in self.cells:
            note = ""
            if cell.reported is None:
                note = " (the scheduler lists no such task)"
            elif cell.reported.lower() != cell.state.value:
                note = f" (the scheduler says {cell.reported})"
            out.append(f"cell {cell.index}: {cell.state.value} {cell.run_id}{note}")
            counts[cell.state.value] = counts.get(cell.state.value, 0) + 1
        names = [state.value for state in JobState if state.value in counts]
        out.append(", ".join(f"{name} {counts[name]}" for name in names))
        if "sacct" in self.unanswered:
            out.append(
                "sacct gave no answer: a task that has left the queue shows as unknown, "
                "whatever its result"
            )
        return tuple(out)


def run_scheduler(argv: Sequence[str], *, stdin: str | None = None) -> str:
    """Run one scheduler program on this machine as an argv list and return its output; a
    SchedulerError when it is missing, fails or does not answer in time."""
    program = argv[0]
    try:
        done = subprocess.run(  # noqa: S603 - argv list, no shell
            list(argv),
            shell=False,
            capture_output=True,
            text=True,
            check=True,
            input=stdin,
            timeout=SCHEDULER_TIMEOUT_S,
        )
    except FileNotFoundError:
        raise SchedulerError(f"{program} is not on PATH") from None
    except subprocess.CalledProcessError as exc:
        raise SchedulerError(f"{program} failed: {exc.stderr.strip() or exc}") from None
    except subprocess.TimeoutExpired:
        raise SchedulerError(f"{program} gave no answer in {SCHEDULER_TIMEOUT_S} s") from None
    return done.stdout


def array_status(
    out: Path, run_id: str, adapter: SlurmAdapter | None = None, *, job_id: str | None = None
) -> ArrayStatus:
    """Ask the scheduler for the state of every cell of the array recorded for ``run_id``.
    ``job_id`` is the array's job number when its record has none (submitted by hand).

    A cell's state is the scheduler's word for its task, mapped as ``experiment status`` maps
    a whole job's; a word outside that mapping, and no answer, is ``unknown``.
    """
    check_no_open_submission(out, run_id)
    record = read_array_record(out, run_id)
    if record is None:
        raise SlurmError(
            f"No job array is recorded for run id {run_id!r} under {out} (no "
            f"{record_path(out, run_id)}). Emit one with robustness sweep --slurm --slurm-array, "
            "or check --out and --run-id."
        )
    number = record.job_id or job_id
    if number is None:
        raise SlurmError(
            f"The job array of run id {run_id!r} under {out} was written but not submitted, so "
            "the scheduler has nothing to report. Submit it by running the same sweep command "
            "with --submit."
        )
    tasks = read_tasks(out, record)
    try:
        answer = (adapter or SlurmAdapter(run_scheduler)).array_task_states(number, len(tasks))
    except SchedulerError as error:
        raise SlurmError(str(error)) from None
    cells: list[CellStatus] = []
    for index, task in enumerate(tasks):
        state, reported = answer.states.get(index, (JobState.UNKNOWN, None))
        cells.append(CellStatus(index, task.run_id, state, reported))
    return ArrayStatus(number, tuple(cells), answer.unanswered)
