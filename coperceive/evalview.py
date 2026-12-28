# SPDX-License-Identifier: Apache-2.0
"""Evaluation view data for the in-app viewer (``docs/spec/predictions.md`` §HTTP).

Five bodies. Three are the ones the page fetches for a scene — the runs of a scene, the
match rows at one sample and the per-sample series — built from ``run.json``,
``matches.parquet`` and ``metrics.json`` under a predictions root. The fourth is
the box comparison of two runs on a scene, built from their stored outcomes by
:mod:`coperceive.evaluation.box_comparison`, which the page's model comparison block
fetches once per scene and pair of runs. The fifth
is run-level: the failure groups and lists of ``coperceive eval failures --from-scores``.
This module does not import a web framework; ``coperceive.app.server`` maps
:class:`EvalViewError` to an HTTP status. Every directory goes through the confine check of
:func:`coperceive.evaluation.evaluate.scene_output_dir` after the ``run_id`` and
``scene_id`` pass the scene-id rule, and every file a reader opens is resolved
under it (:func:`coperceive.evaluation.evaluate.scene_file`). A ``run_id`` or
``scene_id`` that fails the rule is a 400; a run, a scene without predictions or a
scene that has not been evaluated is a 404, with one exception: the frame of a run that is
not evaluated for the scene gives the run's own boxes, each with the status ``unscored``
(:func:`unscored_row`), so that a detector's output can be looked at without a score.
Nothing here writes.

The match rows of one ``(run_id, scene_id)`` are kept in a small per-process
cache keyed by the ``mtime_ns`` of ``matches.parquet``, so scrubbing through a
scene reads the file once and a re-evaluation is picked up without a restart. The
pose disagreement and timing gap of a scene's frames do not depend on the run; they are
kept per scene directory, keyed by the modification time and size of the tables they
are measured on. A few box comparisons are kept too, keyed by the modification time and
size of every file their build reads (:func:`box_comparison`), because one build reads
every outcome record of the scene and is slow on a long scene.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from coperceive.adapters.paths import PathError, confine
from coperceive.errors import CoperceiveError
from coperceive.evaluation.box_comparison import build_box_comparison
from coperceive.evaluation.commands import FailuresRequest, failures_document
from coperceive.evaluation.contribution import dropped_agent
from coperceive.evaluation.evaluate import (
    MATCH_SCHEMA,
    MATCHES_FILE,
    METRICS_FILE,
    EvaluationError,
    box_columns,
    read_matches,
    read_metrics,
    scene_file,
    scene_output_dir,
    world_box,
)
from coperceive.evaluation.failure_groups import Measures, scene_measures
from coperceive.evaluation.geometry import WorldBox
from coperceive.evaluation.outcomes import OUTCOMES_FILE
from coperceive.evaluation.predictions import (
    BOXES_FILE,
    RUN_FILE,
    PredictionBox,
    PredictionError,
    SceneBoxes,
    check_run_id,
    check_scene_id,
    list_runs,
    read_run_meta,
    read_scene_boxes,
)
from coperceive.evaluation.report import preset_reference
from coperceive.model import Scene
from coperceive.se3 import SE3
from coperceive.store import read_scene
from coperceive.viewdata import box_lines, scene_directories

CACHE_LIMIT = 8
"""How many ``(run_id, scene_id)`` match tables stay in memory; the oldest goes first."""

UNSCORED_CACHE_BYTES = 256 * 1024**2
"""How many bytes of runs that are not evaluated stay in memory, in at most
:data:`CACHE_LIMIT` scenes; the oldest goes first. A larger scene is held alone."""

MEASURE_CACHE_LIMIT = 256
"""How many scenes' pose and timing measures stay in memory; the oldest goes first."""

COMPARISON_CACHE_LIMIT = 4
"""How many box comparisons stay in memory; the oldest goes first. A document holds every
box of a scene, so the limit is small."""

COMPARISON_FILES = (RUN_FILE, METRICS_FILE, OUTCOMES_FILE, MATCHES_FILE)
"""The files of each run a box comparison is built from (``run.json`` at the run's top)."""

MEASURE_TABLES = ("manifest.json", "poses.parquet", "annotations.parquet", "objects.parquet")
"""The files of a scene that its pose disagreement and timing gap are measured on."""

SERIES_KEYS = ("tp", "fp", "miss", "precision", "recall")
RUN_OUTPUT_KEYS = ("agent_id", "source", "totals", "ap", "cooperative")


