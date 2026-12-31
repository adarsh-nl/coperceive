# SPDX-License-Identifier: Apache-2.0
"""``coperceive repro export --capsule``: a capsule (repro card version 2) of a finished run.

A capsule is made from these files and nothing else: the run folder
(``<predictions>/<run_id>``: ``run.json``, and for each scene ``boxes.parquet``,
``metrics.json`` and ``matches.parquet``), the job spec that planning wrote beside the job
script (``<predictions>/.slurm/<run_id>.job.json``; for a run that was a task of a job array,
its line of ``<array run id>.array.jobs.jsonl``) with the scenes listing beside it, the
checkpoint file the run loaded, and what the version 1 exporter reads for the version 1
fields (the scenes folder's ``dataset.json`` and the small files of the run folder, such as
``environment.json``). The version 1 fields come from the version 1 exporter;
the ``experiment`` and ``run`` blocks are filled from ``run.json`` through an allow list, so
no field the format does not name is ever copied (``run.json`` also holds the compute
node's name and absolute paths). The finished document passes the card check and the leak
scan before anything is written, and the same files and the same coperceive always give
the same document (the capsule records the exporter's version and commit).

Files are fingerprinted by streaming them in chunks of 1 MiB, each with an upper bound on
its size. No scene file is opened: the scenes are fingerprinted by the listing of the files
the job staged, which planning wrote, never by their bytes.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from coperceive.code_state import recorded_code
from coperceive.errors import CoperceiveError
from coperceive.evaluation.evaluate import METRICS_FILE, read_metrics
from coperceive.evaluation.predictions import RunMeta, read_run_meta
from coperceive.evaluation.predictions import predictions_root as default_predictions_root
from coperceive.evaluation.report import LEGACY_LABEL, config_protocol_label
from coperceive.models.array_jobs import (
    ArrayCell,
    array_jobs_path,
    array_stem,
    read_array_cells,
    task_job,
)
from coperceive.models.codebase import FORGES, CodeError, clone_folder
from coperceive.repro.capsule import (
    OVERRIDES_OPTION,
    array_run_id,
    canonical_json,
    card_id,
    experiment_id,
    scene_ids_sha256,
)
from coperceive.repro.experiment import JobSpec
from coperceive.repro.export import ExportRequest, check_card, export_card
from coperceive.repro.schema import CAPSULE_VERSION, ReproError, fits
from coperceive.repro.summary import build_summary
from coperceive.robustness.array import read_array_record, record_path
from coperceive.robustness.spec import load_perturbation

#: The largest file each fingerprint reads. A larger file is refused, never read in part.
BOXES_LIMIT = 2 << 30
CHECKPOINT_LIMIT = 64 << 30
LISTING_LIMIT = 64 << 20
JOB_SPEC_LIMIT = 1 << 20
SLURM_FOLDER = ".slurm"
_CHUNK = 1 << 20
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_HEX32 = re.compile(r"[a-f0-9]{32}")
_HEX40 = re.compile(r"[a-f0-9]{40}")
_HEX64 = re.compile(r"[a-f0-9]{64}")
_JOB_ID = re.compile(r"[0-9]{1,18}")
_TIMINGS = ("staging_s", "conversion_s", "inference_s", "per_sample_s", "wall_s")
_STATUSES = ("complete", "partial", "failed")
#: How a manifest's bool option may be written (``coperceive.models.spec.check_options``).
_TRUE, _FALSE = ("true", "1", "yes", "on"), ("false", "0", "no", "off")
_NO_SPEC = (
    "A capsule needs the job spec that coperceive model run --slurm writes beside the job "
    "script. Pass --job-spec if it lies elsewhere. A run without one (a run on this machine, "
    "or one planned before job specs existed) can be exported as a version 1 card: leave "
    "out --capsule."
)
_NO_TASK_SPEC = (
    "A run of a job array takes its job spec only from the files its array was planned with. "
    "Run the cell again with this coperceive for a capsule that can be run again, or pass "
    "--allow-no-job-spec for one that describes the run without its job."
)


@dataclass(frozen=True)
class CapsuleRequest:
    """What ``repro export --capsule`` was given. ``job_spec`` defaults to the file beside
    the job script; ``checkpoint`` to the path the run recorded.

    With ``allow_no_job_spec``, a run that has no job spec at the default place (or, for a
    task of a job array, none that can be shown to be its own) gets a capsule whose ``job``
    is ``null`` (it describes the run and cannot be run again), and ``time_limit``, ``gpus``
    and ``memory`` record the scheduler request, as for a version 1 card. A job spec that is
    there is still used, and its request wins."""

    run_id: str
    scenes_root: Path
    predictions_root: Path | None = None
    job_spec: Path | None = None
    checkpoint: Path | None = None
    allow_no_job_spec: bool = False
    time_limit: str | None = None
    gpus: str | None = None
    memory: str | None = None


@dataclass(frozen=True)
class FileDigest:
    sha256: str
    md5: str
    size: int


def digest_file(path: Path, limit: int, what: str, remedy: str) -> FileDigest:
    """The sha256 and md5 of one regular file, read in chunks of 1 MiB.

    A missing file, a folder, or a file over ``limit`` bytes is a ``ReproError`` that says
    what was looked for and ``remedy``; nothing more than ``limit`` bytes is ever read.
    """
    if not path.exists():
        raise ReproError(f"{what} is not at {path}. {remedy}")
    if not path.is_file():
        raise ReproError(f"{what} at {path} is not a regular file. {remedy}")
    sha256 = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)
    size = 0
    try:
        with path.open("rb") as handle:
            if os.fstat(handle.fileno()).st_size > limit:
                raise ReproError(f"{what} at {path} is over {limit} bytes. {remedy}")
            while chunk := handle.read(_CHUNK):
                size += len(chunk)
                if size > limit:
                    raise ReproError(f"{what} at {path} grew past {limit} bytes. {remedy}")
                sha256.update(chunk)
                md5.update(chunk)
    except FileNotFoundError:
        raise ReproError(f"{what} is not at {path}. {remedy}") from None
    except OSError as error:
        raise ReproError(f"{what} at {path} cannot be read ({error.strerror}). {remedy}") from None
    return FileDigest(sha256=sha256.hexdigest(), md5=md5.hexdigest(), size=size)


def box_digests(run_dir: Path) -> list[dict[str, object]]:
    """``run.outputs.boxes``: for each scene folder of the run that has a ``boxes.parquet``,
    in name order, the file's sha256 and its row count (read from the file's footer).

    A scene with no detection has no boxes file and is left out. A scored scene whose
    ``metrics.json`` counts predictions but whose boxes file is gone is refused: the capsule
    would state scores for boxes it does not fingerprint."""
    import pyarrow.parquet as pq

    found: list[dict[str, object]] = []
    for child in sorted(run_dir.iterdir(), key=lambda path: path.name):
        path = child / "boxes.parquet"
        if not child.is_dir():
            continue
        if not path.is_file():
            _no_boxes(child, path)
            continue
        what = f"The boxes of scene {child.name}"
        digest = digest_file(path, BOXES_LIMIT, what, "Run the model again for that scene.")
        try:
            rows = pq.read_metadata(path).num_rows
        except Exception as error:  # pyarrow's error types are not in the stubs
            raise ReproError(f"{what} at {path} cannot be read as Parquet ({error}).") from None
        found.append({"scene_id": child.name, "sha256": digest.sha256, "rows": rows})
    return found


def _no_boxes(scene_dir: Path, path: Path) -> None:
    """Refuse a scene folder without a boxes file whose ``metrics.json`` counts predictions."""
    if not (scene_dir / METRICS_FILE).is_file():
        return
    try:
        outputs = read_metrics(scene_dir).get("outputs")
    except CoperceiveError as error:
        raise ReproError(f"{error}. Score the run again with coperceive eval run.") from None
    counted = 0
    for item in cast(list[object], outputs) if isinstance(outputs, list) else []:
        output = cast(dict[str, object], item) if isinstance(item, dict) else {}
        totals = output.get("totals")
        if isinstance(totals, dict):
            value = cast(dict[str, object], totals).get("predictions")
            counted += value if type(value) is int else 0
    if counted > 0:
        raise ReproError(
            f"The boxes of scene {scene_dir.name} are not at {path}, but its {METRICS_FILE} "
            f"counts {counted} predictions, so the capsule would state scores for boxes it "
            "cannot fingerprint. Copy the scene's boxes.parquet back into the run folder, or "
            "run the model again for that scene and score the run again."
        )


def export_capsule(request: CapsuleRequest) -> dict[str, object]:
    """The capsule of ``request``'s run. Raises ``ReproError`` before anything is written
    when an input is missing or the finished document fails the card check."""
    store = default_predictions_root(request.scenes_root, request.predictions_root)
    if store is None:
        raise ReproError(
            f"No predictions root under {request.scenes_root} (no predictions/<run>/run.json). "
            "Pass --predictions if the runs live elsewhere."
        )
    try:
        meta = read_run_meta(store, request.run_id)
    except CoperceiveError as error:
        raise ReproError(str(error)) from None
    run_dir = store / meta.run_id
    provenance = dict(meta.provenance or {})
    if not provenance:
        raise ReproError(
            f"run.json of {meta.run_id} has no provenance, so the run was not made by "
            "coperceive model run and has no job to describe. " + _NO_SPEC
        )
    job, folder, stem = _planned_job(request, store, meta.run_id, provenance)
    if job is None and provenance.get("repair") is not None:
        raise ReproError(
            f"Run {meta.run_id} was made with --repair (run.json provenance.repair), and only the "
            "job block of a capsule names a repair method. No job spec is taken for this run, so "
            "its capsule would describe another run. Leave out --allow-no-job-spec to see why; "
            "without a job spec, keep the run's run.json and repair.json files as its record."
        )
    scored = _scored_metrics(run_dir)
    unknown: list[str] = []
    checkpoint = _checkpoint(provenance, request.checkpoint, unknown)
    listing: str | None = None
    known: set[str] = set()
    if job is None:
        # No job recorded: the scheduler request is what the caller knows, and the scenes have
        # no listing of staged files to be fingerprinted by. Both nulls are listed as unknown.
        time_limit, gpus, memory = request.time_limit, request.gpus, request.memory
        unknown.extend(["job", "experiment.split.listing_sha256"])
    else:
        listing = _listing(folder, stem, "scenes.txt")
        _fill_bindings(job, checkpoint, listing, folder, stem)
        slurm = cast(dict[str, object], job["slurm"])
        time_limit = cast(str, slurm["time"])
        gpus = cast("str | None", slurm["gres"])
        memory = f"{slurm['mem_gb']}G"
        known = {"resources.time", "resources.memory"}
        if gpus is not None:
            known.add("resources.gpus")
    card = export_card(
        ExportRequest(
            run_id=meta.run_id,
            scenes_root=request.scenes_root,
            predictions_root=store,
            created_utc=_created(meta, provenance, scored),
            time_limit=time_limit,
            gpus=gpus,
            memory=memory,
        )
    )
    summary = build_summary(store, meta.run_id)
    fault = provenance.get("perturbation")
    fault = cast(dict[str, object], fault) if isinstance(fault, dict) else None
    scene_ids = cast("list[str] | None", cast(dict[str, object], card["split"])["scene_ids"])
    version_field = "experiment.model.plugin_version"
    experiment: dict[str, object] = {
        "dataset": {**cast(dict[str, object], card["dataset"]), "adapter": None},
        "split": {
            "name": cast(dict[str, object], card["split"])["name"],
            "scene_count": None if scene_ids is None else len(scene_ids),
            "scene_ids": scene_ids,
            "scene_ids_sha256": None if scene_ids is None else scene_ids_sha256(scene_ids),
            "listing_sha256": listing,
        },
        "model": {
            "plugin": provenance.get("plugin"),
            "plugin_version": _fitting(
                provenance.get("plugin_version"), "label", unknown, version_field
            ),
            "key": provenance.get("model"),
            "manifest_sha256": provenance.get("manifest_sha256"),
            "code": _model_code(provenance, unknown),
        },
        "checkpoint": checkpoint,
        "config": {"base_sha256": None, "overrides": _overrides(provenance)},
        "eval": _eval(scored),
        "fault": fault,
        "seeds": {"fault": _seed(fault), "model": None},
    }
    unknown.extend(
        [
            "experiment.dataset.adapter",
            "experiment.config.base_sha256",
            "experiment.seeds.model",
        ]
    )
    experiment = {"id": experiment_id(experiment), **experiment}
    known |= {f"checkpoint.{key}" for key, value in checkpoint.items() if value is not None}
    previous = [
        item
        for item in cast(list[str], card["unknown"])
        if item not in known and item.split(".")[0] != "perturbation"
    ]
    capsule: dict[str, object] = {
        **card,
        "schema_version": CAPSULE_VERSION,
        "checkpoint": dict(checkpoint),
        "metrics": card["metrics"] if summary is None else _scores_without_scenes(),
        "perturbation": fault,
        "experiment": experiment,
        "run": _run(meta.run_id, provenance, box_digests(run_dir), unknown),
        "job": job,
        "results": {"summary": summary},
    }
    capsule["unknown"] = sorted({*previous, *unknown})
    capsule["id"] = card_id(capsule)
    problems = check_card(capsule)
    if problems:
        more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
        raise ReproError(
            f"The capsule was not written: {problems[0]}{more}. A capsule holds no path, host "
            "or account name and must agree with its run. Change the value named here in the "
            "run or in its job spec and export again, or leave out --capsule to export a "
            "version 1 card, which leaves such values out."
        )
    return capsule


@dataclass(frozen=True)
class ArrayTaskId:
    """The array's job number and the task's index, as the run recorded them."""

    job_id: str
    task_id: int


def array_task(provenance: Mapping[str, object]) -> ArrayTaskId | None:
    """The job array task the run says it was; ``None`` for any other run."""
    recorded = provenance.get("slurm_array")
    if not isinstance(recorded, dict):
        return None
    block = cast(dict[str, object], recorded)
    job_id, task_id = block.get("job_id"), block.get("task_id")
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id) or _count(task_id) is None:
        raise ReproError(
            "run.json records a job array (provenance.slurm_array) without its job number and "
            "task index, so the run cannot be matched to a task. Run the model again with this "
            "coperceive."
        )
    return ArrayTaskId(job_id, cast(int, task_id))


def planned_spec_path(store: Path, run_id: str, provenance: Mapping[str, object]) -> Path | None:
    """Where planning wrote the run's job spec: ``<run_id>.job.json``, or the file of the job
    array the run was a task of. ``None`` when that cannot be told: ``run.json`` does not say
    whether a job array made the run (an earlier coperceive wrote it, or no Slurm job did), and
    one beside the runs has a task of its id, so a ``<run_id>.job.json`` may describe another
    plan of the cell."""
    array_id = array_run_id(run_id)
    if array_task(provenance) is not None:
        # An id that is no cell's has no array file; the path then names one that is not there.
        return array_jobs_path(store, array_id or run_id)
    if "slurm_array" not in provenance and array_id is not None:
        task_map = store / SLURM_FOLDER / f"{array_stem(array_id)}.tasks.txt"
        try:
            if f"\t{run_id}\t" in task_map.read_text(encoding="utf-8"):
                return None
        except (OSError, ValueError):
            pass
    return store / SLURM_FOLDER / f"{run_id}.job.json"


def _planned_job(
    request: CapsuleRequest, store: Path, run_id: str, provenance: Mapping[str, object]
) -> tuple[dict[str, object] | None, Path, str]:
    """The run's ``job`` block (``None``: the capsule only describes the run), with the folder
    and the first part of the name of the listings beside the job spec."""
    task = array_task(provenance)
    given, folder = request.job_spec, store / SLURM_FOLDER
    describe = request.allow_no_job_spec and given is None
    path = planned_spec_path(store, run_id, provenance)
    if path is None:
        if describe:
            return None, folder, run_id
        raise ReproError(
            f"The run.json of {run_id} does not say whether a job array made the run (an earlier "
            "coperceive wrote it, or it ran outside Slurm), and a job array planned beside it "
            "has a task of the same id. So it cannot be told whether the array or a job of its "
            f"own made the run, and no job spec is taken for it. {_no_task_spec(provenance)}"
        )
    if task is not None and given is None:
        try:
            job, stem = _array_job(store, run_id, task, provenance)
        except ReproError:
            if describe:
                return None, folder, run_id
            raise
        return job, folder, stem
    if describe and not path.exists():
        return None, folder, run_id
    spec = given or path
    job = _job(spec, run_id, provenance)
    array = cast("dict[str, object] | None", job.get("array"))
    planned = None if array is None else (array["job_id"], array["task_index"])
    if planned != (None if task is None else (task.job_id, task.task_id)):
        ran = (
            "by a job of its own"
            if task is None
            else f"as task {task.task_id} of job array {task.job_id}"
        )
        raise ReproError(
            f"The job spec at {spec} is not that of the job that made run {run_id}: the run was "
            f"made {ran}. {_NO_SPEC if task is None else _no_task_spec(provenance)}"
        )
    return job, spec.parent, run_id if array is None else array_stem(str(array["run_id"]))


def check_submitted_as(store: Path, array_id: str, job_id: str) -> None:
    """Refuse the files of the array ``array_id`` unless its record says that they were
    submitted as job array ``job_id``. Only that number ties them to a run: planning the array
    again replaces them all together, and a grid's cells keep their run ids then, also when
    the new plan gives the model other options."""
    record, path = read_array_record(store, array_id), record_path(store, array_id)
    if record is None:
        raise ReproError(
            f"There is no {path}, the record of the job array that the files beside it were "
            "submitted as: it was deleted or not copied along. So nothing says that they are "
            f"the files of job array {job_id}, which made the run. If you have a copy of the "
            "record, put it back."
        )
    if record.job_id is None:
        raise ReproError(
            f"{path} holds no job number, so nothing says that the files beside it are the ones "
            f"job array {job_id} ran. If you submitted that script by hand and have not planned "
            "the array again since, put the number sbatch printed in place of null in the "
            f'record ("job_id": "{job_id}").'
        )
    if record.job_id != job_id:
        raise ReproError(
            f"The files of the array {array_id} beside the run are those of job array "
            f"{record.job_id}, and the run was made by job array {job_id}: the array was "
            "planned again since."
        )


def submitted_cells(store: Path, array_id: str, job_id: str) -> tuple[ArrayCell, ...]:
    """The cells of the job array ``job_id`` as it was planned (``check_submitted_as``)."""
    check_submitted_as(store, array_id, job_id)
    return read_array_cells(store, array_id)


def own_task_job(
    cells: Sequence[ArrayCell], run_id: str, task: ArrayTaskId, provenance: Mapping[str, object]
) -> dict[str, object]:
    """The job spec of the run ``run_id``, which was ``task`` of the array of ``cells``.
    Another cell at that index, a cell without a job spec and a job spec that plans something
    else than ``run.json`` records are refused."""
    cell = cells[task.task_id] if task.task_id < len(cells) else None
    if cell is None or cell.run_id != run_id:
        raise ReproError(
            f"Task {task.task_id} of the array beside the run is not {run_id}: the files "
            "describe another array."
        )
    job = task_job(cell, task.job_id)
    if job is None:
        raise ReproError(f"Planning found no job spec for run {run_id} ({cell.note}).")
    return _matched(job, f"The job spec of task {task.task_id}", run_id, provenance)


def _array_job(
    store: Path, run_id: str, task: ArrayTaskId, provenance: Mapping[str, object]
) -> tuple[dict[str, object], str]:
    """The job spec of the array task ``task`` from the files its array was planned with, and
    the first part of those files' names."""
    array_id = array_run_id(run_id)
    if array_id is None:
        raise ReproError(
            f"Run {run_id} was a task of job array {task.job_id}, but its id is not a cell's of "
            "a sweep or a grid, so coperceive did not plan that array and has no job spec for "
            f"it. {_no_task_spec(provenance)}"
        )
    try:
        cells = submitted_cells(store, array_id, task.job_id)
        return own_task_job(cells, run_id, task, provenance), array_stem(array_id)
    except CoperceiveError as error:
        raise ReproError(f"{error} {_no_task_spec(provenance)}") from None


