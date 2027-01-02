# SPDX-License-Identifier: Apache-2.0
"""Scene evaluation: the match table, the metrics file and the run driver.

This is where ``docs/spec/predictions.md`` §Matching, §Metrics, §Cooperative
views, §``matches.parquet`` and §``metrics.json`` meet a scene: boxes are placed
in the world frame, every ``(agent_id, source)`` output is matched per pose time
and per category, AP is computed at every threshold, the cooperative columns
are derived from the other agents' annotations, and the two files are written
beside ``boxes.parquet``. Nothing here writes into a scene directory.

Samples are the agent's pose times (§Metrics). A ground-truth box of an
evaluated agent at a time that is not one of its pose times cannot be placed
with ``max_gap_us = 0`` and belongs to no sample, so it is an error rather than
a silently dropped box. ``metrics.json`` is written with ``allow_nan=False``;
absent values are ``null``.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import pyarrow as pa
import pyarrow.parquet as pq

from coperceive.adapters.ingest import coperceive_version
from coperceive.adapters.paths import PathError, confine
from coperceive.assoc import Association, AssociationKind, agent_annotations, associate
from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import EvalConfig, config_json, display_index, threshold_key
from coperceive.evaluation.geometry import WorldBox, horizontal_range_m
from coperceive.evaluation.matching import (
    IGNORED,
    TP,
    GtBox,
    MatchResult,
    Pairing,
    PredBox,
    match_sample,
)
from coperceive.evaluation.metrics import (
    Counts,
    GtCooperative,
    average_precision,
    cooperative_counts,
    counts_of,
    mean_ap,
    tp_errors,
)
from coperceive.evaluation.predictions import (
    BOXES_FILE,
    PredictionBox,
    PredictionError,
    RunMeta,
    check_run_id,
    check_scene_id,
    read_boxes,
    read_outputs,
    read_recorded_scene,
    read_run_meta,
    validate_boxes,
    validate_outputs,
)
from coperceive.evaluation.union import (
    UnionBox,
    connected_agents,
    holds_a_point,
    lidar_points_world,
    pair_with,
)
from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.scene_fingerprint import Fingerprint, scene_fingerprint
from coperceive.se3 import SE3
from coperceive.store import read_scene
from coperceive.transform import lookup_pose
from coperceive.viewdata import scene_directories

METRICS_FORMAT = "coperceive-eval"
METRICS_VERSION = 1
MATCHES_FILE = "matches.parquet"
METRICS_FILE = "metrics.json"
# The manifest at the top of an opened result bundle (coperceive.bundle.format.MANIFEST, which
# is not imported here: that package imports this one).
BUNDLE_MANIFEST = "bundle.json"

KIND_GT = "gt"
KIND_PREDICTION = "prediction"
# Keys of an `ap` table of metrics.json that are not classes.
AP_MEAN_KEYS = ("mean", "mean_model")
SOURCE_SINGLE = "single"
SOURCE_FUSED = "fused"

# §Cooperative views: the ``associate`` gate for a computed pair.
ASSOCIATE_MAX_CENTER_M = 2.0
ASSOCIATE_SIZE_FRACTION = 0.5

MATCH_SCHEMA = pa.schema(
    [
        pa.field("kind", pa.string(), nullable=False),
        pa.field("agent_id", pa.string(), nullable=False),
        pa.field("source", pa.string(), nullable=False),
        pa.field("time_us", pa.int64(), nullable=False),
        pa.field("category", pa.string(), nullable=False),
        pa.field("row", pa.int64(), nullable=True),
        pa.field("score", pa.float64(), nullable=True),
        pa.field("track_id", pa.string(), nullable=True),
        pa.field("visibility", pa.float64(), nullable=True),
        pa.field("status", pa.string(), nullable=False),
        pa.field("pair_id", pa.int64(), nullable=True),
        pa.field("iou_bev", pa.float64(), nullable=True),
        pa.field("centre_error_m", pa.float64(), nullable=True),
        pa.field("yaw_error_deg", pa.float64(), nullable=True),
        pa.field("cx", pa.float64(), nullable=False),
        pa.field("cy", pa.float64(), nullable=False),
        pa.field("cz", pa.float64(), nullable=False),
        pa.field("length", pa.float64(), nullable=False),
        pa.field("width", pa.float64(), nullable=False),
        pa.field("height", pa.float64(), nullable=False),
        pa.field("qw", pa.float64(), nullable=False),
        pa.field("qx", pa.float64(), nullable=False),
        pa.field("qy", pa.float64(), nullable=False),
        pa.field("qz", pa.float64(), nullable=False),
        pa.field("status_single", pa.string(), nullable=True),
        pa.field("status_fused", pa.string(), nullable=True),
        pa.field("other_kind", pa.string(), nullable=True),
        pa.field("seen_by_other_gt", pa.bool_(), nullable=True),
        pa.field("other_agent_tp", pa.bool_(), nullable=True),
    ]
)


class EvaluationError(CoperceiveError):
    """A scene cannot be evaluated as the spec describes, or a result file is malformed."""


def status_at_column(index: int) -> str:
    """The §``matches.parquet`` column holding the AP-pass status at ``thresholds[index]``."""
    return f"status_at_{index}"


def status_at_columns(n_thresholds: int) -> list[str]:
    """``status_at_0`` … ``status_at_<n-1>``, in the order of ``config.thresholds``."""
    return [status_at_column(index) for index in range(n_thresholds)]


# On a gt row: the agent whose annotation it is. Under connected_union a fused output's
# ground truth holds other agents' boxes too (spec A.4).
GT_AGENT_COLUMN = "gt_agent_id"


def gt_row_at_column(index: int) -> str:
    """The column holding the ground-truth row a prediction was paired with in the AP pass."""
    return f"gt_row_at_{index}"


def gt_row_at_columns(n_thresholds: int) -> list[str]:
    """``gt_row_at_0`` … ``gt_row_at_<n-1>``, in the order of ``config.thresholds``."""
    return [gt_row_at_column(index) for index in range(n_thresholds)]


def match_schema(n_thresholds: int) -> pa.Schema:
    """:data:`MATCH_SCHEMA` followed by one nullable string ``status_at_<i>`` per threshold.

    The file written by ``eval run`` has this schema; the spec columns come first so
    a reader of :data:`MATCH_SCHEMA` alone (the viewer) sees the same table as before.
    """
    fields: list[pa.Field] = [MATCH_SCHEMA.field(name) for name in MATCH_SCHEMA.names]
    fields.extend(
        pa.field(name, pa.string(), nullable=True) for name in status_at_columns(n_thresholds)
    )
    fields.extend(
        pa.field(name, pa.int64(), nullable=True) for name in gt_row_at_columns(n_thresholds)
    )
    fields.append(pa.field(GT_AGENT_COLUMN, pa.string(), nullable=True))
    return pa.schema(fields)


def world_box(
    scene: Scene,
    agent_id: str,
    time_us: int,
    center: tuple[float, float, float],
    size_lwh: tuple[float, float, float],
    rotation: SE3,
    frame: BoxFrame,
) -> WorldBox:
    """Place a box in the scene world frame (§Geometry).

    A ``world`` box is taken as is. A ``body`` box goes through the agent pose at
    ``time_us`` with ``max_gap_us = 0``, so a time that is not a pose sample
    raises :class:`~coperceive.errors.TimeQueryError`.
    """
    if frame is BoxFrame.WORLD:
        return WorldBox(center=center, size_lwh=size_lwh, rotation=_pure_rotation(rotation))
    pose = lookup_pose(scene.agent(agent_id), time_us, max_gap_us=0)
    return WorldBox(
        center=pose.apply(center),
        size_lwh=size_lwh,
        rotation=_pure_rotation(pose.compose(rotation)),
    )


def _pure_rotation(value: SE3) -> SE3:
    return SE3(value.qw, value.qx, value.qy, value.qz, 0.0, 0.0, 0.0)


@dataclass(frozen=True)
class SceneEvaluation:
    """The rows of ``matches.parquet`` and the object of ``metrics.json`` for one scene.

    ``warnings`` name the categories of the evaluated agents' ground truth or of the
    predictions that ``run.json`` ``categories`` does not list, one line each.
    """

    matches: tuple[dict[str, object], ...]
    metrics: dict[str, object]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunReport:
    """What :func:`evaluate_run` did per scene.

    ``errors`` and ``warnings`` are ``"<scene_id>: <message>"``; a warning is a
    scene's :attr:`SceneEvaluation.warnings` line and does not fail the run.
    """

    evaluated: tuple[str, ...]
    skipped: tuple[str, ...]
    errors: tuple[str, ...]
    warnings: tuple[str, ...] = ()


# --- internal placement -----------------------------------------------------------


@dataclass(frozen=True)
class _PlacedGt:
    annotation: Annotation
    box: GtBox
    world: WorldBox
    # The connected agent that added this box to a fused output's ground truth (spec
    # A.4), or None for the output agent's own annotation.
    added_by: str | None = None


@dataclass(frozen=True)
class _PlacedPred:
    prediction: PredictionBox
    box: PredBox
    world: WorldBox


@dataclass(frozen=True)
class _ApRecord:
    """One prediction's part in the AP walk of its category at one threshold."""

    row: int
    score: float
    status: str
    time_us: int = 0


