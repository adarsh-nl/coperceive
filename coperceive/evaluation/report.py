# SPDX-License-Identifier: Apache-2.0
"""``coperceive eval report`` and ``eval compare`` tables (spec §``metrics.json``).

One row per scene and output with the counts, precision, recall, the AP mean per
threshold and the two cooperative counts; then one ``all`` row per output and a
final ``all`` row over every output. The ``all`` rows sum the counts, recompute
precision and recall from the sums, and take their ``AP@<t>`` from the **pooled**
curve (§Metrics, Pooled AP): every prediction of every scene of the run, one
precision/recall walk per class, ``n_gt`` summed over scenes, then the mean over
the classes that have a value. A second table lists that pooled AP per class.
``compare`` prints the same tables with ``b − a`` deltas over every row of
either run, ``n/a`` where a run lacks the row, and a footer with the counts.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from coperceive.evaluation.config import threshold_key
from coperceive.evaluation.evaluate import (
    KIND_GT,
    KIND_PREDICTION,
    METRICS_FILE,
    EvaluationError,
    read_matches,
    read_metrics,
    scene_output_dir,
    status_at_column,
    threshold_count,
)
from coperceive.evaluation.matching import IGNORED
from coperceive.evaluation.metrics import average_precision, mean_ap
from coperceive.evaluation.predictions import check_run_id, read_run_meta
from coperceive.evaluation.presets import reference_line
from coperceive.viewdata import scene_directories

AGGREGATE_LABEL = "all"
MISSING = "n/a"
COUNT_KEYS = ("gt", "predictions", "tp", "fp", "miss")
COOPERATIVE_KEYS = ("recovered", "lost_by_fusion")
POOL_COLUMNS = ("kind", "agent_id", "source", "time_us", "category", "row", "score", "status")
# Rules a stored metrics.json was made under when its config predates the protocol keys.
LEGACY_RANKING_SCOPE = "pooled"
LEGACY_GT_SCOPE = "ego_only"

# (score, AP-pass status, sample time) of one prediction.
Record = tuple[float, str, int]
OutputKey = tuple[str, str]


@dataclass(frozen=True)
class ApPool:
    """What one scene and output contributes to the pooled AP (§Metrics, Pooled AP).

    ``categories`` are the keys of the output's ``ap`` table (the union of
    ``run.json``, ground truth and predictions); ``n_gt`` the non-ignored
    ground-truth boxes per category; ``records`` per threshold index, per
    category, the ``(score, status_at_<i>)`` of every prediction in
    ``boxes.parquet`` row order.
    """

    categories: tuple[str, ...]
    n_gt: Mapping[str, int]
    records: Mapping[int, Mapping[str, tuple[Record, ...]]]
    # The ranking scope of the scene's evaluation (docs/eval-spec.md A.5); legacy is pooled.
    ranking_scope: str = LEGACY_RANKING_SCOPE


@dataclass(frozen=True)
class Row:
    """One scene and output of a run.

    ``values`` holds ``gt``, ``predictions``, ``tp``, ``fp``, ``miss``,
    ``precision``, ``recall``, one ``AP@<t>`` entry per threshold (the per-scene
    mean over categories, or ``None``), ``recovered``, ``lost_by_fusion`` and
    ``thresholds`` (the run's thresholds, so a caller can render without
    reopening ``metrics.json``). ``pool`` is what the row adds to the pooled AP;
    a row without one adds nothing. ``preset`` is the evaluation preset reference
    (``id``, ``sha256``) the scene's ``metrics.json`` records beside its config, or
    ``None`` when it records none (scored without a preset, or before presets existed).
    """

    scene_id: str
    agent_id: str
    source: str
    values: Mapping[str, object]
    run_id: str = ""
    pool: ApPool | None = None
    model_categories: tuple[str, ...] = ()
    config: Mapping[str, object] | None = None
    preset: tuple[str, str] | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.scene_id, self.agent_id, self.source)

    @property
    def output(self) -> OutputKey:
        return (self.agent_id, self.source)


def ap_column(threshold: float) -> str:
    """Main-table column: the pooled mean AP over every class with ground truth."""
    return f"mAP@{threshold_key(threshold)} all"


def model_ap_column(threshold: float) -> str:
    """Main-table column: the pooled mean AP over the run's ``run.json`` categories."""
    return f"mAP@{threshold_key(threshold)} model"


def class_ap_column(threshold: float) -> str:
    """Per-class table column."""
    return f"AP@{threshold_key(threshold)}"