UNSCORED = "unscored"
"""The status of a box that was compared with nothing: its run is not evaluated for the scene,
or it comes from a detector of a live session."""


class EvalViewError(CoperceiveError):
    """A view request that cannot be answered; ``status`` is the HTTP status it maps to."""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class _CacheEntry:
    path: Path
    rows: tuple[dict[str, object], ...]


_cache: dict[tuple[str, str, int], _CacheEntry] = {}
_unscored: dict[Path, tuple[tuple[int, int], SceneBoxes]] = {}
_unscored_lock = threading.Lock()
_measures: dict[Path, tuple[tuple[int, ...], Measures]] = {}
_measures_lock = threading.Lock()
_comparisons: dict[tuple[Path, str, str, str], tuple[tuple[object, ...], dict[str, object]]] = {}
_comparisons_lock = threading.Lock()


# --- bodies -----------------------------------------------------------------------


def runs_for_scene(root: Path, scene_id: str) -> dict[str, object]:
    """The ``/predictions`` body: every run with ``<scene_id>/boxes.parquet`` under ``root``.

    ``preset`` is the evaluation preset this scene's ``metrics.json`` records beside its
    config (``{"id", "sha256"}``), or ``None`` when the scene was scored without one, before
    presets existed, or not at all. It is read as ``eval compare`` reads it
    (:func:`coperceive.evaluation.report.preset_reference`), so the viewer's compare warning
    and ``eval compare``'s speak of the same presets.
    """
    _check(scene_id=scene_id)
    runs: list[dict[str, object]] = []
    for run_id in list_runs(root):
        try:
            directory = scene_output_dir(root, run_id, scene_id)
        except PredictionError:
            continue  # a run directory that resolves outside the root is not listed
        if not (directory / BOXES_FILE).is_file():
            continue
        meta = read_run_meta(root, run_id)
        evaluated = (directory / METRICS_FILE).is_file()
        config: object = None
        preset: dict[str, str] | None = None
        outputs: list[dict[str, object]] = []
        if evaluated:
            metrics = read_metrics(directory)
            config = metrics.get("config")
            reference = preset_reference(metrics.get("preset"))
            if reference is not None:
                preset = {"id": reference[0], "sha256": reference[1]}
            outputs = [
                {key: output.get(key) for key in RUN_OUTPUT_KEYS} for output in _outputs(metrics)
            ]
        runs.append(
            {
                "run_id": run_id,
                "run": meta.to_json(),
                "evaluated": evaluated,
                "config": config,
                "preset": preset,
                "outputs": outputs,
            }
        )
    return {"runs": runs}


def frame_rows(
    root: Path,
    run_id: str,
    scene_id: str,
    time_us: int,
    *,
    compare: str | None,
    scene: Callable[[], Scene] | None = None,
) -> dict[str, object]:
    """The ``/frame`` body: the ``matches.parquet`` rows of ``run_id`` at ``time_us``.

    A run that is not evaluated for the scene gives its boxes as they are, placed by the
    poses of ``scene`` and with no threshold (null); without ``scene``, or with ``compare``, it
    is a 404. Each row carries the §``matches.parquet`` columns plus ``center``, ``size_lwh``,
    ``pose`` and ``lines`` (the 24-vertex edge list the scene frame uses for boxes).
    ``compare`` names a second run whose rows are returned under ``"compare"``.
    """
    if scene is not None and compare is None:
        directory = _boxes_dir(root, run_id, scene_id)
        if not (directory / METRICS_FILE).is_file():
            return _unscored_frame(root, run_id, scene_id, directory, time_us, scene)
    body = _frame(root, run_id, scene_id, time_us)
    body["compare"] = _frame(root, compare, scene_id, time_us) if compare is not None else None
    return body


def series(root: Path, run_id: str, scene_id: str, *, compare: str | None) -> dict[str, object]:
    """The ``/series`` body: per output, the per-sample counts of ``metrics.json`` as lists."""
    body = _series(root, run_id, scene_id)
    body["compare"] = _series(root, compare, scene_id) if compare is not None else None
    return body