@dataclass
class _Output:
    """One ``(agent_id, source)`` output and everything matched for it."""

    agent_id: str
    source: str
    preds: dict[int, list[_PlacedPred]] = field(default_factory=dict[int, list[_PlacedPred]])
    display: dict[int, MatchResult] = field(default_factory=dict[int, MatchResult])
    # threshold index -> category -> (row, score, status) records, collected per pose
    # time; ``_ap_records`` puts them back into file order before the AP walk.
    ap_records: dict[int, dict[str, list[_ApRecord]]] = field(
        default_factory=dict[int, dict[str, list[_ApRecord]]]
    )
    # threshold index -> prediction row -> its AP-pass status (the ``status_at_<i>`` column).
    ap_status: dict[int, dict[int, str]] = field(default_factory=dict[int, dict[int, str]])
    # threshold index -> prediction row -> the ground-truth row it was paired with in that
    # AP pass (the ``gt_row_at_<i>`` column); a breakdown bins a true positive by it.
    ap_pairs: dict[int, dict[int, int]] = field(default_factory=dict[int, dict[int, int]])

    @property
    def key(self) -> tuple[str, str]:
        return (self.agent_id, self.source)

    def all_preds(self) -> list[_PlacedPred]:
        return [placed for rows in self.preds.values() for placed in rows]


@dataclass(frozen=True)
class _OtherBox:
    """Another agent's box paired with a ground-truth box (§Cooperative views)."""

    agent_id: str
    row: int
    kind: AssociationKind


def _agent_origin(scene: Scene, agent_id: str, time_us: int) -> tuple[float, float, float]:
    pose = lookup_pose(scene.agent(agent_id), time_us, max_gap_us=0)
    return (pose.tx, pose.ty, pose.tz)


def _place_gt(
    scene: Scene, agent_id: str, class_map: Mapping[str, str] | None = None
) -> dict[int, list[_PlacedGt]]:
    """The agent's annotations per pose time, placed in the world frame, in row order.

    ``class_map`` renames ground-truth categories before matching (§Matching rule 0).
    """
    renames: Mapping[str, str] = class_map or {}
    times = scene.pose_times(agent_id)
    by_time: dict[int, list[_PlacedGt]] = {time_us: [] for time_us in times}
    origins = {time_us: _agent_origin(scene, agent_id, time_us) for time_us in times}
    for row, ann in enumerate(scene.annotations):
        if ann.agent_id != agent_id:
            continue
        if ann.time_us not in by_time:
            raise EvaluationError(
                f"annotation row {row}: time_us {ann.time_us} is not a pose time of agent "
                f"{agent_id!r}, so it belongs to no sample"
            )
        world = world_box(
            scene, agent_id, ann.time_us, ann.center, ann.size_lwh, ann.box_from_rpy, ann.frame
        )
        by_time[ann.time_us].append(
            _PlacedGt(
                annotation=ann,
                box=GtBox(
                    row=row,
                    category=renames.get(ann.category, ann.category),
                    track_id=ann.track_id,
                    visibility=ann.visibility,
                    world=world,
                    range_m=horizontal_range_m(world, origins[ann.time_us]),
                ),
                world=world,
            )
        )
    return by_time