def collect(scenes_root: Path, predictions_root: Path, run_id: str) -> tuple[Row, ...]:
    """Rows of every scene under ``scenes_root`` that ``run_id`` has evaluated, in name order.

    Every evaluated scene must carry the same ``config`` in its ``metrics.json``;
    a run that mixes configs raises :class:`EvaluationError` and is not pooled.
    """
    check_run_id(run_id)
    names = [scene_dir.name for scene_dir in scene_directories(scenes_root)]
    return _collect(names, predictions_root, run_id)


def scored_scenes(predictions_root: Path, run_id: str) -> list[str]:
    """The scenes the run's own folder says were scored: each folder under
    ``<predictions_root>/<run_id>`` that holds a ``metrics.json``, in name order."""
    run_dir = predictions_root / check_run_id(run_id)
    children = sorted(run_dir.iterdir(), key=lambda path: path.name) if run_dir.is_dir() else []
    return [child.name for child in children if (child / METRICS_FILE).is_file()]


def collect_scored(predictions_root: Path, run_id: str) -> tuple[Row, ...]:
    """The rows of :func:`collect` for the :func:`scored_scenes` of the run. No scenes root
    is needed, so a capsule can be checked from the run alone."""
    return _collect(scored_scenes(predictions_root, run_id), predictions_root, run_id)


def _collect(names: Sequence[str], predictions_root: Path, run_id: str) -> tuple[Row, ...]:
    model_categories = tuple(read_run_meta(predictions_root, run_id).categories)
    rows: list[Row] = []
    first_config: tuple[str, dict[str, object]] | None = None
    for name in names:
        directory = scene_output_dir(predictions_root, run_id, name)
        if not (directory / METRICS_FILE).is_file():
            continue
        metrics = read_metrics(directory)
        config = _dict(metrics.get("config"))
        # One headline needs one rule set: `eval run --scenes ... --config ...` can leave
        # a run whose scenes were judged under different criteria, ranges or thresholds.
        if first_config is None:
            first_config = (name, config)
        elif config != first_config[1]:
            raise EvaluationError(
                f"run {run_id!r}: scenes {first_config[0]!r} and {name!r} were "
                "evaluated with different configs, so their results cannot be pooled; run "
                "`coperceive eval run` again over every scene with one config"
            )
        thresholds = tuple(
            float(cast(float, t)) for t in cast(Sequence[object], config.get("thresholds", ()))
        )
        preset = preset_reference(metrics.get("preset"))
        pools = _pools(directory, threshold_count(metrics))
        for item in cast(Sequence[object], metrics.get("outputs", ())):
            output = _dict(item)
            totals = _dict(output.get("totals"))
            ap = _dict(output.get("ap"))
            cooperative = _dict(output.get("cooperative"))
            values: dict[str, object] = {key: totals.get(key) for key in COUNT_KEYS}
            values["precision"] = totals.get("precision")
            values["recall"] = totals.get("recall")
            for threshold in thresholds:
                entry = _dict(ap.get(threshold_key(threshold)))
                values[ap_column(threshold)] = entry.get("mean")
                values[model_ap_column(threshold)] = entry.get("mean_model")
            for key in COOPERATIVE_KEYS:
                values[key] = cooperative.get(key)
            values["thresholds"] = thresholds
            agent_id = str(output.get("agent_id"))
            source = str(output.get("source"))
            # An output with neither ground truth nor a prediction here has no row in the match
            # table. Its categories still belong to the pooled table (spec A.8).
            partial = pools.get((agent_id, source), _PartialPool(n_gt={}, records={}))
            first = _dict(ap.get(threshold_key(thresholds[0]))) if thresholds else {}
            pool = ApPool(
                ranking_scope=str(config.get("ranking_scope", LEGACY_RANKING_SCOPE)),
                categories=tuple(sorted(key for key in first if key not in {"mean", "mean_model"})),
                n_gt=partial.n_gt,
                records={
                    index: {category: tuple(records) for category, records in by_category.items()}
                    for index, by_category in partial.records.items()
                },
            )
            rows.append(
                Row(
                    scene_id=name,
                    agent_id=agent_id,
                    source=source,
                    values=values,
                    run_id=run_id,
                    pool=pool,
                    model_categories=model_categories,
                    config=config,
                    preset=preset,
                )
            )
    return tuple(rows)


@dataclass
class _PartialPool:
    n_gt: dict[str, int]
    records: dict[int, dict[str, list[Record]]]


