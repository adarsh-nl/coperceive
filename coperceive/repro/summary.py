# SPDX-License-Identifier: Apache-2.0
"""``results.summary`` of a capsule: the pooled lines of ``coperceive eval report``, as rows.

The summary is built from the run folder alone (each scene's ``metrics.json`` and
``matches.parquet`` under ``<predictions>/<run_id>``), with the code ``eval report`` uses
(:func:`~coperceive.evaluation.report.aggregate` and
:func:`~coperceive.evaluation.report.pooled_ap`). ``repro check`` builds it again the same
way and compares: the counts must be equal, and every ratio and AP value equal within
:data:`AP_TOLERANCE`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.config import threshold_key
from coperceive.evaluation.evaluate import METRICS_FILE, read_metrics
from coperceive.evaluation.report import (
    COOPERATIVE_KEYS,
    COUNT_KEYS,
    Row,
    aggregate,
    ap_column,
    collect_scored,
    model_ap_column,
    outputs_of,
    pooled_ap,
    protocol_of,
    scored_scenes,
)
from coperceive.repro.schema import ReproError

#: How far apart a ratio or an AP value of a summary may be from the value built again from
#: the same run folder. The values are a deterministic function of the match files (the
#: pooled walk visits records in one documented order and the class mean uses ``math.fsum``),
#: and a JSON number reads back as the float that was written, so the same files and the
#: same code give the same value exactly. The tolerance only leaves room for another release
#: of the scoring code that adds the same numbers in another order, which moves a value by a
#: few units in the 16th digit; any real change of a match file moves an AP by far more.
AP_TOLERANCE = 1e-9
ROW_COUNTS = (*COUNT_KEYS, *COOPERATIVE_KEYS)


def build_summary(predictions_root: Path, run_id: str) -> dict[str, object] | None:
    """The ``results.summary`` of the run, or ``None`` when no scene of it scores an output.

    One row for each output (``agent_id``, ``source``) in the order ``eval report`` lists
    them, then one row with both ``null`` for every output pooled. ``scenes_evaluated`` is
    the number of scored scenes, a scene whose ``metrics.json`` lists no output included. A
    ``ReproError`` names what cannot be read and what to do.
    """
    try:
        scenes = scored_scenes(predictions_root, run_id)
        rows = collect_scored(predictions_root, run_id)
    except (CoperceiveError, OSError, ValueError) as error:
        raise ReproError(
            f"The scores of run {run_id} cannot be read again ({error}). Score the run again "
            "with coperceive eval run, then export or check the capsule."
        ) from None
    if not rows:
        return None
    thresholds = cast(Sequence[float], rows[0].values.get("thresholds", ()))
    if not thresholds:
        raise ReproError(
            f"The evaluation config of run {run_id} lists no threshold, so it has no AP to "
            "summarise. Score the run again with coperceive eval run."
        )
    config = rows[0].config or {}
    ranking, gt_scope = protocol_of(rows)
    summary_rows = [
        _row(output, [row for row in rows if row.output == output], thresholds)
        for output in outputs_of(rows)
    ]
    summary_rows.append(_row(None, rows, thresholds))
    return {
        "source": "coperceive eval run",
        "criterion": config.get("criterion", "iou_bev"),
        "ranking_scope": ranking,
        "gt_scope": gt_scope,
        "run_status": _run_status(predictions_root, run_id, scenes),
        "scenes_evaluated": len(scenes),
        "rows": summary_rows,
    }


def _row(
    output: tuple[str, str] | None, rows: Sequence[Row], thresholds: Sequence[float]
) -> dict[str, object]:
    totals = aggregate(rows, thresholds)
    pooled = pooled_ap(rows, thresholds)
    scores: list[dict[str, object]] = []
    for threshold in thresholds:
        per_class = pooled[threshold_key(threshold)]
        scores.append(
            {
                "threshold": float(threshold),
                "map_all": totals[ap_column(threshold)],
                "map_model": totals[model_ap_column(threshold)],
                "classes": [
                    {"category": category, "ap": per_class[category]}
                    for category in sorted(per_class)
                ],
            }
        )
    agent, source = (None, None) if output is None else output
    return {
        "agent_id": agent,
        "source": source,
        **{name: totals[name] for name in ROW_COUNTS},
        "precision": totals["precision"],
        "recall": totals["recall"],
        "scores": scores,
    }


def _run_status(predictions_root: Path, run_id: str, scenes: Sequence[str]) -> str:
    """``complete`` or ``partial``, as every scored scene's ``metrics.json`` records it."""
    found: set[object] = set()
    for scene_id in scenes:
        metrics = read_metrics(predictions_root / run_id / scene_id)
        found.add(metrics.get("run_status"))
    if len(found) != 1 or not found <= {"complete", "partial"}:
        raise ReproError(
            f"The scenes of run {run_id} do not all record one run status in their "
            f"{METRICS_FILE} (complete or partial). Score the run again over every scene with "
            "coperceive eval run."
        )
    return cast(str, found.pop())