def _job(path: Path, run_id: str, provenance: Mapping[str, object]) -> dict[str, object]:
    """The job spec at ``path`` as the ``job`` block, after the schema and the checks that
    tie it to the run."""
    if not path.is_file():
        raise ReproError(f"No job spec for run {run_id} at {path}. {_NO_SPEC}")
    if path.stat().st_size > JOB_SPEC_LIMIT:
        raise ReproError(f"The job spec at {path} is over {JOB_SPEC_LIMIT} bytes. {_NO_SPEC}")
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
        job = JobSpec.from_json(loaded).to_json()
    except (OSError, ValueError, ReproError) as error:
        raise ReproError(
            f"The job spec at {path} cannot be used ({error}). Plan the job again with "
            "coperceive model run --slurm instead of editing the file."
        ) from None
    return _matched(job, f"The job spec at {path}", run_id, provenance)


def _matched(
    job: dict[str, object], what: str, run_id: str, provenance: Mapping[str, object]
) -> dict[str, object]:
    """``job`` when it plans the run's own model, plugin manifest and repair method and, for a
    task of a job array, everything else ``run.json`` records of the plan; refused otherwise."""
    if job["model"] != provenance.get("model"):
        raise ReproError(
            f"{what} plans model {job['model']}, but run {run_id} ran "
            f"{provenance.get('model')}: it belongs to another plan. Pass --job-spec with the "
            "job spec of this run."
        )
    bindings = cast(list[dict[str, object]], job["bindings"])
    manifest = next((item for item in bindings if item["name"] == "manifest"), None)
    recorded = provenance.get("manifest_sha256")
    if manifest is not None and manifest["sha256"] not in (None, recorded):
        raise ReproError(
            f"The plugin manifest changed between planning and the run. {what} hashed it as "
            f"{manifest['sha256']}, run.json as {recorded}. A rerun of that job "
            "would not run what this run ran, so it is not used."
        )
    planned, recorded = _planned_repair(job), provenance.get("repair")
    if canonical_json(planned) != canonical_json(recorded):
        raise ReproError(
            f"{what} plans {_repair_text(planned)}, but run.json of {run_id} records "
            f"{_repair_text(recorded)}, so a rerun of that job would not run what this run ran. "
            "It belongs to another plan, or the method's package changed between planning and "
            "the run. Pass --job-spec with the job spec of this run."
        )
    difference = _recorded_difference(job, provenance) if job.get("array") is not None else None
    if difference is not None:
        raise ReproError(
            f"{what} is not that of run {run_id}: {difference}. It belongs to another plan of "
            "the array."
        )
    return job