def _pools(directory: Path, n_thresholds: int) -> dict[OutputKey, _PartialPool]:
    """Per output of the scene's match table: ``n_gt`` per category and the AP records."""
    status_columns = [status_at_column(index) for index in range(n_thresholds)]
    table = read_matches(directory, columns=[*POOL_COLUMNS, *status_columns])
    pools: dict[OutputKey, _PartialPool] = {}
    items = sorted(
        table.to_pylist(),
        key=lambda item: cast(int, item["row"]) if item["row"] is not None else -1,
    )
    for item in items:
        key = (str(item["agent_id"]), str(item["source"]))
        pool = pools.setdefault(key, _PartialPool(n_gt={}, records={}))
        category = str(item["category"])
        if item["kind"] == KIND_GT:
            pool.n_gt.setdefault(category, 0)
            if item["status"] != IGNORED:
                pool.n_gt[category] += 1
        elif item["kind"] == KIND_PREDICTION:
            for index, column in enumerate(status_columns):
                pool.records.setdefault(index, {}).setdefault(category, []).append(
                    (
                        float(cast(float, item["score"])),
                        str(item[column]),
                        int(cast(int, item["time_us"])),
                    )
                )
    return pools


def preset_reference(value: object) -> tuple[str, str] | None:
    """``(id, sha256)`` of a recorded ``preset`` object; ``None`` for null or absent."""
    reference = _dict(value)
    preset_id, digest = reference.get("id"), reference.get("sha256")
    if isinstance(preset_id, str) and isinstance(digest, str):
        return (preset_id, digest)
    return None


def _dict(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in cast(dict[object, object], value).items()}


def _columns(thresholds: Sequence[float]) -> list[str]:
    return [
        *COUNT_KEYS,
        "precision",
        "recall",
        *(c for t in thresholds for c in (ap_column(t), model_ap_column(t))),
        *COOPERATIVE_KEYS,
    ]


def _is_ratio(column: str) -> bool:
    return column in {"precision", "recall"} or "AP@" in column


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _int(value: object) -> int:
    return _count(value) or 0


def _float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def partial_note(predictions_root: Path, rows: Sequence[Row]) -> str | None:
    """``partial: N of M scenes`` when the run's metrics say it stopped early, else None."""
    if not rows:
        return None
    first = rows[0]
    metrics = read_metrics(scene_output_dir(predictions_root, first.run_id, first.scene_id))
    if metrics.get("run_status") != "partial":
        return None
    missing = metrics.get("missing_scenes")
    count = len(cast(Sequence[object], missing)) if isinstance(missing, Sequence) else 0
    evaluated = len({row.scene_id for row in rows})
    return f"partial: {evaluated} of {evaluated + count} scenes"


def _row_config(rows: Sequence[Row]) -> Mapping[str, object]:
    """The evaluation config of a run's rows (one per run, :func:`collect`); empty when unknown."""
    if not rows or rows[0].config is None:
        return {}
    return rows[0].config


def is_legacy(rows: Sequence[Row]) -> bool:
    """True when the run was scored under the v0.1.1 rules (spec A.2, A.12).

    That is a metrics.json that predates the protocol keys, or one that records pooled
    ranking with ego-only ground truth (``protocol: legacy``): the label says the same.
    """
    return protocol_label(rows) == LEGACY_LABEL


def protocol_of(rows: Sequence[Row]) -> tuple[str, str]:
    """``(ranking_scope, gt_scope)`` the run was evaluated under; legacy is pooled, ego-only."""
    config = _row_config(rows)
    return (
        str(config.get("ranking_scope", LEGACY_RANKING_SCOPE)),
        str(config.get("gt_scope", LEGACY_GT_SCOPE)),
    )


LEGACY_LABEL = "legacy (pooled, ego-only)"


def config_protocol_label(config: Mapping[str, object] | None) -> str:
    """The protocol line of one ``metrics.json`` ``config`` object (spec A.2, A.12).

    A config without ``ranking_scope`` or ``gt_scope`` predates them: legacy. So is one
    that records pooled and ego_only (``protocol: legacy``): the same rules, one label, so
    ``eval compare`` sets a v0.1.1 run beside a run scored again under the old rules.
    """
    if config is None or "ranking_scope" not in config or "gt_scope" not in config:
        return LEGACY_LABEL
    ranking = str(config["ranking_scope"])
    gt_scope = str(config["gt_scope"])
    if (ranking, gt_scope) == (LEGACY_RANKING_SCOPE, LEGACY_GT_SCOPE):
        return LEGACY_LABEL
    text = f"ranking {ranking}, ground truth {gt_scope}"
    if gt_scope == "connected_union":
        comm = _float(config.get("comm_range_m"))
        text += f" ({comm:g} m)" if comm is not None else ""
    return text