def summary_problems(
    summary: Mapping[str, object], predictions_root: Path, run_id: str
) -> list[str]:
    """How ``summary`` differs from the summary built again from the run folder: the first
    difference, as one message that names the row and the field. Empty means it matches."""
    run_dir = predictions_root / run_id
    try:
        scenes = len(scored_scenes(predictions_root, run_id))
    except (CoperceiveError, OSError) as error:
        return [str(error)]
    if summary.get("scenes_evaluated") != scenes:
        return [
            f"results.summary says {summary.get('scenes_evaluated')} scenes were scored, but "
            f"{scenes} scenes under {run_dir} have a {METRICS_FILE}. Check the capsule "
            "against the run it was exported from, or export it again."
        ]
    try:
        rebuilt = build_summary(predictions_root, run_id)
    except ReproError as error:
        return [str(error)]
    if rebuilt is None:
        return [f"results.summary states scores, but no scene under {run_dir} scores an output."]
    for key in ("criterion", "ranking_scope", "gt_scope", "run_status"):
        if summary.get(key) != rebuilt[key]:
            return [
                f"results.summary.{key} is {summary.get(key)}, but the scenes' {METRICS_FILE} "
                f"files under {run_dir} say {rebuilt[key]}. The run was scored again after the "
                "capsule was written, or this is another run; export the capsule again."
            ]
    expected = {_key(row): row for row in cast(list[dict[str, object]], rebuilt["rows"])}
    seen: set[tuple[object, object]] = set()
    for item in _rows(summary):
        key = _key(item)
        if key in seen:
            return [
                f"results.summary lists the row for {_label(key)} more than once. A summary has "
                "one row for each output and one for all of them pooled; export the capsule "
                "again."
            ]
        seen.add(key)
        if key not in expected:
            return [
                f"results.summary has counts for {_label(key)}, an output that the scenes' "
                f"{METRICS_FILE} files under {run_dir} do not score. The capsule belongs to "
                "another run, or was edited; export the capsule again."
            ]
        problem = _row_problem(item, expected[key], _label(key), run_dir)
        if problem is not None:
            return [problem]
    missing = [key for key in expected if key not in seen]
    if missing:
        labels = sorted(_label(key) for key in missing)
        return [
            f"results.summary has no row for {', '.join(labels)}, which the scenes' "
            f"{METRICS_FILE} files under {run_dir} score. A summary lists every output and "
            "all of them pooled; export the capsule again."
        ]
    return []


def _row_problem(
    row: Mapping[str, object], expected: Mapping[str, object], label: str, run_dir: Path
) -> str | None:
    for name in ROW_COUNTS:
        if row.get(name) != expected[name]:
            return (
                f"results.summary counts for {label} do not match the scenes' {METRICS_FILE} "
                f"files under {run_dir} ({name} differs). The run was scored again after the "
                "capsule was written, or this is another run; export the capsule again."
            )
    for name in ("precision", "recall"):
        if not _close(row.get(name), expected[name]):
            return _value_problem(f"{name} of {label}", row.get(name), expected[name], run_dir)
    scores = _list(row.get("scores"))
    wanted = cast(list[dict[str, object]], expected["scores"])
    if [_object(item).get("threshold") for item in scores] != [
        item["threshold"] for item in wanted
    ]:
        return (
            f"results.summary scores for {label} are not at the thresholds of the evaluation "
            f"config under {run_dir}. Export the capsule again."
        )
    for item, target in zip(scores, wanted, strict=True):
        score = _object(item)
        where = f"{label} at threshold {target['threshold']}"
        for name in ("map_all", "map_model"):
            if not _close(score.get(name), target[name]):
                return _value_problem(f"{name} of {where}", score.get(name), target[name], run_dir)
        classes = [_object(entry) for entry in _list(score.get("classes"))]
        target_classes = cast(list[dict[str, object]], target["classes"])
        if [entry.get("category") for entry in classes] != [
            entry["category"] for entry in target_classes
        ]:
            return (
                f"results.summary lists other classes for {where} than the scenes' match files "
                f"under {run_dir} score. Export the capsule again."
            )
        for entry, goal in zip(classes, target_classes, strict=True):
            if not _close(entry.get("ap"), goal["ap"]):
                what = f"AP of {entry.get('category')} for {where}"
                return _value_problem(what, entry.get("ap"), goal["ap"], run_dir)
    return None


def _value_problem(what: str, found: object, expected: object, run_dir: Path) -> str:
    return (
        f"results.summary gives {found} as the {what}, but the scenes' match files under "
        f"{run_dir} give {expected} (the values may differ by at most {AP_TOLERANCE:g}). The "
        "run was scored again after the capsule was written, or this is another run; export "
        "the capsule again."
    )


def _close(found: object, expected: object) -> bool:
    """Equal within :data:`AP_TOLERANCE`; ``null`` only matches ``null``."""
    if found is None or expected is None:
        return found is None and expected is None
    if isinstance(found, bool) or not isinstance(found, (int, float)):
        return False
    return abs(float(found) - float(cast(float, expected))) <= AP_TOLERANCE


def _key(row: Mapping[str, object]) -> tuple[object, object]:
    return (row.get("agent_id"), row.get("source"))


def _label(key: tuple[object, object]) -> str:
    return "all outputs" if key == (None, None) else f"{key[0]} {key[1]}"


def _rows(summary: Mapping[str, object]) -> list[Mapping[str, object]]:
    return [_object(item) for item in _list(summary.get("rows"))]


def _list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _object(value: object) -> Mapping[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}