def _union_gt(
    scene: Scene,
    ego: str,
    own_by_time: Mapping[int, Sequence[_PlacedGt]],
    config: EvalConfig,
) -> dict[int, list[_PlacedGt]]:
    """The connected-union ground truth of ``(ego, fused)`` per pose time (spec A.4).

    The ego's own boxes first, always. Then each connected agent in scene order adds
    its observed annotations at that time that are not the same object as a box
    already in the set. Observed: a LiDAR return of the ego or of a connected agent
    lies inside the box; with no sweep from any of them, every annotation counts.
    Added boxes are measured from the ego for rule 1.
    """
    renames: Mapping[str, str] = config.gt_class_map
    shared = frozenset(obj.track_id for obj in scene.objects)
    union_by_time: dict[int, list[_PlacedGt]] = {}
    for time_us, own in own_by_time.items():
        chosen = list(own)
        connected = connected_agents(scene, ego, time_us, config.comm_range_m)
        if not connected:
            union_by_time[time_us] = chosen
            continue
        points = lidar_points_world(scene, [ego, *connected], time_us)
        origin = _agent_origin(scene, ego, time_us)
        for other in connected:
            candidates: list[_PlacedGt] = []
            for row, ann in enumerate(scene.annotations):
                if ann.agent_id != other or ann.time_us != time_us:
                    continue
                world = world_box(
                    scene, other, time_us, ann.center, ann.size_lwh, ann.box_from_rpy, ann.frame
                )
                if points is not None and not holds_a_point(world, points):
                    continue
                candidates.append(
                    _PlacedGt(
                        annotation=ann,
                        box=GtBox(
                            row=row,
                            category=renames.get(ann.category, ann.category),
                            track_id=ann.track_id,
                            visibility=ann.visibility,
                            world=world,
                            range_m=horizontal_range_m(world, origin),
                        ),
                        world=world,
                        added_by=other,
                    )
                )
            same = pair_with(
                [UnionBox(item.box.track_id, item.world) for item in chosen],
                [UnionBox(item.box.track_id, item.world) for item in candidates],
                shared,
            )
            chosen.extend(item for index, item in enumerate(candidates) if index not in same)
        union_by_time[time_us] = chosen
    return union_by_time


def _place_pred(scene: Scene, row: int, box: PredictionBox) -> _PlacedPred:
    world = world_box(
        scene, box.agent_id, box.time_us, box.center, box.size_lwh, box.box_from_rpy, box.frame
    )
    origin = _agent_origin(scene, box.agent_id, box.time_us)
    return _PlacedPred(
        prediction=box,
        box=PredBox(
            row=row,
            category=box.category,
            score=box.score,
            track_id=box.track_id,
            world=world,
            range_m=horizontal_range_m(world, origin),
        ),
        world=world,
    )


# --- matching per output ----------------------------------------------------------


def _collect_outputs(
    scene: Scene,
    boxes: Sequence[PredictionBox],
    run_outputs: Sequence[tuple[str, str]] = (),
    recorded: Sequence[tuple[str, str]] | None = None,
) -> list[_Output]:
    """The outputs of a covered scene (spec A.0), with their predictions placed, per time.

    First the outputs that have rows here, in first-appearance order; then the others
    the scene's file records. Without a record (``None``) those are the ``run_outputs``
    whose agent is an agent of the scene, in run order. An output without a row has no
    prediction, and its ground truth counts as missed.
    """
    outputs: dict[tuple[str, str], _Output] = {}
    for row, box in enumerate(boxes):
        key = (box.agent_id, box.source)
        output = outputs.get(key)
        if output is None:
            output = _Output(agent_id=box.agent_id, source=box.source)
            outputs[key] = output
        output.preds.setdefault(box.time_us, []).append(_place_pred(scene, row, box))
    if recorded is None:
        agents = {agent.agent_id for agent in scene.agents}
        recorded = [output for output in run_outputs if output[0] in agents]
        if not outputs and not recorded:
            raise EvaluationError(
                "the run does not record whose output this scene lacks. No box was found in "
                f"it, and its {BOXES_FILE} does not say which agents and sources the model was "
                "asked for, so its missed ground truth cannot be counted. Run the scene again "
                "with this version: `coperceive model run` with --force records it. If the new "
                "run gives the same error, the model's ego rule names no agent of this scene: "
                "leave it out by naming the other scenes in `coperceive eval run --scenes`. For "
                "boxes of another tool, see `coperceive predictions import` with --scene and "
                "--source-note"
            )
    for agent_id, source in recorded:
        if (agent_id, source) not in outputs:
            outputs[(agent_id, source)] = _Output(agent_id=agent_id, source=source)
    return list(outputs.values())


def run_outputs(predictions_root: Path, run_id: str) -> tuple[tuple[str, str], ...]:
    """The outputs of a run (spec A.0): ``(agent_id, source)`` in first-appearance order.

    Read from the ``boxes.parquet`` of every scene the run covers, its rows and then its
    record, in ascending scene id order, so the outputs of one scene do not depend on
    which scenes are evaluated.
    """
    run_dir = scene_output_dir(predictions_root, run_id, ".").resolve()
    found: dict[tuple[str, str], None] = {}
    if not run_dir.is_dir():
        return ()
    for child in sorted(run_dir.iterdir(), key=lambda path: path.name):
        try:
            check_scene_id(child.name)
        except PredictionError:
            continue
        path = child / BOXES_FILE
        if not path.is_file():
            continue
        try:
            table = pq.read_table(scene_file(child, BOXES_FILE), columns=["agent_id", "source"])
        except Exception as error:  # pyarrow error types are not in the stubs
            raise EvaluationError(f"{path}: {error}") from error
        for item in table.to_pylist():
            found.setdefault((str(item["agent_id"]), str(item["source"])), None)
        found.update(dict.fromkeys(read_outputs(predictions_root, run_id, child.name) or ()))
    return tuple(found)