def protocol_label(rows: Sequence[Row]) -> str:
    """The protocol line printed with every report (spec A.2, A.12)."""
    return config_protocol_label(_row_config(rows))


def protocol_block(rows: Sequence[Row]) -> dict[str, object]:
    """The ``protocol`` object of ``compare.json``: how the compared runs were scored."""
    config = _row_config(rows)
    ranking, gt_scope = protocol_of(rows)
    criterion = config.get("criterion", "iou_bev")
    return {
        "label": protocol_label(rows),
        "legacy": is_legacy(rows),
        "criterion": criterion,
        "iou": "bev" if criterion == "iou_bev" else None,
        "ranking_scope": ranking,
        "gt_scope": gt_scope,
        "comm_range_m": config.get("comm_range_m"),
    }


def preset_line(rows: Sequence[Row]) -> str | None:
    """The ``evaluation preset:`` line of a report, or ``None`` when no scene records one.

    :func:`collect` guarantees one config per run, not one preset: scoring some scenes again
    with ``--scenes`` can leave a run whose scenes name different presets, or name one in
    some scenes only. The line then says so instead of speaking for the first scene.
    """
    found = list(dict.fromkeys(row.preset for row in rows))
    named = [item for item in found if item is not None]
    if not named:
        return None
    if len(found) == 1:
        return reference_line({"id": named[0][0], "sha256": named[0][1]})
    names = ", ".join(
        "none" if item is None else f"{item[0]} sha256 {item[1][:12]}" for item in found
    )
    return (
        f"evaluation preset: mixed ({names}); the scenes of this run were not all scored "
        "under one evaluation preset, so run `coperceive eval run` again over every scene"
    )


# ``kind`` of the compare.json warning for two runs whose evaluation presets differ.
PRESET_WARNING = "evaluation_preset_differs"
_PRESET_DIFFERENCES = {
    "id": "were scored under different evaluation presets",
    "sha256": (
        "record the same evaluation preset id with different hashes, so the locked content "
        "of the preset differs between them"
    ),
    "missing": "do not both record an evaluation preset",
    "mixed": "were not each scored under one evaluation preset",
}


def recorded_presets(rows: Sequence[Row]) -> tuple[tuple[str, str] | None, ...]:
    """The distinct evaluation presets the scenes of one run record, in scene order.

    One entry for a run scored in one go: ``(id, sha256)``, or ``None`` when it records no
    preset. Scoring some scenes again with ``--scenes`` can leave more than one.
    """
    return tuple(dict.fromkeys(row.preset for row in rows))


def run_presets_json(
    runs: Sequence[tuple[str, Sequence[Row]]],
) -> list[dict[str, object]] | None:
    """The ``run_presets`` list of ``compare.json``, or ``None`` when no run records a preset."""
    entries: list[dict[str, object]] = []
    named = False
    for run_id, rows in runs:
        found = recorded_presets(rows)
        named = named or any(item is not None for item in found)
        presets = [None if item is None else {"id": item[0], "sha256": item[1]} for item in found]
        entries.append({"run": run_id, "presets": presets})
    return entries if named else None


def preset_warning(
    a_id: str, a: Sequence[Row], b_id: str, b: Sequence[Row]
) -> dict[str, object] | None:
    """The warning for two runs that differ in evaluation preset id or hash, or ``None``.

    Two runs agree when each records one preset over all its scenes and the two are the
    same id and hash, or when neither records any. Everything else is a difference of kind
    ``id``, ``sha256``, ``missing`` (only one run names a preset) or ``mixed`` (a run whose
    scenes disagree). The returned object is the ``compare.json`` entry; its ``message`` is
    the ``warning:`` line ``eval compare`` prints.
    """
    left, right = recorded_presets(a), recorded_presets(b)
    if left == right and len(left) == 1:
        return None
    if len(left) != 1 or len(right) != 1:
        difference = "mixed"
    elif left[0] is None or right[0] is None:
        difference = "missing"
    else:
        difference = "sha256" if left[0][0] == right[0][0] else "id"
    message = (
        f"warning: runs {a_id!r} and {b_id!r} {_PRESET_DIFFERENCES[difference]} "
        f"({a_id}: {_presets_text(left)}; {b_id}: {_presets_text(right)}); the differences "
        "below include the effect of that. To compare like with like, run "
        "`coperceive eval run --preset <id>` again on both runs with one evaluation preset"
    )
    return {
        "kind": PRESET_WARNING,
        "runs": [a_id, b_id],
        "difference": difference,
        "message": message,
    }