def box_comparison(root: Path, scene_id: str, run_id: str, compare: str) -> dict[str, object]:
    """The ``/box-comparison`` body: ``run_id`` (side ``a``) against ``compare`` (side ``b``).

    Both ids pass the name rule and both runs must have evaluated the scene (400 and 404,
    as for the frame rows) before the document is built from their stored outcomes. Two
    runs ``eval compare`` would refuse are refused with its sentence, as a 400.

    The document is kept (at most :data:`COMPARISON_CACHE_LIMIT` of them) and served again
    while every file its build reads is unchanged: both runs' ``run.json``, the scene's
    ``metrics.json``, ``outcomes.json`` and ``matches.parquet``, and which of each run's
    scene folders hold a ``metrics.json`` (the count of a run that stopped early). Every
    request checks the ids and resolves those files under the run's folder first, so a
    link that leaves it is refused as it is without the cache. The caller must not change
    the returned document.
    """
    directories = (_evaluated_dir(root, run_id, scene_id), _evaluated_dir(root, compare, scene_id))
    stamp = tuple(item for directory in directories for item in _comparison_stamp(directory))
    key = (root.resolve(), scene_id, run_id, compare)
    with _comparisons_lock:
        held = _comparisons.get(key)
    if held is not None and held[0] == stamp:
        return held[1]
    document = build_box_comparison(root, scene_id, run_id, compare)
    with _comparisons_lock:
        _comparisons.pop(key, None)
        while len(_comparisons) >= COMPARISON_CACHE_LIMIT:
            del _comparisons[next(iter(_comparisons))]
        _comparisons[key] = (stamp, document)
    return document


def run_failures(scenes_root: Path, root: Path, request: FailuresRequest) -> dict[str, object]:
    """The ``/api/predictions/{run_id}/failures`` body for the scenes under ``scenes_root``.

    ``failures`` is what ``coperceive eval failures --from-scores`` prints with the same
    flags, ``notes`` the ``note:`` and ``warning:`` lines it prints on standard error.
    ``against_without_agent`` names the one agent the ``against`` run leaves out, when its
    fault spec does only that and this run applied none: the list is then the frames where
    adding that agent made the run worse. Every run id named passes the name rule (400)
    and names a run with at least one evaluated scene under ``scenes_root`` (404) first.
    """
    others = (request.against, request.latency_run)
    for run_id in (request.run_id, *(item for item in others if item is not None)):
        _evaluated_run(scenes_root, root, run_id)
    notes: list[str] = []
    document = failures_document(
        scenes_root,
        root,
        replace(request, from_scores=True),
        say=notes.append,
        measure=cached_measures,
    )
    return {"failures": document, "notes": notes, "against_without_agent": _left_out(root, request)}


def cached_measures(scene_dir: Path) -> Measures:
    """:func:`~coperceive.evaluation.failure_groups.scene_measures` of one scene directory,
    read again only when one of its :data:`MEASURE_TABLES` has changed."""
    stamp = _tables_stamp(scene_dir)
    path = scene_dir.resolve()
    with _measures_lock:
        held = _measures.get(path)
    if held is not None and stamp and held[0] == stamp:
        return held[1]
    found = scene_measures(read_scene(scene_dir, points=False))
    if stamp:
        with _measures_lock:
            _measures.pop(path, None)
            while len(_measures) >= MEASURE_CACHE_LIMIT:
                del _measures[next(iter(_measures))]
            _measures[path] = (stamp, found)
    return found


# --- cache ------------------------------------------------------------------------


def clear_cache() -> None:
    """Forget every cached match table, scene measure and box comparison (tests, a server
    that changes root)."""
    _cache.clear()
    with _unscored_lock:
        _unscored.clear()
    with _measures_lock:
        _measures.clear()
    with _comparisons_lock:
        _comparisons.clear()


def comparison_keys() -> tuple[tuple[Path, str, str, str], ...]:
    """The ``(predictions root, scene_id, run a, run b)`` box comparisons cached, oldest first."""
    with _comparisons_lock:
        return tuple(_comparisons)


def cache_keys() -> tuple[tuple[str, str, int], ...]:
    """The ``(run_id, scene_id, mtime_ns)`` keys currently cached, oldest first."""
    return tuple(_cache)


def _match_rows(run_id: str, scene_id: str, directory: Path) -> tuple[dict[str, object], ...]:
    path = scene_file(directory, MATCHES_FILE)
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError as error:
        raise EvalViewError(
            f"run {run_id!r} has no {MATCHES_FILE} for scene {scene_id!r}: "
            f"run `coperceive eval run {run_id}`",
            status=404,
        ) from error
    key = (run_id, scene_id, mtime_ns)
    entry = _cache.get(key)
    if entry is not None and entry.path == path:
        return entry.rows
    rows = tuple(
        cast(dict[str, object], dict(item)) for item in read_matches(directory).to_pylist()
    )
    for stale in [k for k in _cache if k[:2] == key[:2]]:
        del _cache[stale]
    while len(_cache) >= CACHE_LIMIT:
        del _cache[next(iter(_cache))]
    _cache[key] = _CacheEntry(path=path, rows=rows)
    return rows