def _match_output(
    output: _Output,
    gt_by_time: Mapping[int, Sequence[_PlacedGt]],
    config: EvalConfig,
) -> None:
    """Rules 1–6 at the display threshold per sample, then rule 7 at every threshold."""
    for time_us in output.preds:
        if time_us not in gt_by_time:
            # validate_boxes guarantees a pose time; a stale table reaches here.
            raise EvaluationError(
                f"{output.agent_id}/{output.source}: time_us {time_us} is not a pose time"
            )
    shown = display_index(config)
    for time_us, placed_gt in gt_by_time.items():
        gt = [item.box for item in placed_gt]
        preds = [item.box for item in output.preds.get(time_us, ())]
        output.display[time_us] = match_sample(
            gt, preds, config, threshold_index=shown, apply_score_threshold=True
        )
        for index in range(len(config.thresholds)):
            result = match_sample(
                gt, preds, config, threshold_index=index, apply_score_threshold=False
            )
            records = output.ap_records.setdefault(index, {})
            statuses = output.ap_status.setdefault(index, {})
            paired = output.ap_pairs.setdefault(index, {})
            for pair in result.pairs:
                paired[pair.pred_row] = pair.gt_row
            for pred in preds:
                status = result.pred_status[pred.row]
                statuses[pred.row] = status
                records.setdefault(pred.category, []).append(
                    _ApRecord(row=pred.row, score=pred.score, status=status, time_us=time_us)
                )


def _ap_records(records: Sequence[_ApRecord]) -> list[tuple[float, str]]:
    """``(score, status)`` in ``boxes.parquet`` row order (§Metrics AP step 1).

    The records of one category are collected per pose time, so two equal-score
    predictions at different times would otherwise be walked in time order.
    :func:`~coperceive.evaluation.metrics.average_precision` sorts by score with
    a stable sort, so handing it the file order makes ties follow the file.
    """
    return [(item.score, item.status) for item in sorted(records, key=lambda item: item.row)]


def _per_frame_records(records: Sequence[_ApRecord]) -> list[tuple[float, str]]:
    """``(score, status)`` in the per-frame order of spec A.5: time, then score, then row."""
    ordered = sorted(records, key=lambda item: (item.time_us, -item.score, item.row))
    return [(item.score, item.status) for item in ordered]


def scene_average_precision(
    records: Sequence[_ApRecord], n_gt: int, ranking_scope: str
) -> float | None:
    """The per-scene AP of one category (spec A.5) under ``ranking_scope``."""
    if ranking_scope == "per_frame":
        return average_precision(_per_frame_records(records), n_gt, presorted=True)
    return average_precision(_ap_records(records), n_gt)


def _ap_table(
    output: _Output,
    gt_by_time: Mapping[int, Sequence[_PlacedGt]],
    meta: RunMeta,
    config: EvalConfig,
) -> dict[str, object]:
    """``ap`` of §``metrics.json``: per threshold key and category, plus ``mean``/``mean_model``.

    The categories are the run's ``categories``, the agent's ground-truth
    categories and the output's predicted categories, so a class listed in
    ``run.json`` without a prediction gets ``0.0`` (when it has ground truth)
    and a class the model emitted outside the list is still reported.
    """
    n_gt: dict[str, int] = {}
    for time_us, placed_gt in gt_by_time.items():
        statuses = output.display[time_us].gt_status
        for item in placed_gt:
            n_gt.setdefault(item.box.category, 0)
            if statuses[item.box.row] != IGNORED:
                n_gt[item.box.category] += 1
    categories = set(meta.categories) | set(n_gt)
    for placed in output.all_preds():
        categories.add(placed.box.category)
    for reserved in AP_MEAN_KEYS:
        if reserved in categories:
            # The table has one entry per class beside these two keys; a class with
            # one of their names would be overwritten by the mean, silently.
            raise EvaluationError(
                f"category {reserved!r} cannot be evaluated: the name is reserved for the "
                "mean in the `ap` table of metrics.json; rename the class"
            )
    table: dict[str, object] = {}
    for index, threshold in enumerate(config.thresholds):
        records = output.ap_records.get(index, {})
        per_category: dict[str, object] = {}
        values: list[float] = []
        for category in sorted(categories):
            ap = scene_average_precision(
                records.get(category, ()), n_gt.get(category, 0), config.ranking_scope
            )
            per_category[category] = ap
            if ap is not None:
                values.append(ap)
        per_category["mean"] = mean_ap(values)
        model = [
            cast(float, per_category[c]) for c in meta.categories if per_category.get(c) is not None
        ]
        per_category["mean_model"] = mean_ap(model)
        table[threshold_key(threshold)] = per_category
    return table


def _samples_and_totals(
    output: _Output, gt_by_time: Mapping[int, Sequence[_PlacedGt]]
) -> tuple[list[dict[str, object]], dict[str, object]]:
    samples: list[dict[str, object]] = []
    tp = fp = miss = ignored = 0
    for time_us in gt_by_time:
        counts = counts_of(output.display[time_us])
        samples.append(
            {
                "time_us": time_us,
                "tp": counts.tp,
                "fp": counts.fp,
                "miss": counts.miss,
                "ignored_gt": counts.ignored_gt,
                "precision": counts.precision,
                "recall": counts.recall,
            }
        )
        tp += counts.tp
        fp += counts.fp
        miss += counts.miss
        ignored += counts.ignored_gt
    total = Counts(tp=tp, fp=fp, miss=miss, ignored_gt=ignored)
    totals: dict[str, object] = {
        "tp": tp,
        "fp": fp,
        "miss": miss,
        "ignored_gt": ignored,
        "gt": tp + miss,
        "predictions": len(output.all_preds()),
        "precision": total.precision,
        "recall": total.recall,
    }
    return samples, totals