# ``kind`` of the compare.json warnings for two runs whose scenes were prepared differently.
SCENE_WARNING = "scene_preparation_differs"
_NAMED_SCENES = 5  # a warning names this many scenes and counts the rest


def scene_preparation(metrics: Mapping[str, object]) -> dict[str, object]:
    """What one ``metrics.json`` records of its scene: the fingerprints ``scored_on`` and
    ``boxes_from``, without those it does not know."""
    recorded = _dict(metrics.get("scene_preparation"))
    return {key: value for key, value in recorded.items() if isinstance(value, dict)}


def recorded_preparations(
    scenes_root: Path, predictions_root: Path, run_id: str
) -> dict[str, dict[str, object]]:
    """:func:`scene_preparation` of every scene :func:`collect` reads."""
    recorded: dict[str, dict[str, object]] = {}
    for scene_dir in scene_directories(scenes_root):
        directory = scene_output_dir(predictions_root, run_id, scene_dir.name)
        if (directory / METRICS_FILE).is_file():
            recorded[scene_dir.name] = scene_preparation(read_metrics(directory))
    return recorded


def scene_warnings(
    a_id: str,
    a: Mapping[str, Mapping[str, object]],
    b_id: str,
    b: Mapping[str, Mapping[str, object]],
) -> list[dict[str, object]]:
    """The warnings for two runs whose common scenes were not the same when they were scored or
    when the boxes were computed. ``a`` and ``b`` hold :func:`scene_preparation` per scene.

    ``difference`` is ``scored_on`` (the scene a run was scored on, labels included),
    ``boxes_from`` (the sensor data the boxes were computed from) or ``unrecorded`` (only one of
    the two runs records the one or the other). What neither records is not mentioned. Each
    entry has the form of :func:`preset_warning`'s.
    """
    scored: list[str] = []
    rescorable: list[str] = []
    computed: list[str] = []
    one_sided: list[str] = []
    for scene_id in sorted(a.keys() & b.keys()):
        left, right = a[scene_id], b[scene_id]
        both = left.keys() & right.keys()
        if left.keys() != right.keys():
            one_sided.append(scene_id)
        if "scored_on" in both and left["scored_on"] != right["scored_on"]:
            scored.append(scene_id)
            # eval run refuses boxes of another preparation, so it is advice only where the
            # labels alone differ or where the boxes do not say from what they were computed.
            boxes_known = "boxes_from" in left or "boxes_from" in right
            if not boxes_known or _sensors(left, "scored_on") == _sensors(right, "scored_on"):
                rescorable.append(scene_id)
        if "boxes_from" in both and _sensors(left, "boxes_from") != _sensors(right, "boxes_from"):
            computed.append(scene_id)
    advice = ""
    if rescorable:
        which = "" if rescorable == scored else f" for {_scenes_text(rescorable)}"
        again = f"run `coperceive eval run` again on both runs{which}"
        advice = f". To compare like with like, {again}"
    runs = f"warning: runs {a_id!r} and {b_id!r}"
    found = (
        (
            "scored_on",
            scored,
            f"{runs} were scored on different preparations of {_scenes_text(scored)}; the "
            f"differences below include the effect of that{advice}",
        ),
        (
            "boxes_from",
            computed,
            f"{runs} computed their boxes from different preparations of "
            f"{_scenes_text(computed)}, so the differences below are not those of the models "
            "alone. To compare like with like, run the model of the older run again with --force "
            "and score it again",
        ),
        (
            "unrecorded",
            one_sided,
            f"{runs} do not both record the preparation of {_scenes_text(one_sided)} that they "
            "were scored on or computed their boxes from, so it is not known whether it was the "
            "same for both",
        ),
    )
    return [
        {"kind": SCENE_WARNING, "runs": [a_id, b_id], "difference": kind, "message": message}
        for kind, scenes, message in found
        if scenes
    ]


def _sensors(recorded: Mapping[str, object], key: str) -> object:
    return _dict(recorded[key]).get("sensors")


def _scenes_text(scenes: Sequence[str]) -> str:
    named = ", ".join(repr(scene_id) for scene_id in scenes[:_NAMED_SCENES])
    more = len(scenes) - _NAMED_SCENES
    what = "scene" if len(scenes) == 1 else "scenes"
    return f"{what} {named}" + (f" and {more} more" if more > 0 else "")


def _presets_text(found: Sequence[tuple[str, str] | None]) -> str:
    return ", ".join(
        "no evaluation preset" if item is None else f"{item[0]} sha256 {item[1][:12]}"
        for item in found
    )