# --- helpers ----------------------------------------------------------------------


def _check(*, run_id: str | None = None, scene_id: str | None = None) -> None:
    try:
        if run_id is not None:
            check_run_id(run_id)
        if scene_id is not None:
            check_scene_id(scene_id)
    except PredictionError as error:
        raise EvalViewError(str(error), status=400) from error


def _boxes_dir(root: Path, run_id: str, scene_id: str) -> Path:
    """``<root>/<run_id>/<scene_id>`` when the run exists and has boxes for the scene."""
    _check(run_id=run_id, scene_id=scene_id)
    try:
        directory = scene_output_dir(root, run_id, scene_id)
    except PredictionError as error:
        raise EvalViewError(str(error), status=400) from error
    if not (root / run_id / RUN_FILE).is_file():
        raise EvalViewError(f"no run {run_id!r} under the predictions root", status=404)
    if not (directory / BOXES_FILE).is_file():
        raise EvalViewError(f"run {run_id!r} has no predictions for scene {scene_id!r}", status=404)
    return directory


def _evaluated_dir(root: Path, run_id: str, scene_id: str) -> Path:
    """The folder of :func:`_boxes_dir` when the run is evaluated for the scene too."""
    directory = _boxes_dir(root, run_id, scene_id)
    if not (directory / METRICS_FILE).is_file():
        raise EvalViewError(
            f"run {run_id!r} is not evaluated for scene {scene_id!r}: "
            f"run `coperceive eval run {run_id}`",
            status=404,
        )
    return directory


def _evaluated_run(scenes_root: Path, root: Path, run_id: str) -> None:
    """Refuse a run id that fails the name rule (400), and a run that is missing or has no
    evaluated scene under ``scenes_root`` (404)."""
    _check(run_id=run_id)
    try:
        confine(root, run_id)
    except PathError as error:
        raise EvalViewError(str(error), status=400) from error
    if not (root / run_id / RUN_FILE).is_file():
        raise EvalViewError(f"no run {run_id!r} under the predictions root", status=404)
    for scene_dir in scene_directories(scenes_root):
        if (scene_output_dir(root, run_id, scene_dir.name) / METRICS_FILE).is_file():
            return
    raise EvalViewError(
        f"run {run_id!r} has no evaluated scene in this library: run `coperceive eval run "
        f"{run_id}` for its scenes",
        status=404,
    )


def _left_out(root: Path, request: FailuresRequest) -> str | None:
    if request.against is None:
        return None
    if (read_run_meta(root, request.run_id).provenance or {}).get("perturbation") is not None:
        return None
    other = read_run_meta(root, request.against).provenance or {}
    return dropped_agent(other.get("perturbation"))


def _comparison_stamp(directory: Path) -> tuple[object, ...]:
    """Modification time and size (``None`` when absent) of each of :data:`COMPARISON_FILES`
    of one run's evaluated scene, each resolved under its folder, then the names of the
    run's scene folders that hold a ``metrics.json``."""
    stamp: list[object] = []
    for name in COMPARISON_FILES:
        folder = directory.parent if name == RUN_FILE else directory
        try:
            info = scene_file(folder, name).stat()
        except FileNotFoundError:
            stamp.append(None)
            continue
        stamp.append((info.st_mtime_ns, info.st_size))
    run_dir = directory.parent
    evaluated = (item.name for item in run_dir.iterdir() if (item / METRICS_FILE).is_file())
    stamp.append(tuple(sorted(evaluated)))
    return tuple(stamp)


def _tables_stamp(scene_dir: Path) -> tuple[int, ...]:
    """Modification time and size of each measured table; empty when one cannot be read."""
    stamp: list[int] = []
    for name in MEASURE_TABLES:
        try:
            info = (scene_dir / name).stat()
        except OSError:
            return ()
        stamp.extend((info.st_mtime_ns, info.st_size))
    return tuple(stamp)


def _frame(root: Path, run_id: str, scene_id: str, time_us: int) -> dict[str, object]:
    directory = _evaluated_dir(root, run_id, scene_id)
    metrics = read_metrics(directory)
    config = cast(dict[str, object], metrics.get("config") or {})
    matches = _match_rows(run_id, scene_id, directory)
    rows = [_row_json(row) for row in matches if row["time_us"] == time_us]
    return {
        "run_id": run_id,
        "time_us": time_us,
        "display_threshold": config.get("display_threshold"),
        "score_threshold": config.get("score_threshold"),
        "rows": rows,
    }