def _no_task_spec(provenance: Mapping[str, object]) -> str:
    """What to do about a task whose job spec is not taken. A run with a repair gets no capsule
    without one, so the flag that allows that is not offered for it."""
    if provenance.get("repair") is None:
        return _NO_TASK_SPEC
    return (
        "A run of a job array takes its job spec only from the files its array was planned with, "
        "and a run made with --repair gets no capsule without one. Run the cell again with this "
        "coperceive for a capsule; without one, keep the run's run.json and repair.json files."
    )


def _planned_repair(job: Mapping[str, object]) -> dict[str, object] | None:
    """The job's repair as ``run.json`` would record it; ``None`` for a job without one."""
    if job.get("repair") is None:
        return None
    repair = cast(dict[str, object], job["repair"])
    rows = cast(list[dict[str, object]], repair["options"])
    options = {str(row["name"]): row["value"] for row in rows}
    return {"name": repair["name"], "version": repair["version"], "options": options}


def _repair_text(record: object) -> str:
    if not isinstance(record, dict):
        return "no repair"
    block = cast(dict[str, object], record)
    options = block.get("options")
    rows = cast(dict[str, object], options) if isinstance(options, dict) else {}
    values = ", ".join(f"{name}={rows[name]}" for name in sorted(rows)) or "no options"
    return f"the repair {block.get('name')} version {block.get('version')} ({values})"