def _tp_errors(output: _Output, gt_by_time: Mapping[int, Sequence[_PlacedGt]]) -> dict[str, object]:
    pairs: list[Pairing] = []
    sizes: dict[int, tuple[tuple[float, float, float], tuple[float, float, float]]] = {}
    for time_us, placed_gt in gt_by_time.items():
        gt_sizes = {item.box.row: item.world.size_lwh for item in placed_gt}
        pred_sizes = {item.box.row: item.world.size_lwh for item in output.preds.get(time_us, ())}
        for pair in output.display[time_us].pairs:
            pairs.append(pair)
            sizes[pair.pred_row] = (pred_sizes[pair.pred_row], gt_sizes[pair.gt_row])
    return tp_errors(pairs, sizes)


# --- cooperative views --------------------------------------------------------------


def _gt_status(
    outputs: Mapping[tuple[str, str], _Output], agent_id: str, source: str, time_us: int, row: int
) -> str | None:
    output = outputs.get((agent_id, source))
    if output is None:
        return None
    return output.display[time_us].gt_status[row]


def _row_of(scene: Scene, agent_id: str, time_us: int, ann: Annotation, used: set[int]) -> int:
    """The ``annotations.parquet`` row of ``ann`` among the agent's boxes at ``time_us``."""
    for row, candidate in enumerate(scene.annotations):
        if (
            row not in used
            and candidate.agent_id == agent_id
            and candidate.time_us == time_us
            and candidate == ann
        ):
            used.add(row)
            return row
    raise EvaluationError(f"associate returned a box that is not a row of agent {agent_id!r}")


def _other_boxes(
    scene: Scene, agent_id: str, time_us: int, placed_gt: Sequence[_PlacedGt]
) -> dict[int, list[_OtherBox]]:
    """Per ground-truth row of ``agent_id`` at ``time_us``, the other agents' paired boxes.

    Shared track ids come first inside :func:`associate`; the rest are computed
    pairs under the §Cooperative views gate. Every other agent of the scene is
    tried in scene order.
    """
    found: dict[int, list[_OtherBox]] = {item.box.row: [] for item in placed_gt}
    if not placed_gt:
        return found
    for other in scene.agents:
        if other.agent_id == agent_id or not agent_annotations(
            scene, other.agent_id, time_us=time_us
        ):
            continue
        pairs: tuple[Association, ...] = associate(
            scene,
            agent_id,
            other.agent_id,
            time_us=time_us,
            max_gap_us=0,
            max_center_m=ASSOCIATE_MAX_CENTER_M,
            size_fraction=ASSOCIATE_SIZE_FRACTION,
        )
        used_left: set[int] = set()
        used_right: set[int] = set()
        for pair in pairs:
            left = _row_of(scene, agent_id, time_us, pair.left, used_left)
            right = _row_of(scene, other.agent_id, time_us, pair.right, used_right)
            found[left].append(_OtherBox(agent_id=other.agent_id, row=right, kind=pair.kind))
    return found


def _cooperative_columns(
    scene: Scene,
    outputs: Mapping[tuple[str, str], _Output],
    agent_id: str,
    gt_by_time: Mapping[int, Sequence[_PlacedGt]],
    fused_by_time: Mapping[int, Sequence[_PlacedGt]] | None = None,
) -> dict[int, GtCooperative]:
    """The cooperative columns of spec A.9 per ground-truth row of ``agent_id``.

    The boxes are those of the fused output's ground-truth set when the agent has one
    (``fused_by_time``), else its own. A box another agent added has no single status,
    is seen by another agent by definition, and its ``other_agent_tp`` is that agent's
    ``single`` status on it.
    """
    columns: dict[int, GtCooperative] = {}
    boxes_by_time = fused_by_time if fused_by_time is not None else gt_by_time
    for time_us, own in gt_by_time.items():
        others = _other_boxes(scene, agent_id, time_us, own)
        for item in boxes_by_time.get(time_us, ()):
            row = item.box.row
            if item.added_by is not None:
                status = _gt_status(outputs, item.added_by, SOURCE_SINGLE, time_us, row)
                columns[row] = GtCooperative(
                    status_single=None,
                    status_fused=_gt_status(outputs, agent_id, SOURCE_FUSED, time_us, row),
                    seen_by_other_gt=True,
                    other_kind=None,
                    other_agent_tp=None if status is None else status == TP,
                    added_by=item.added_by,
                )
                continue
            paired = others[row]
            kinds = {other.kind for other in paired}
            other_kind: str | None = None
            if AssociationKind.SHARED_TRACK in kinds:
                other_kind = AssociationKind.SHARED_TRACK.value
            elif kinds:
                other_kind = AssociationKind.COMPUTED.value
            other_tp: bool | None = None
            for other in paired:
                status = _gt_status(outputs, other.agent_id, SOURCE_SINGLE, time_us, other.row)
                if status is None:
                    continue
                other_tp = bool(other_tp) or status == TP
            columns[row] = GtCooperative(
                status_single=_gt_status(outputs, agent_id, SOURCE_SINGLE, time_us, row),
                status_fused=_gt_status(outputs, agent_id, SOURCE_FUSED, time_us, row),
                seen_by_other_gt=bool(paired),
                other_kind=other_kind,
                other_agent_tp=other_tp,
            )
    return columns


# --- rows and the metrics object ----------------------------------------------------


def box_columns(world: WorldBox) -> dict[str, object]:
    """The place and size of a box as the columns of ``matches.parquet`` hold them."""
    rotation = world.rotation
    return {
        "cx": world.center[0],
        "cy": world.center[1],
        "cz": world.center[2],
        "length": world.size_lwh[0],
        "width": world.size_lwh[1],
        "height": world.size_lwh[2],
        "qw": rotation.qw,
        "qx": rotation.qx,
        "qy": rotation.qy,
        "qz": rotation.qz,
    }