def config_note(a_id: str, a: Sequence[Row], b_id: str, b: Sequence[Row]) -> str | None:
    """One line naming the config keys on which two evaluated runs differ, or ``None``.

    A delta between two runs is a model difference only when both were judged by
    the same rules. :func:`collect` guarantees one config per run, so the first row
    of each speaks for it. Values are printed as JSON (``null``, ``50.0``).
    """
    left = a[0].config if a else None
    right = b[0].config if b else None
    if left is None or right is None or left == right:
        return None
    differences = [
        f"{key}: {json.dumps(left.get(key))} vs {json.dumps(right.get(key))}"
        for key in sorted(set(left) | set(right))
        if left.get(key) != right.get(key)
    ]
    return (
        f"note: runs {a_id!r} and {b_id!r} were evaluated with different configs "
        f"({'; '.join(differences)}); the differences below include the effect of that"
    )


def outputs_of(rows: Sequence[Row]) -> list[OutputKey]:
    """The ``(agent_id, source)`` outputs of ``rows`` in first-appearance order."""
    return list(dict.fromkeys(row.output for row in rows))


def pooled_ap(
    rows: Sequence[Row], thresholds: Sequence[float]
) -> dict[str, dict[str, float | None]]:
    """§Metrics, Pooled AP: per threshold key, per category, the AP of the pooled curve.

    The categories are the union over the rows' pools. For each, the records of
    every row are concatenated in row order (scenes in name order, then
    ``boxes.parquet`` order) and ``n_gt`` is summed; one
    :func:`~coperceive.evaluation.metrics.average_precision` walk gives the value,
    ``None`` when the pooled ``n_gt`` is 0. Rows without a pool add nothing.

    The walk visits the records in one documented order, which no file order can
    change across outputs (spec A.8). Under ``per_frame``: scene, then time, then
    score (highest first), then ``agent_id``, then ``source``, then ``boxes.parquet``
    row order. Under ``pooled``: score (highest first), then scene, ``agent_id``,
    ``source`` and row order. For one output this is the order of A.5.
    """
    pooled_rows = [row for row in rows if row.pool is not None]
    pools = [row.pool for row in pooled_rows if row.pool is not None]
    per_frame = bool(pools) and pools[0].ranking_scope == "per_frame"
    categories = sorted({category for pool in pools for category in pool.categories})
    table: dict[str, dict[str, float | None]] = {}
    for index, threshold in enumerate(thresholds):
        per_category: dict[str, float | None] = {}
        for category in categories:
            keyed: list[tuple[tuple[object, ...], float, str]] = []
            n_gt = 0
            for row in pooled_rows:
                pool = row.pool
                assert pool is not None
                records = pool.records.get(index, {}).get(category, ())
                for k, (score, status, time_us) in enumerate(records):
                    output = (row.scene_id, row.agent_id, row.source)
                    key = (
                        (output[0], time_us, -score, output[1], output[2], k)
                        if per_frame
                        else (-score, *output, k)
                    )
                    keyed.append((key, score, status))
                n_gt += pool.n_gt.get(category, 0)
            keyed.sort(key=lambda item: item[0])
            walk = [(score, status) for _key, score, status in keyed]
            per_category[category] = average_precision(walk, n_gt, presorted=True)
        table[threshold_key(threshold)] = per_category
    return table


def aggregate(rows: Sequence[Row], thresholds: Sequence[float]) -> dict[str, object]:
    """Sums of the counts, precision and recall from the sums, and the pooled ``AP@<t>``.

    Each ``AP@<t>`` is the mean of :func:`pooled_ap` over the categories that have
    a value, ``None`` when none has. A count a row lacks adds 0. ``gt``,
    ``predictions``, ``tp``, ``fp`` and ``miss`` are summed over every row;
    ``recovered`` and ``lost_by_fusion`` once per scene and agent.
    """
    out: dict[str, object] = {}
    for column in COUNT_KEYS:
        out[column] = sum(_int(row.values.get(column)) for row in rows)
    # ``recovered`` and ``lost_by_fusion`` compare an agent's ``single`` and ``fused``
    # outputs box by box and are stored on every output of that agent (§Cooperative
    # views). They are taken once per scene and agent: summing them per output would
    # count each box as many times as the agent has outputs.
    once_per_agent: dict[tuple[str, str, str], Row] = {}
    for row in rows:
        once_per_agent.setdefault((row.run_id, row.scene_id, row.agent_id), row)
    for column in COOPERATIVE_KEYS:
        out[column] = sum(_int(row.values.get(column)) for row in once_per_agent.values())
    tp, fp, gt = _int(out["tp"]), _int(out["fp"]), _int(out["gt"])
    out["precision"] = None if tp + fp == 0 else tp / (tp + fp)
    out["recall"] = None if gt == 0 else tp / gt
    pooled = pooled_ap(rows, thresholds)
    model_categories = {c for row in rows for c in row.model_categories}
    for threshold in thresholds:
        per_category = pooled[threshold_key(threshold)]
        values = [v for v in per_category.values() if v is not None]
        out[ap_column(threshold)] = mean_ap(values)
        model = [v for c, v in per_category.items() if c in model_categories and v is not None]
        out[model_ap_column(threshold)] = mean_ap(model)
    return out