def _recorded_difference(job: Mapping[str, object], provenance: Mapping[str, object]) -> str | None:
    """The first thing ``run.json`` records otherwise than ``job`` plans it: an option given as
    text, the fault spec, the agents or the scenes. An option only the run has is not seen: it
    can be a default of the manifest, which a job spec does not repeat."""
    options = provenance.get("options")
    ran = cast(dict[str, object], options) if isinstance(options, dict) else {}
    rows = cast(list[dict[str, object]], job["options"])
    planned = {OVERRIDES_OPTION: "", **{str(row["name"]): row["value"] for row in rows}}
    for name, value in planned.items():
        recorded = ran.get(name, "" if name == OVERRIDES_OPTION else None)
        if isinstance(value, str) and not _same_option(value, recorded):
            return f"it plans option {name} as {value!r}, and the run had {recorded!r}"
    text = job["perturbation"]
    fault = None if text is None else load_perturbation(str(text)).to_json()
    if canonical_json(fault) != canonical_json(provenance.get("perturbation")):
        return f"it plans the fault spec {text}, and the run recorded another one"
    agents = cast("list[str] | None", job["agents"])
    wanted = None if agents is None else sorted(set(agents))
    if "agents" in provenance and provenance["agents"] != wanted:
        return f"it plans the agents {wanted}, and the run had {provenance['agents']}"
    scenes, completed = job["scene_ids"], provenance.get("completed_scenes")
    if isinstance(scenes, list) and isinstance(completed, list):
        other = set(cast(list[str], completed)) ^ set(cast(list[str], scenes))
        if provenance.get("status") != "complete":  # it may have stopped before some scenes
            other -= set(cast(list[str], scenes))
        if other:
            return f"scene {min(other)} is in only one of the plan and the run"
    return None


