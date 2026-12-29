# SPDX-License-Identifier: Apache-2.0
"""The job specs of a job array's tasks: ``<run-id>.array.jobs.jsonl`` beside its script.

A run that was one task of a job array has no script of its own, so its capsule cannot take
the ``job`` block from ``<run_id>.job.json``. Planning the array already plans every cell as
its own job (to refuse what a cell cannot do and to find the slowest ``--time``), so each
cell's job spec exists before anything is written. This file keeps them, one line per task,
with what an array task differs in: the array's time limit, no script hash (no script of that
one run was written) and an ``array`` block that names the array, the task and the hash of
the array's script.

There is one file per array, however many cells it has. Its first line holds the sha256 of
the array's script and of its task map: a file that was written for other ones is refused,
never read. Text only: the job reads neither this file nor anything from it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from coperceive.repro.experiment import JobSpec
from coperceive.repro.schema import ReproError

if TYPE_CHECKING:
    from coperceive.models.slurm import ArrayJob

ARRAY_JOBS_SUFFIX = ".jobs.jsonl"
JOBS_FORMAT = "coperceive-array-jobs"
JOBS_VERSION = 1
#: The largest file that is read. One cell's job spec is a few kilobytes.
JOBS_LIMIT = 256 << 20
_FOLDER = ".slurm"  # coperceive.models.slurm.SLURM_DIR, which imports this module


@dataclass(frozen=True)
class ArrayCell:
    """One task as its array was planned: its run id and its job spec (the array's job number
    not filled in), or no job spec and the line that says why."""

    index: int
    run_id: str
    job: Mapping[str, object] | None
    note: str


def array_stem(array_run_id: str) -> str:
    """The first part of the names of an array's files."""
    return f"{array_run_id}.array"


def array_jobs_path(out: Path, array_run_id: str) -> Path:
    return out / _FOLDER / f"{array_stem(array_run_id)}{ARRAY_JOBS_SUFFIX}"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def array_jobs_text(array_run_id: str, array: ArrayJob, script: str, task_map: str) -> str:
    """The file's text for ``array``, whose plan carries one job spec (or the reason there is
    none) for each task, in task order."""
    script_sha256 = _sha256(script.encode("utf-8"))
    header = {
        "format": JOBS_FORMAT,
        "format_version": JOBS_VERSION,
        "run_id": array_run_id,
        "tasks": len(array.tasks),
        "script_sha256": script_sha256,
        "task_map_sha256": _sha256(task_map.encode("utf-8")),
    }
    lines: list[Mapping[str, object]] = [header]
    for index, (task, (text, note)) in enumerate(zip(array.tasks, array.job_specs, strict=True)):
        job: dict[str, object] | None = None
        if text is not None:
            job = cast(dict[str, object], json.loads(text))
            if array.time is not None:
                cast(dict[str, object], job["slurm"])["time"] = array.time
            job["script_sha256"] = None
            job["array"] = {
                "kind": array.kind,
                "run_id": array_run_id,
                "task_index": index,
                "tasks": len(array.tasks),
                "job_id": None,
                "script_sha256": script_sha256,
            }
        lines.append({"run_id": task.run_id, "job": job, "note": note})
    return "".join(json.dumps(line, sort_keys=True, allow_nan=False) + "\n" for line in lines)


def read_array_cells(out: Path, array_run_id: str) -> tuple[ArrayCell, ...]:
    """Every task's job spec, in task order. A ``ReproError`` says what is wrong when the
    file is missing, is not what planning writes, or was written for another script or task
    map than the ones beside it now."""
    path = array_jobs_path(out, array_run_id)
    stem = path.with_name(array_stem(array_run_id))
    if not path.is_file():
        raise ReproError(
            f"There is no {path}, the file that keeps the job spec of every task of a job array. "
            "An array written by an earlier coperceive has none, and one whose .slurm folder was "
            "not copied along has lost it."
        )
    if path.stat().st_size > JOBS_LIMIT:
        raise ReproError(f"{path} is over {JOBS_LIMIT} bytes, so it is not read.")
    damaged = ReproError(
        f"{path} is not what planning a job array writes: it was changed or cut short. Copy it "
        "again from the folder the array was planned in."
    )
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
        rows = [cast(object, json.loads(line)) for line in lines[:-1]]
    except (OSError, ValueError):
        raise damaged from None
    if lines[-1] != "" or not rows or not all(isinstance(row, dict) for row in rows):
        raise damaged
    header, *tasks = cast(list[dict[str, object]], rows)
    if (
        (header.get("format"), header.get("format_version")) != (JOBS_FORMAT, JOBS_VERSION)
        or header.get("run_id") != array_run_id
        or header.get("tasks") != len(tasks)
    ):
        raise damaged
    for suffix, key in ((".sbatch", "script_sha256"), (".tasks.txt", "task_map_sha256")):
        beside = stem.with_name(stem.name + suffix)
        try:
            same = _sha256(beside.read_bytes()) == header.get(key)
        except OSError:
            same = False
        if not same:
            raise ReproError(
                f"{path} was written for another {beside.name} than the one beside it (or that "
                "file is missing), so it cannot say what the array's tasks ran."
            )
    cells: list[ArrayCell] = []
    for index, row in enumerate(tasks):
        run_id, job, note = row.get("run_id"), row.get("job"), row.get("note")
        if not isinstance(run_id, str) or not isinstance(note, str):
            raise damaged
        if not (job is None or isinstance(job, dict)):
            raise damaged
        planned = cast("dict[str, object] | None", job)
        if planned is not None and not _is_task(planned, header, index, run_id):
            raise damaged
        cells.append(ArrayCell(index, run_id, planned, note))
    return tuple(cells)


def _is_task(
    job: Mapping[str, object], header: Mapping[str, object], index: int, run_id: str
) -> bool:
    """Whether ``job`` says it is task ``index`` of the array the first line describes."""
    array = job.get("array")
    block = cast(dict[str, object], array) if isinstance(array, dict) else {}
    wanted = {key: header.get(key) for key in ("run_id", "tasks", "script_sha256")}
    wanted |= {"task_index": index, "job_id": None, "kind": block.get("kind")}
    return block == wanted and job.get("run_id") == run_id


def task_job(cell: ArrayCell, job_id: str) -> dict[str, object] | None:
    """The ``job`` block of the run that was ``cell`` in the array submitted as ``job_id``;
    ``None`` when planning found no job spec for it."""
    if cell.job is None:
        return None
    array = cell.job.get("array")
    block = cast(dict[str, object], array) if isinstance(array, dict) else {}
    return JobSpec.from_json({**cell.job, "array": {**block, "job_id": job_id}}).to_json()


def jobs_lines(out: Path, array_run_id: str, array: ArrayJob) -> list[str]:
    """What the planning command prints about the file it wrote: how many tasks have a job
    spec and, for the first that has none, why."""
    notes = [note for text, note in array.job_specs if text is None]
    total = len(array.tasks)
    path = array_jobs_path(out, array_run_id)
    lines = [f"wrote {path}: job specs of {total - len(notes)} of {total} cells, for capsules"]
    return lines + notes[:1]