def unscored_row(index: int, box: PredictionBox, world: WorldBox) -> dict[str, object]:
    """A box that was compared with nothing, in the shape of a row of ``matches.parquet``
    whose columns about a comparison are empty; ``index`` numbers it."""
    row: dict[str, object] = {name: None for name in MATCH_SCHEMA.names}
    row |= {
        "kind": "prediction",
        "agent_id": box.agent_id,
        "source": box.source,
        "time_us": box.time_us,
        "category": box.category,
        "row": index,
        "score": box.score,
        "track_id": box.track_id,
        "status": UNSCORED,
    }
    return _row_json(row | box_columns(world))


def place_box(scene: Scene, box: PredictionBox) -> WorldBox:
    """Where a predicted box stands in the world: the evaluator's own placement."""
    return world_box(
        scene,
        box.agent_id,
        box.time_us,
        box.center,
        box.size_lwh,
        box.box_from_rpy,
        box.frame,
    )


def _unscored_frame(
    root: Path,
    run_id: str,
    scene_id: str,
    directory: Path,
    time_us: int,
    load: Callable[[], Scene],
) -> dict[str, object]:
    placed: list[tuple[int, PredictionBox, WorldBox]] = []
    try:
        found = _unscored_boxes(root, run_id, scene_id, directory / BOXES_FILE).at(time_us)
        if found:
            scene = load()  # once a frame: it looks at the scene's files each time
            placed = [(index, box, place_box(scene, box)) for index, box in found]
    except (OSError, CoperceiveError) as error:
        raise EvalViewError(
            f"The boxes of run {run_id!r} cannot be placed in scene {scene_id!r}: {error}. "
            "Write the run again for this scene.",
            status=404,
        ) from error
    return {
        "run_id": run_id,
        "time_us": time_us,
        "display_threshold": None,
        "score_threshold": None,
        "rows": [unscored_row(*item) for item in placed],
        "compare": None,
    }


def _unscored_boxes(root: Path, run_id: str, scene_id: str, path: Path) -> SceneBoxes:
    with _unscored_lock:  # the page asks for several samples at once: one of them reads
        info = path.stat()
        key = (info.st_mtime_ns, info.st_size)
        held = _unscored.pop(path, None)
        if held is None or held[0] != key:
            held = (key, read_scene_boxes(root, run_id, scene_id))
        room = UNSCORED_CACHE_BYTES - held[1].nbytes
        while _unscored and (
            len(_unscored) >= CACHE_LIMIT
            or sum(boxes.nbytes for _, boxes in _unscored.values()) > room
        ):
            del _unscored[next(iter(_unscored))]
        _unscored[path] = held
        return held[1]


def _series(root: Path, run_id: str, scene_id: str) -> dict[str, object]:
    directory = _evaluated_dir(root, run_id, scene_id)
    metrics = read_metrics(directory)
    outputs: list[dict[str, object]] = []
    for output in _outputs(metrics):
        samples = cast(list[dict[str, object]], output.get("samples") or [])
        item: dict[str, object] = {
            "agent_id": output.get("agent_id"),
            "source": output.get("source"),
            "times_us": [sample.get("time_us") for sample in samples],
        }
        for key in SERIES_KEYS:
            item[key] = [sample.get(key) for sample in samples]
        outputs.append(item)
    return {"run_id": run_id, "outputs": outputs}


def _outputs(metrics: dict[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], metrics.get("outputs") or [])


def _row_json(row: dict[str, object]) -> dict[str, object]:
    center = (_float(row["cx"]), _float(row["cy"]), _float(row["cz"]))
    size = (_float(row["length"]), _float(row["width"]), _float(row["height"]))
    rotation = SE3(
        _float(row["qw"]), _float(row["qx"]), _float(row["qy"]), _float(row["qz"]), 0.0, 0.0, 0.0
    )
    out: dict[str, object] = dict(row)
    out["center"] = list(center)
    out["size_lwh"] = list(size)
    out["pose"] = {
        "qw": rotation.qw,
        "qx": rotation.qx,
        "qy": rotation.qy,
        "qz": rotation.qz,
        "tx": center[0],
        "ty": center[1],
        "tz": center[2],
    }
    out["lines"] = box_lines(center, size, rotation)
    return out


def _float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EvaluationError(f"{MATCHES_FILE}: box column is not a number: {value!r}")
    return float(value)