def _same_option(text: str, recorded: object) -> bool:
    """Whether the option text of a plan is the typed value ``run.json`` records for it."""
    if isinstance(recorded, bool):
        return text.strip().lower() in (_TRUE if recorded else _FALSE)
    if isinstance(recorded, (int, float)):
        try:
            return float(text) == recorded
        except ValueError:
            return False
    return text == recorded


def _checkpoint(
    provenance: Mapping[str, object], override: Path | None, unknown: list[str]
) -> dict[str, object]:
    """The checkpoint block, from the bytes of the file the run loaded. The md5 and the size
    the run recorded must be the file's, which shows the hashed bytes are the ones it loaded."""
    record = provenance.get("checkpoint")
    if not isinstance(record, dict):
        if override is not None:
            raise ReproError(
                "run.json records no checkpoint for this run, so --checkpoint has nothing to "
                "be compared with. Leave it out."
            )
        unknown.extend(f"checkpoint.{key}" for key in ("file_name", "sha256", "md5"))
        return {"file_name": None, "sha256": None, "md5": None, "size_bytes": None}
    recorded = cast(dict[str, object], record)
    md5, size, where = recorded.get("md5"), recorded.get("size"), recorded.get("path")
    if not isinstance(md5, str) or not _HEX32.fullmatch(md5) or not isinstance(where, str):
        raise ReproError(
            "run.json records the checkpoint without a path and an md5, so its bytes cannot be "
            "shown to be the ones the run loaded. Run the model again with this coperceive."
        )
    remedy = (
        "Pass --checkpoint with a copy of the file the run loaded (its md5 is "
        f"{md5}). A job on a cluster loads its copy in the job's scratch folder, which is gone "
        "after the job, so pass the file the job copied there."
    )
    path = override or Path(where)
    digest = digest_file(path, CHECKPOINT_LIMIT, "The checkpoint the run loaded", remedy)
    if digest.md5 != md5 or (type(size) is int and size != digest.size):
        raise ReproError(
            f"The checkpoint at {path} has md5 {digest.md5} and {digest.size} bytes, but the run "
            f"recorded md5 {md5} and {size} bytes: it is not the file the run loaded. {remedy}"
        )
    name = Path(where).name
    if not fits(name, "name"):
        name = None
        unknown.append("checkpoint.file_name")
    return {"file_name": name, "sha256": digest.sha256, "md5": md5, "size_bytes": digest.size}


