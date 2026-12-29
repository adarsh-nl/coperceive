# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment fetch`` of a grid: the finished cells of its job array.

The grid's record ``<out>/<run-id>.grid.json`` names the cells, and the reader of
``grid-status`` gives the scheduler's state of each cell's task. A task copies its run home to
``<out>/<cell run id>/``; the small files of that folder go to ``<to>/<cell run id>/`` by the
rules of the fetch of one run, with the same three blocks beside them: ``run-record.json``,
``experiment.json`` and, when the exporter of a capsule would take the array's job spec for
the run, ``job.json``.

A cell is read and compared before any of its files is written. A file that is there and holds
something else is never written over: the cell is named and left as it is. Every file is moved
into place whole, so a fetch that was stopped can be run again and adds what is missing.
"""

from __future__ import annotations

import argparse
import filecmp
import os
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from coperceive.errors import CoperceiveError
from coperceive.hpc.scheduler import JobState
from coperceive.models.array_jobs import ArrayCell
from coperceive.models.experiment_commands import (
    EXPERIMENT_FILE,
    JOB_SPEC_FILE,
    RUN_RECORD_FILE,
    ExperimentError,
    fetch_warnings,
    json_text,
    run_provenance,
    run_record,
    small_files,
)
from coperceive.models.experiment_grid import GridRecordCell, grid_array_status, read_grid_cells
from coperceive.models.slurm import write_text_atomic
from coperceive.repro.capsule_export import ArrayTaskId, own_task_job, submitted_cells
from coperceive.repro.schema import ReproError
from coperceive.robustness.array import CellStatus

#: The file that holds a scene's predicted boxes, left out unless it is asked for.
BOXES_FILE = "boxes.parquet"
FETCHED, PRESENT, UNFINISHED, FAILED, PROBLEM = (
    "fetched",
    "already there",
    "not finished",
    "failed",
    "not fetched",
)


@dataclass(frozen=True)
class _Outcome:
    kind: str
    text: str
    warnings: tuple[str, ...] = ()
    left_out: tuple[str, ...] = ()
    predictions_left: bool = False


def fetch_grid(args: argparse.Namespace, out: Path, run_id: str) -> None:
    """Fetch every finished cell of the grid ``run_id`` and say what became of each. A cell
    that ended well and could not be fetched makes the command fail once all are done."""
    to = Path(args.to).expanduser()
    if to.resolve() == out.resolve():
        raise ExperimentError(
            f"--to is the grid's own out folder, {out}, where the cells already are. Choose "
            "another folder."
        )
    cells = {cell.run_id: cell for cell in read_grid_cells(out, run_id)}
    status = grid_array_status(out, run_id, args.job_id)
    planned: tuple[ArrayCell, ...] = ()
    no_specs = ""
    try:
        planned = submitted_cells(out, run_id, status.job_id)
    except CoperceiveError as error:
        no_specs = f"note: no {JOB_SPEC_FILE} is written for any cell. {error}"
    print(f"grid {run_id}: job array {status.job_id}, {len(cells)} cells")
    counts: dict[str, int] = {}
    left = False
    for state in status.cells:
        cell = cells[state.run_id]
        try:
            outcome = _fetch_cell(out, to, cell, state, status.job_id, planned, args.predictions)
        except (CoperceiveError, OSError) as error:
            outcome = _Outcome(PROBLEM, str(error))
        counts[outcome.kind] = counts.get(outcome.kind, 0) + 1
        left = left or outcome.predictions_left
        print(f"cell {state.index}: {outcome.kind}: {cell.run_id} ({cell.label}): {outcome.text}")
        for text in outcome.left_out:
            print(f"cell {state.index}: not copied: {text}")
        for warning in outcome.warnings:
            print(f"warning: cell {state.index}: {warning}", file=sys.stderr)
    order = (FETCHED, PRESENT, UNFINISHED, FAILED, PROBLEM)
    print(", ".join(f"{kind} {counts[kind]}" for kind in order if kind in counts))
    if left:
        print("note: the predicted boxes stay in the runs' folders; add --predictions to copy them")
    if no_specs:
        print(no_specs)
    if "sacct" in status.unanswered:
        print("note: sacct gave no answer, so a task that left the queue counts as not finished")
    if PROBLEM in counts:
        raise ExperimentError(
            f"{counts[PROBLEM]} of the {len(cells)} cells could not be fetched; each line above "
            "that says 'not fetched' has the reason. Nothing was written over. Fetch the grid "
            "again once the cause is gone: the cells that are home are kept as they are."
        )


def _fetch_cell(
    out: Path,
    to: Path,
    cell: GridRecordCell,
    state: CellStatus,
    job_id: str,
    planned: tuple[ArrayCell, ...],
    predictions: bool,
) -> _Outcome:
    source, target = out / cell.run_id, to / cell.run_id
    word = f" (the scheduler says {state.reported})" if state.reported else ""
    if state.state in (JobState.FAILED, JobState.CANCELLED):
        return _Outcome(
            FAILED,
            f"its task is {state.state.value}{word}, so nothing is copied; read the task's log, "
            f"and what it brought home, if anything, in {source}",
        )
    if state.state != JobState.COMPLETED:
        return _Outcome(UNFINISHED, f"its task is {state.state.value}{word}; fetch again later")
    if source.is_symlink():
        raise ExperimentError(f"{source} is a link, and fetch follows none.")
    if not source.is_dir():
        raise ExperimentError(
            f"its task completed, but {source} does not exist: nothing came home, or the "
            "folder was moved. Read the task's log."
        )
    provenance = run_provenance(source / "run.json", job_id)
    own_id = provenance.get("slurm_job_id")
    warnings: list[str] = []
    task: int | None = state.index
    if isinstance(own_id, str) and "slurm_array" not in provenance:
        task = None
        warnings.append(
            f"{source / 'run.json'} does not say whether the job array made this run: an "
            f"earlier coperceive wrote it. So {RUN_RECORD_FILE} names no task, and no "
            f"{JOB_SPEC_FILE} is written."
        )
    elif not isinstance(own_id, str) or provenance.get("slurm_array") != {
        "job_id": job_id,
        "task_id": state.index,
    }:
        raise ExperimentError(
            f"{source / 'run.json'} was not written by task {state.index} of job array "
            f"{job_id}: the cell was run again since. Fetch that run by hand."
        )
    record = run_record(cell.run_id, own_id, provenance, source, task)
    files, skipped = small_files(source)
    boxes = [name for name in files if name.name == BOXES_FILE]
    wanted: dict[PurePosixPath, Path | str] = {
        name: source / name for name in files if predictions or name not in boxes
    }
    wanted[PurePosixPath(RUN_RECORD_FILE)] = json_text(record.to_json())
    wanted[PurePosixPath(EXPERIMENT_FILE)] = json_text(cell.experiment)
    if planned and task is not None:
        try:
            job = own_task_job(planned, cell.run_id, ArrayTaskId(job_id, task), provenance)
            wanted[PurePosixPath(JOB_SPEC_FILE)] = json_text(job)
        except ReproError as error:
            warnings.append(f"no {JOB_SPEC_FILE} is written. {error}")
    if target.is_symlink():
        raise ExperimentError(f"{target} is a link, and fetch writes through none. Move it away.")
    missing = _missing(target, wanted)
    for name in missing:
        _place(target / name, wanted[name])
    warnings += fetch_warnings({"model_method": cell.method}, cell.experiment, provenance, record)
    kept = len(wanted) - len(missing)
    if not missing:
        text = f"{target} holds the same {kept} files"
    elif kept:
        text = f"{len(missing)} files added to the {kept} in {target}"
    else:
        text = f"{len(missing)} files to {target}"
    kind = FETCHED if missing else PRESENT
    left_out = tuple(f"{name} ({reason})" for name, reason in skipped)
    return _Outcome(kind, text, tuple(warnings), left_out, bool(boxes) and not predictions)


def _missing(target: Path, wanted: Mapping[PurePosixPath, Path | str]) -> list[PurePosixPath]:
    """The files of ``wanted`` that are not under ``target`` yet. A file that is there and
    differs, and a link anywhere on the way, refuse the whole cell."""
    missing: list[PurePosixPath] = []
    changed: list[str] = []
    for name, content in sorted(wanted.items()):
        place = target
        for part in name.parts:
            place = place / part
            if place.is_symlink():
                raise ExperimentError(
                    f"{place} is a link, and fetch writes through none. Move it away."
                )
        if not place.exists():
            missing.append(name)
        elif not place.is_file() or not _holds(place, content):
            changed.append(name.as_posix())
    if changed:
        more = f" and {len(changed) - 1} more" if len(changed) > 1 else ""
        raise ExperimentError(
            f"{target} holds another {changed[0]}{more} than the run, so nothing of this cell was "
            "written. Move that folder away, or fetch into another --to."
        )
    return missing


def _holds(place: Path, content: Path | str) -> bool:
    if isinstance(content, str):
        return place.read_bytes() == content.encode("utf-8")
    return filecmp.cmp(content, place, shallow=False)


def _place(place: Path, content: Path | str) -> None:
    """Write one file beside its place and move it there whole."""
    place.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        write_text_atomic(place, content)
        return
    temporary = place.with_name(f".{place.name}.{os.getpid()}.tmp")
    try:
        shutil.copyfile(content, temporary)
        os.replace(temporary, place)
    finally:
        temporary.unlink(missing_ok=True)


__all__ = ["BOXES_FILE", "fetch_grid"]