def _cell(column: str, value: object) -> str:
    if _is_ratio(column):
        number = _float(value)
        return MISSING if number is None else f"{number:.3f}"
    count = _count(value)
    return MISSING if count is None else str(count)


def _delta_cell(column: str, a: object, b: object) -> str:
    if _is_ratio(column):
        left, right = _float(a), _float(b)
        if left is None or right is None:
            return MISSING
        return f"{right - left:+.3f}"
    left_count, right_count = _count(a), _count(b)
    if left_count is None or right_count is None:
        return MISSING
    return f"{right_count - left_count:+d}"


def _table(header: Sequence[str], lines: Sequence[Sequence[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join(" --- " for _ in header) + "|"]
    for line in lines:
        out.append("| " + " | ".join(line) + " |")
    return "\n".join(out) + "\n"


def _of_output(rows: Sequence[Row], output: OutputKey) -> list[Row]:
    return [row for row in rows if row.output == output]


def render_report(rows: Sequence[Row], thresholds: Sequence[float]) -> str:
    """The two Markdown tables of §``metrics.json``'s last paragraph.

    The main table: one line per row, one ``all`` line per output (its scenes
    pooled) and the ``all`` line over everything. Then, after a blank line, the
    pooled AP per class: ``agent``, ``source``, ``class`` and one ``AP@<t>`` per
    threshold, per output and then for ``all``.
    """
    columns = _columns(thresholds)
    lines: list[list[str]] = []
    for row in rows:
        lines.append(
            [row.scene_id, row.agent_id, row.source]
            + [_cell(column, row.values.get(column)) for column in columns]
        )
    for output in outputs_of(rows):
        total = aggregate(_of_output(rows, output), thresholds)
        lines.append([AGGREGATE_LABEL, *output] + [_cell(c, total.get(c)) for c in columns])
    total = aggregate(rows, thresholds)
    lines.append([AGGREGATE_LABEL, "", ""] + [_cell(c, total.get(c)) for c in columns])
    criterion = criterion_of(rows)
    main = _table(labelled(["scene", "agent", "source", *columns], criterion), lines)

    class_lines: list[list[str]] = []
    for output in outputs_of(rows):
        class_lines.extend(_class_lines(list(output), _of_output(rows, output), thresholds))
    class_lines.extend(_class_lines([AGGREGATE_LABEL, ""], rows, thresholds))
    preset = preset_line(rows)
    head = f"protocol: {protocol_label(rows)}\n" + (f"{preset}\n" if preset else "") + "\n"
    return head + main + "\n" + _table(labelled(_class_header(thresholds), criterion), class_lines)


def overlap_tag(criterion: object) -> str:
    """The label of spec A.12: every AP of ``iou_bev`` is a bird's-eye-view AP."""
    return "(BEV)" if criterion in (None, "iou_bev") else "m (centre)"


def labelled(header: Sequence[str], criterion: object) -> list[str]:
    """``mAP@0.5 all`` → ``mAP@0.5 (BEV) all``, ``AP@0.5`` → ``AP@0.5 (BEV)`` (spec A.12)."""
    tag = overlap_tag(criterion)
    out: list[str] = []
    for cell in header:
        match = re.match(r"^(m?AP@[0-9.]+)( .*)?$", cell)
        out.append(f"{match.group(1)} {tag}{match.group(2) or ''}" if match else cell)
    return out


def criterion_of(rows: Sequence[Row]) -> object:
    """The criterion the rows were evaluated with (``iou_bev`` when unknown)."""
    return _row_config(rows).get("criterion", "iou_bev")


def _class_header(thresholds: Sequence[float]) -> list[str]:
    return ["agent", "source", "class", *(class_ap_column(t) for t in thresholds)]


def _class_lines(
    label: Sequence[str], rows: Sequence[Row], thresholds: Sequence[float]
) -> list[list[str]]:
    pooled = pooled_ap(rows, thresholds)
    categories = sorted({c for per_category in pooled.values() for c in per_category})
    return [
        [*label, category]
        + [_cell("AP@", pooled[threshold_key(t)].get(category)) for t in thresholds]
        for category in categories
    ]


def _class_delta_lines(
    label: Sequence[str],
    rows_a: Sequence[Row],
    rows_b: Sequence[Row],
    thresholds: Sequence[float],
) -> list[list[str]]:
    pooled_a = pooled_ap(rows_a, thresholds)
    pooled_b = pooled_ap(rows_b, thresholds)
    categories = sorted(
        {c for per_category in (*pooled_a.values(), *pooled_b.values()) for c in per_category}
    )
    return [
        [*label, category]
        + [
            _delta_cell(
                "AP@",
                pooled_a[threshold_key(t)].get(category),
                pooled_b[threshold_key(t)].get(category),
            )
            for t in thresholds
        ]
        for category in categories
    ]


def render_compare(
    rows_a: Sequence[Row], rows_b: Sequence[Row], thresholds: Sequence[float]
) -> str:
    """The same tables with ``b − a`` deltas over every row of either run.

    ``a``'s rows come first in ``a``'s order, then the rows only ``b`` has. A row
    the other run lacks shows ``n/a`` in every cell, as does a ratio that is
    ``null`` on either side. The ``all`` lines (one per output, one over every
    output) are the deltas of the two pooled aggregates over the shared rows
    only, so an output with no shared row is ``n/a`` throughout. A footer under
    the main table counts the rows: ``rows: <n> shared, <n> only in <a>, <n>
    only in <b>``, naming the runs by the rows' ``run_id`` (``a`` and ``b`` when
    the rows carry none). The per-class table follows, over the shared rows.
    """
    columns = _columns(thresholds)
    missing = [MISSING] * len(columns)
    by_key_a = {row.key: row for row in rows_a}
    by_key_b = {row.key: row for row in rows_b}
    shared_a: list[Row] = []
    shared_b: list[Row] = []
    lines: list[list[str]] = []
    for row in rows_a:
        other = by_key_b.get(row.key)
        if other is None:
            lines.append([row.scene_id, row.agent_id, row.source, *missing])
            continue
        shared_a.append(row)
        shared_b.append(other)
        lines.append(
            [row.scene_id, row.agent_id, row.source]
            + [_delta_cell(c, row.values.get(c), other.values.get(c)) for c in columns]
        )
    only_b = [row for row in rows_b if row.key not in by_key_a]
    lines.extend([row.scene_id, row.agent_id, row.source, *missing] for row in only_b)
    shared_outputs = set(outputs_of(shared_a))
    for output in outputs_of([*rows_a, *rows_b]):
        if output not in shared_outputs:
            lines.append([AGGREGATE_LABEL, *output, *missing])
            continue
        total_a = aggregate(_of_output(shared_a, output), thresholds)
        total_b = aggregate(_of_output(shared_b, output), thresholds)
        lines.append(
            [AGGREGATE_LABEL, *output]
            + [_delta_cell(c, total_a.get(c), total_b.get(c)) for c in columns]
        )
    total_a = aggregate(shared_a, thresholds)
    total_b = aggregate(shared_b, thresholds)
    lines.append(
        [AGGREGATE_LABEL, "", ""]
        + [_delta_cell(c, total_a.get(c), total_b.get(c)) for c in columns]
    )
    criterion = criterion_of(rows_a or rows_b)
    main = _table(labelled(["scene", "agent", "source", *columns], criterion), lines)
    footer = (
        f"rows: {len(shared_a)} shared, {len(rows_a) - len(shared_a)} only in "
        f"{_run_label(rows_a, 'a')}, {len(only_b)} only in {_run_label(rows_b, 'b')}\n"
    )

    class_lines: list[list[str]] = []
    for output in outputs_of(shared_a):
        class_lines.extend(
            _class_delta_lines(
                list(output),
                _of_output(shared_a, output),
                _of_output(shared_b, output),
                thresholds,
            )
        )
    class_lines.extend(_class_delta_lines([AGGREGATE_LABEL, ""], shared_a, shared_b, thresholds))
    protocol = f"protocol: {protocol_label(rows_a or rows_b)}\n\n"
    class_table = _table(labelled(_class_header(thresholds), criterion), class_lines)
    return protocol + main + footer + "\n" + class_table


def _run_label(rows: Sequence[Row], fallback: str) -> str:
    """The ``run_id`` the rows carry, or ``fallback`` when none does."""
    return next((row.run_id for row in rows if row.run_id), fallback)