def _listing(folder: Path, stem: str, suffix: str) -> str:
    """The sha256 of the listing of staged files that planning wrote beside the job script."""
    path = folder / f"{stem}.{suffix}"
    remedy = (
        "It is written beside the job script together with the job spec; copy the two "
        "together and export again."
    )
    what = "The listing of the files the job staged"
    return digest_file(path, LISTING_LIMIT, what, remedy).sha256


def _fill_bindings(
    job: dict[str, object],
    checkpoint: Mapping[str, object],
    listing: str,
    folder: Path,
    stem: str,
) -> None:
    """Planning leaves the hash of the large inputs out. The capsule fills it from the run:
    the scenes (and the raw files) by their listing, the staged checkpoint by its bytes."""
    bindings = cast(list[dict[str, object]], job["bindings"])
    named = {str(item["name"]): item for item in bindings}
    if "scenes" in named:
        named["scenes"]["sha256"] = listing
    if "raw" in named and (folder / f"{stem}.raw.txt").is_file():
        named["raw"]["sha256"] = _listing(folder, stem, "raw.txt")
    staged = [
        item
        for item in bindings
        if str(item["name"]).startswith("option-")
        and item["kind"] == "file"
        and item["file_name"] is not None
        and item["file_name"] == checkpoint["file_name"]
    ]
    if len(staged) == 1:
        staged[0]["sha256"] = checkpoint["sha256"]