def _match_rows(
    output: _Output,
    gt_by_time: Mapping[int, Sequence[_PlacedGt]],
    cooperative: Mapping[int, GtCooperative],
    config: EvalConfig,
    next_pair_id: int,
) -> tuple[list[dict[str, object]], int]:
    """The §``matches.parquet`` rows of one output: per time, gt rows then predictions.

    ``pair_id`` is handed out in row order, so it counts from 0 through the file.
    A prediction row carries ``status_at_<i>`` per threshold, its status in the AP
    pass at ``thresholds[i]`` (``score_threshold`` ignored); a gt row has them null.
    """
    rows: list[dict[str, object]] = []
    indices = range(len(config.thresholds))
    gt_status_at: dict[str, object] = {status_at_column(index): None for index in indices}
    gt_status_at.update({gt_row_at_column(index): None for index in indices})
    for time_us, placed_gt in gt_by_time.items():
        result = output.display[time_us]
        by_gt = {pair.gt_row: pair for pair in result.pairs}
        by_pred = {pair.pred_row: pair for pair in result.pairs}
        pair_ids: dict[int, int] = {}
        for item in placed_gt:
            gt_row = item.box.row
            pair = by_gt.get(gt_row)
            pair_id: int | None = None
            if pair is not None:
                pair_id = next_pair_id
                pair_ids[pair.pred_row] = pair_id
                next_pair_id += 1
            coop = cooperative[gt_row]
            rows.append(
                {
                    "kind": KIND_GT,
                    "agent_id": output.agent_id,
                    "source": output.source,
                    "time_us": time_us,
                    "category": item.box.category,
                    "row": gt_row,
                    "score": None,
                    "track_id": item.box.track_id,
                    "visibility": item.box.visibility,
                    "status": result.gt_status[gt_row],
                    "pair_id": pair_id,
                    "iou_bev": None if pair is None else pair.iou_bev,
                    "centre_error_m": None if pair is None else pair.centre_error_m,
                    "yaw_error_deg": None if pair is None else pair.yaw_error_deg,
                    **box_columns(item.world),
                    "status_single": coop.status_single,
                    "status_fused": coop.status_fused,
                    "other_kind": coop.other_kind,
                    "seen_by_other_gt": coop.seen_by_other_gt,
                    "other_agent_tp": coop.other_agent_tp,
                    **gt_status_at,
                    GT_AGENT_COLUMN: item.annotation.agent_id,
                }
            )
        for placed in output.preds.get(time_us, ()):
            pred_row = placed.box.row
            pair = by_pred.get(pred_row)
            rows.append(
                {
                    "kind": KIND_PREDICTION,
                    "agent_id": output.agent_id,
                    "source": output.source,
                    "time_us": time_us,
                    "category": placed.box.category,
                    "row": pred_row,
                    "score": placed.box.score,
                    "track_id": placed.box.track_id,
                    "visibility": None,
                    "status": result.pred_status[pred_row],
                    "pair_id": None if pair is None else pair_ids[pred_row],
                    "iou_bev": None if pair is None else pair.iou_bev,
                    "centre_error_m": None if pair is None else pair.centre_error_m,
                    "yaw_error_deg": None if pair is None else pair.yaw_error_deg,
                    **box_columns(placed.world),
                    "status_single": None,
                    "status_fused": None,
                    "other_kind": None,
                    "seen_by_other_gt": None,
                    "other_agent_tp": None,
                    **{
                        status_at_column(index): output.ap_status[index][pred_row]
                        for index in indices
                    },
                    **{
                        gt_row_at_column(index): output.ap_pairs.get(index, {}).get(pred_row)
                        for index in indices
                    },
                    GT_AGENT_COLUMN: None,
                }
            )
    return rows, next_pair_id


def evaluate_scene(
    scene: Scene,
    meta: RunMeta,
    boxes: Sequence[PredictionBox],
    config: EvalConfig,
    *,
    created_utc: str,
    outputs: Sequence[tuple[str, str]] = (),
    recorded: Sequence[tuple[str, str]] | None = None,
) -> SceneEvaluation:
    """Match every output of ``boxes`` against ``scene`` and build both result objects.

    ``recorded`` are the outputs the scene's own file records
    (:func:`~coperceive.evaluation.predictions.read_outputs`), and ``outputs`` those of
    the run (:func:`run_outputs`), used only for a scene without a record (``None``).
    Those without a row in this scene are evaluated too, with no prediction; a scene
    without a record that is left with no output at all is an error (spec A.0).

    ``boxes`` are the rows of ``boxes.parquet`` in file order, already checked by
    :func:`~coperceive.evaluation.predictions.validate_boxes`. Outputs are
    ordered by first appearance; each is matched per pose time of its agent at
    the display threshold (statuses, counts, pairs) and once more per threshold
    without the score threshold (AP). The cooperative columns are computed per
    agent once every output is matched, since ``other_agent_tp`` reads another
    output's statuses.
    """
    collected = _collect_outputs(scene, boxes, run_outputs=outputs, recorded=recorded)
    by_key = {output.key: output for output in collected}
    gt_by_agent: dict[str, dict[int, list[_PlacedGt]]] = {}
    gt_by_output: dict[tuple[str, str], dict[int, list[_PlacedGt]]] = {}
    for output in collected:
        if output.agent_id not in gt_by_agent:
            gt_by_agent[output.agent_id] = _place_gt(scene, output.agent_id, config.gt_class_map)
        own = gt_by_agent[output.agent_id]
        # spec A.4: a fused output is scored against the connected union by default.
        if output.source == SOURCE_FUSED and config.gt_scope == "connected_union":
            gt_by_output[output.key] = _union_gt(scene, output.agent_id, own, config)
        else:
            gt_by_output[output.key] = own
        _match_output(output, gt_by_output[output.key], config)
    cooperative_by_agent = {
        agent_id: _cooperative_columns(
            scene, by_key, agent_id, gt_by_time, gt_by_output.get((agent_id, SOURCE_FUSED))
        )
        for agent_id, gt_by_time in gt_by_agent.items()
    }
    matches: list[dict[str, object]] = []
    metrics_outputs: list[dict[str, object]] = []
    next_pair_id = 0
    for output in collected:
        gt_by_time = gt_by_output[output.key]
        cooperative = cooperative_by_agent[output.agent_id]
        both = (output.agent_id, SOURCE_SINGLE) in by_key and (
            output.agent_id,
            SOURCE_FUSED,
        ) in by_key
        rows, next_pair_id = _match_rows(output, gt_by_time, cooperative, config, next_pair_id)
        matches.extend(rows)
        samples, totals = _samples_and_totals(output, gt_by_time)
        metrics_outputs.append(
            {
                "agent_id": output.agent_id,
                "source": output.source,
                "samples": samples,
                "totals": totals,
                "ap": _ap_table(output, gt_by_time, meta, config),
                "tp_errors": _tp_errors(output, gt_by_time),
                "cooperative": cooperative_counts(tuple(cooperative.values()), both_outputs=both),
            }
        )
    metrics: dict[str, object] = {
        "format": METRICS_FORMAT,
        "format_version": METRICS_VERSION,
        "run_id": meta.run_id,
        "scene_id": scene.scene_id,
        "created_utc": created_utc,
        "coperceive_version": coperceive_version(),
        "config": config_json(config),
        # spec A.12: every AP of the iou_bev criterion is a bird's-eye-view AP.
        "iou": "bev" if config.criterion == "iou_bev" else None,
        "outputs": metrics_outputs,
    }
    return SceneEvaluation(
        matches=tuple(matches),
        metrics=cast(dict[str, object], _json_safe(metrics)),
        warnings=_category_warnings(collected, gt_by_agent, meta),
    )