def _scored_metrics(run_dir: Path) -> list[dict[str, object]]:
    """The ``metrics.json`` of every scored scene of the run, in scene name order."""
    found: list[dict[str, object]] = []
    for child in sorted(run_dir.iterdir(), key=lambda path: path.name):
        if (child / METRICS_FILE).is_file():
            try:
                found.append(read_metrics(child))
            except CoperceiveError as error:
                remedy = "Score the run again with coperceive eval run."
                raise ReproError(f"{error}. {remedy}") from None
    return found


def _created(
    meta: RunMeta, provenance: Mapping[str, object], scored: list[dict[str, object]]
) -> str:
    """When the newest input of the capsule was written: the latest of the run's own times
    and the scenes' scoring times. Two exports of one run therefore give the same file."""
    times = [meta.created_utc, provenance.get("ended_utc")]
    times.extend(metrics.get("created_utc") for metrics in scored)
    written = [item for item in times if isinstance(item, str) and _UTC.fullmatch(item)]
    if not written:
        raise ReproError(
            "Neither run.json nor a metrics.json of the run records when it was written "
            "(as 2026-01-02T03:04:05Z), so the capsule has no time of its own. Run the model "
            "again with this coperceive."
        )
    return max(written)


def _eval(scored: list[dict[str, object]]) -> dict[str, object]:
    """``experiment.eval``: the preset, the protocol and the config hash the scenes record."""
    if not scored:
        return {"preset": None, "protocol": None, "config_sha256": None}
    presets = {canonical_json(metrics.get("preset")) for metrics in scored}
    configs = {canonical_json(metrics.get("config")) for metrics in scored}
    if len(presets) > 1 or len(configs) > 1:
        raise ReproError(
            "The scenes of the run were not all scored with one evaluation config and preset, "
            "so the run is not one experiment. Score the run again over every scene with "
            "coperceive eval run."
        )
    preset = scored[0].get("preset")
    config = scored[0].get("config")
    mapping = cast(dict[str, object], config) if isinstance(config, dict) else None
    return {
        "preset": preset if isinstance(preset, dict) else None,
        "protocol": "legacy" if config_protocol_label(mapping) == LEGACY_LABEL else "default",
        "config_sha256": hashlib.sha256(configs.pop().encode("utf-8")).hexdigest(),
    }


def _model_code(provenance: Mapping[str, object], unknown: list[str]) -> dict[str, object] | None:
    """The registered codebase the run imported, from its clone folder's name, when that is the
    commit the worker checked and imported (``code_commit``); listed as unknown otherwise. The
    folder itself never reaches the capsule. ``None`` for a run without a clone folder."""
    recorded = provenance.get("options")
    options = cast(dict[str, object], recorded) if isinstance(recorded, dict) else {}
    folder = options.get("code_dir")
    if not isinstance(folder, str) or not folder:
        return None
    try:
        host, owner, name, commit = clone_folder(folder)
        if provenance.get("code_commit") != commit:
            raise CodeError("the worker did not report this commit")
    except CodeError:
        unknown.append("experiment.model.code")
        return None
    code: dict[str, object] = {"forge": FORGES[host], "owner": owner, "name": name}
    code["commit"] = commit
    # Without the option the run took the plugin's default package, which only the plugin
    # knows: the format leaves the key out then.
    package = options.get("code_package")
    return {**code, "package": package} if package else code