def _category_warnings(
    outputs: Sequence[_Output],
    gt_by_agent: Mapping[str, Mapping[int, Sequence[_PlacedGt]]],
    meta: RunMeta,
) -> tuple[str, ...]:
    """One line per category seen in the evaluated ground truth or predictions but not listed."""
    seen: set[str] = set()
    for gt_by_time in gt_by_agent.values():
        for placed_gt in gt_by_time.values():
            seen.update(item.box.category for item in placed_gt)
    for output in outputs:
        seen.update(placed.box.category for placed in output.all_preds())
    unlisted = sorted(seen - set(meta.categories))
    return tuple(f"category {name!r} is not in run.json categories" for name in unlisted)


# --- files ------------------------------------------------------------------------


def _json_safe(value: object) -> object:
    """Copy ``value`` with every non-finite float replaced by ``None``."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {
            str(key): _json_safe(item) for key, item in cast(dict[object, object], value).items()
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in cast(Sequence[object], value)]
    return value


def threshold_count(metrics: Mapping[str, object]) -> int:
    """How many ``status_at_<i>`` columns the match table of this ``metrics.json`` has."""
    config = metrics.get("config")
    if not isinstance(config, Mapping):
        return 0
    thresholds = cast(Mapping[object, object], config).get("thresholds")
    return len(cast(Sequence[object], thresholds)) if isinstance(thresholds, Sequence) else 0


def write_scene_evaluation(directory: Path, result: SceneEvaluation) -> None:
    """Write ``matches.parquet`` (schema :func:`match_schema`) and ``metrics.json``."""
    directory.mkdir(parents=True, exist_ok=True)
    schema = match_schema(threshold_count(result.metrics))
    table = pa.Table.from_pylist(list(result.matches), schema=schema)
    pq.write_table(table, directory / MATCHES_FILE)
    text = json.dumps(_json_safe(result.metrics), indent=2, allow_nan=False)
    (directory / METRICS_FILE).write_text(text + "\n", encoding="utf-8")


def scene_file(directory: Path, name: str) -> Path:
    """``directory / name`` resolved, refused when it leaves ``directory``.

    ``directory`` is a :func:`scene_output_dir`, so a file that stays under it stays
    under the predictions root (§Layout: every path a reader opens is resolved and
    must stay under the root). A symlink planted in a scene directory that points
    outside is refused rather than followed.
    """
    try:
        return confine(directory, name)
    except PathError as error:
        raise EvaluationError(str(error)) from error


def read_metrics(directory: Path) -> dict[str, object]:
    """The ``metrics.json`` object of one evaluated scene."""
    path = scene_file(directory, METRICS_FILE)
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise EvaluationError(f"{path}: {error}") from error
    if not isinstance(loaded, dict):
        raise EvaluationError(f"{path}: expected a JSON object")
    metrics: dict[str, object] = {}
    for key, item in cast(dict[object, object], loaded).items():
        if not isinstance(key, str):
            raise EvaluationError(f"{path}: non-string key")
        metrics[key] = item
    if metrics.get("format") != METRICS_FORMAT:
        raise EvaluationError(f"{path}: format must be {METRICS_FORMAT!r}")
    version = metrics.get("format_version")
    if type(version) is not int or version != METRICS_VERSION:
        raise EvaluationError(f"{path}: format_version must be {METRICS_VERSION}")
    return metrics


def read_matches(directory: Path, *, columns: Sequence[str] | None = None) -> pa.Table:
    """The ``matches.parquet`` table of one evaluated scene.

    By default the :data:`MATCH_SCHEMA` columns, which every file has. ``columns``
    names others too, such as :func:`status_at_columns`; a file that lacks one
    (written before that column existed) is an :class:`EvaluationError` that says
    to run ``eval run`` again, rather than a pyarrow message.
    """
    path = scene_file(directory, MATCHES_FILE)
    wanted = list(MATCH_SCHEMA.names) if columns is None else list(columns)
    try:
        present = set(pq.read_schema(path).names)
        missing = [name for name in wanted if name not in present]
        if missing:
            raise EvaluationError(
                f"{path}: no column {missing[0]!r}; the file predates it, run "
                "`coperceive eval run` again"
            )
        return pq.read_table(path, columns=wanted)
    except EvaluationError:
        raise
    except Exception as error:  # pyarrow error types are not in the stubs
        raise EvaluationError(f"{path}: {error}") from error


# --- run driver -------------------------------------------------------------------


def scene_output_dir(predictions_root: Path, run_id: str, scene_id: str) -> Path:
    """``<predictions_root>/<run_id>/<scene_id>``, confined to the predictions root."""
    try:
        return confine(predictions_root, f"{run_id}/{scene_id}")
    except PathError as error:
        raise PredictionError(str(error)) from error


def _check_preparation(
    scenes_root: Path, scene: Mapping[str, str], boxes_from: Mapping[str, str] | None
) -> str | None:
    """Refuse boxes that were computed from another ``sensors`` digest than the scene has. Returns a
    warning when only the labels differ, and for the cut scene of a result bundle, which is
    never the whole scene the model saw. Boxes that do not say are scored without one."""
    if boxes_from is None or dict(boxes_from) == dict(scene):
        return None
    if (scenes_root.resolve().parent / BUNDLE_MANIFEST).is_file():
        return (
            "this scene is an excerpt in a result bundle, so it cannot be checked that the boxes "
            "were computed from it"
        )
    if boxes_from["sensors"] != scene["sensors"]:
        raise EvaluationError(
            "the boxes belong to another preparation of this scene: its sensor data, poses, "
            "calibration or manifest entries changed after the model ran. Run the model again "
            "with --force, or give --root the scenes the run used"
        )
    return (
        "the labels of this scene changed after the boxes were computed; the boxes are scored "
        "against the labels it has now"
    )


def evaluate_run(
    scenes_root: Path,
    predictions_root: Path,
    run_id: str,
    config: EvalConfig,
    *,
    scene_ids: Sequence[str] | None = None,
    created_utc: str,
    preset: Mapping[str, str] | None = None,
    record_preset: bool = False,
    fingerprint: Fingerprint = scene_fingerprint,
    before_install: Callable[[RunReport], bool] | None = None,
) -> RunReport:
    """Evaluate every scene of ``run_id`` that has ``boxes.parquet`` and write its files.

    Scenes are the directories of ``scenes_root`` (or ``scene_ids`` among them).
    A scene without ``boxes.parquet`` is skipped; a scene id that names no
    directory, a scene that fails to load, and a validation or evaluation
    failure go into ``errors`` as ``"<scene_id>: <message>"`` and the run goes
    on. Nothing is written for a scene that failed.

    The files of every scene are put in place together, after the last scene, so a run that
    is stopped before that keeps the files of an earlier scoring. ``before_install`` is
    called with the report just before; when it returns ``False`` nothing is put in place.

    ``scene_preparation`` of every ``metrics.json`` holds the fingerprint of the scene it was
    scored on and the one the boxes record. Boxes of another preparation of the scene are an
    error of that scene (:func:`_check_preparation`). ``fingerprint`` is
    :func:`~coperceive.scene_fingerprint.fingerprint_once` of a caller that scores the same
    scenes more than once.

    With ``record_preset`` every ``metrics.json`` gains ``preset`` beside ``config``: the
    evaluation preset reference ``{"id", "sha256"}`` the config came from, or ``null`` when
    it came from no preset. :func:`~coperceive.evaluation.scoring.score_run` always records;
    a caller that does not writes the file without the key.
    """
    check_run_id(run_id)
    meta = read_run_meta(predictions_root, run_id)
    directories = {path.name: path for path in scene_directories(scenes_root)}
    if scene_ids is None:
        selected = list(directories)
    else:
        selected = list(dict.fromkeys(scene_ids))
    evaluated: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []
    # A plugin run that stopped early (model-plugin spec §Partial runs) is evaluated on its
    # finished scenes and says so in every metrics.json it writes.
    partial = (meta.provenance or {}).get("status") == "partial"
    outputs = run_outputs(predictions_root, run_id)
    missing = [
        scene_id
        for scene_id in selected
        if not (scene_output_dir(predictions_root, run_id, scene_id) / BOXES_FILE).is_file()
    ]
    from coperceive.evaluation.outcomes import OUTCOMES_FILE, write_scene_outcomes

    # Each scene's files wait in a folder beside the ones of an earlier scoring.
    staged: dict[str, Path] = {}
    try:
        for scene_id in selected:
            try:
                check_scene_id(scene_id)
                scene_dir = directories.get(scene_id)
                if scene_dir is None:
                    raise EvaluationError(f"no scene directory under {scenes_root}")
                output_dir = scene_output_dir(predictions_root, run_id, scene_id)
                if not (output_dir / BOXES_FILE).is_file():
                    skipped.append(scene_id)
                    continue
                for left in output_dir.glob(".scoring-*"):  # by a scoring that was killed
                    shutil.rmtree(left, ignore_errors=True)
                scene = read_scene(scene_dir)
                scored_on = fingerprint(scene_dir)
                boxes_from = read_recorded_scene(predictions_root, run_id, scene_id)
                preparation = _check_preparation(scenes_root, scored_on, boxes_from)
                boxes = read_boxes(predictions_root, run_id, scene_id)
                validate_boxes(scene, meta, boxes)
                recorded = read_outputs(predictions_root, run_id, scene_id)
                validate_outputs(scene, meta, recorded or ())
                result = evaluate_scene(
                    scene,
                    meta,
                    boxes,
                    config,
                    created_utc=created_utc,
                    outputs=outputs,
                    recorded=recorded,
                )
                result.metrics["run_status"] = "partial" if partial else "complete"
                result.metrics["scene_preparation"] = {
                    "scored_on": scored_on,
                    "boxes_from": boxes_from,
                }
                if record_preset or preset is not None:
                    result.metrics["preset"] = None if preset is None else dict(preset)
                if partial:
                    result.metrics["missing_scenes"] = list(missing)
                staged[scene_id] = Path(tempfile.mkdtemp(prefix=".scoring-", dir=output_dir))
                write_scene_evaluation(staged[scene_id], result)
                write_scene_outcomes(staged[scene_id], scene, result.matches, meta.run_id)
            except (CoperceiveError, ValueError, OSError) as error:
                errors.append(f"{scene_id}: {error}")
                continue
            evaluated.append(scene_id)
            noted = (*result.warnings, *(() if preparation is None else (preparation,)))
            warnings.extend(f"{scene_id}: {warning}" for warning in noted)
        report = RunReport(
            evaluated=tuple(evaluated),
            skipped=tuple(skipped),
            errors=tuple(errors),
            warnings=tuple(warnings),
        )
        if before_install is None or before_install(report):
            for scene_id in evaluated:
                for name in (OUTCOMES_FILE, MATCHES_FILE, METRICS_FILE):
                    os.replace(staged[scene_id] / name, staged[scene_id].parent / name)
        return report
    finally:
        for folder in staged.values():
            shutil.rmtree(folder, ignore_errors=True)