def _overrides(provenance: Mapping[str, object]) -> list[object]:
    """The run's config overrides, from the one option value that carried them to the model
    (canonical JSON of ``{path, value}`` rows, spec §Config overrides); none without it."""
    options = provenance.get("options")
    text: object = None
    if isinstance(options, dict):
        text = cast(dict[str, object], options).get(OVERRIDES_OPTION)
    if not isinstance(text, str) or not text:
        return []
    try:
        rows: object = json.loads(text)
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        raise ReproError(
            f"run.json's provenance.options.{OVERRIDES_OPTION} is not a list of config "
            "overrides, so the capsule cannot say what the run changed. Export a run that "
            "coperceive model run wrote."
        )
    return cast(list[object], rows)


def _seed(fault: Mapping[str, object] | None) -> int | None:
    seed = None if fault is None else fault.get("seed")
    return seed if type(seed) is int else None


def _scores_without_scenes() -> dict[str, object]:
    """``metrics`` of a capsule with a summary: the per-scene files are left out."""
    return {"source": "coperceive eval run", "authoritative": True}


def _run(
    run_id: str,
    provenance: Mapping[str, object],
    boxes: list[dict[str, object]],
    unknown: list[str],
) -> dict[str, object]:
    """The ``run`` block, field by field from ``run.json``. A value that does not fit its
    field is left out as ``null`` and listed in ``unknown``; nothing else is copied."""
    status = provenance.get("status")
    if status not in _STATUSES:
        raise ReproError(
            f"run.json records the status {status!r}, not one of {', '.join(_STATUSES)}. Run "
            "the model again with this coperceive."
        )
    job_id = provenance.get("slurm_job_id")
    job_id = job_id if isinstance(job_id, str) and _JOB_ID.fullmatch(job_id) else None
    task = array_task(provenance)
    timings = provenance.get("timings")
    timings = cast(dict[str, object], timings) if isinstance(timings, dict) else {}
    completed = provenance.get("completed_scenes")
    commit = provenance.get("git_commit")
    coperceive = recorded_code(provenance)
    unknown.extend(coperceive.unknown())
    return {
        "run_id": run_id,
        "status": status,
        "started_utc": _fitting(provenance.get("started_utc"), "utc", unknown, "run.started_utc"),
        "ended_utc": _fitting(provenance.get("ended_utc"), "utc", unknown, "run.ended_utc"),
        "scheduler": {
            "kind": "local" if job_id is None else "slurm",
            "job_id": job_id,
            "array_task_id": None if task is None else task.task_id,
        },
        "hardware": {"gpu": _fitting(provenance.get("gpu"), "label", unknown, "run.hardware.gpu")},
        "code": {
            **coperceive.run_code(),
            "plugin_commit": commit
            if isinstance(commit, str) and _HEX40.fullmatch(commit)
            else None,
        },
        "counts": {
            "scenes": len(cast(list[object], completed)) if isinstance(completed, list) else None,
            "frames_run": _count(provenance.get("frames_run")),
            "cache_hits": _count(provenance.get("cache_hits")),
            "boxes_written": _count(provenance.get("boxes_written")),
        },
        "timings": {name: _seconds(timings.get(name)) for name in _TIMINGS},
        "outputs": {"boxes": boxes},
        "eval_noise": _fitting(provenance.get("eval_noise"), "label", unknown, "run.eval_noise"),
        "trained_with_noise": _noise_rows(provenance, unknown),
        # The model the plugin says it loaded from the checkpoint: a model key is only a
        # label, so this is where a run under the wrong key shows.
        "loaded_model": _fitting(
            provenance.get("loaded_model"), "label", unknown, "run.loaded_model"
        ),
    }


def _noise_rows(provenance: Mapping[str, object], unknown: list[str]) -> list[object] | None:
    """``trained_with_noise`` as ``{name, value}`` rows, in the order the plugin reported."""
    if "trained_with_noise" not in provenance:
        unknown.append("run.trained_with_noise")
        return None
    reported = provenance["trained_with_noise"]
    if reported is None:
        return None
    pairs = cast(dict[object, object], reported).items() if isinstance(reported, dict) else ()
    rows = [{"name": key, "value": value} for key, value in pairs]
    if not isinstance(reported, dict) or not all(fits(row, "row") for row in rows):
        unknown.append("run.trained_with_noise")
        return None
    return cast(list[object], rows)


def _fitting(value: object, kind: str, unknown: list[str], field: str) -> object:
    """``value`` when it is text that fits the format's rule ``kind``, else ``None``, listed in
    ``unknown`` under ``field``. ``utc`` is the time format of the card."""
    if kind == "utc":
        fitting = isinstance(value, str) and _UTC.fullmatch(value) is not None
    else:
        fitting = isinstance(value, str) and fits(value, kind)
    if fitting:
        return value
    unknown.append(field)
    return None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _seconds(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None
