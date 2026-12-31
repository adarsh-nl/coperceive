# SPDX-License-Identifier: Apache-2.0
"""``coperceive model curve``: the curve file of one training run, thinned to a number of
points that a chart or a terminal can show (docs/spec/training-curve.md, "Reading it").

The file is read once and closed again, also while the training goes on writing it: a last
line that is not written to its end is left out, and a file whose first line is not complete
yet means that there is no curve so far. Nothing is averaged: every point shown is a point of
the file. Of a long training each equal part of the steps keeps its lowest and its highest
value, and the first and the last point stay, so the best validation value always stays too. A
value that is not a finite number keeps a place between the points around it, so that a line
drawn through the points has a gap there.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from typing import cast

from coperceive.models.curve import CURVE_FILE, MAX_TERMS, Curve, CurvePoint, read_curve
from coperceive.models.package import validation_values
from coperceive.models.spec import TrainCurve

CURVE_VIEW_FORMAT = "coperceive-training-curve-view"
CURVE_VIEW_VERSION = 1
DEFAULT_POINTS = 500
MIN_POINTS, MAX_POINTS = 10, 5000
# A first line longer than this is no header that is still being written.
_HEADER_BYTES = 64 * 1024


def curve_view(
    run_dir: Path, run_id: str, plugin: str, spec: TrainCurve, limit: int = DEFAULT_POINTS
) -> dict[str, object]:
    """The curve of the training run in ``run_dir`` as one JSON document without a path, with
    at most ``limit`` training points and ``limit`` validation points, and with the training
    values of at most ``MAX_TERMS`` names."""
    path = run_dir / CURVE_FILE
    curve = read_curve(path) if _has_first_line(path) else None
    read = curve or Curve(header={}, points=(), skipped=0, truncated=False)
    train = [point for point in read.points if point.kind == "train"]
    validation = [point for point in read.points if point.kind == "validation"]
    metric, names = spec.validation_metric, _train_names(train)
    value, shown = next(iter(names), None), names[:MAX_TERMS]
    longest = max((point.iteration or 0 for point in train), default=0)
    model = read.header.get("model")
    return {
        "format": CURVE_VIEW_FORMAT,
        "format_version": CURVE_VIEW_VERSION,
        "run_id": run_id,
        "plugin": plugin,
        "model": model if isinstance(model, str) else None,
        "curve_file": curve is not None,
        "value": value,
        "metric": metric,
        "better": spec.better,
        "has_validation": spec.validation_line is not None,
        "train_points": len(train),
        "validation_points": len(validation),
        "train": [
            {
                "position": round(_position(point, longest), 6),
                "epoch": point.epoch,
                "iteration": point.iteration,
                "of": point.of,
                "elapsed_s": point.elapsed_s,
                "values": {name: point.values[name] for name in shown if name in point.values},
            }
            for point in thin(train, value or "", limit)
        ],
        "validation": [
            {
                "epoch": point.epoch,
                "elapsed_s": point.elapsed_s,
                "value": point.values.get(metric),
            }
            for point in thin(validation, metric, limit)
        ],
        "best_epoch": _best_epoch(validation, metric, spec.better),
        "train_not_finite": len(_not_finite(train, value or "")),
        "validation_not_finite": len(_not_finite(validation, metric)),
        "names_left_out": len(names) - len(shown),
        "skipped": read.skipped,
        "truncated": read.truncated,
    }


def thin(points: Sequence[CurvePoint], name: str, limit: int) -> list[CurvePoint]:
    """At most ``limit`` (10 or more) of ``points``, in their order: all of them when they are
    few enough, else the first, the last, and of each equal part between them the point with
    the lowest and the one with the highest value ``name`` (the earliest of equal ones). Where
    points between two of these have a value that is not finite, the first of them stays too:
    no two points come next to each other that hide one. That can double the points, so the
    parts are then half as many."""
    if len(points) <= limit:
        return list(points)
    gaps = _not_finite(points, name)
    kept = {0, len(points) - 1}
    inner, parts = len(points) - 2, (limit - 3) // 4 if gaps else (limit - 2) // 2
    for part in range(parts):
        found = [
            (number, index)
            for index in range(1 + part * inner // parts, 1 + (part + 1) * inner // parts)
            if (number := points[index].values.get(name)) is not None
        ]
        if found:
            kept.add(min(found)[1])
            kept.add(min(found, key=lambda item: (-item[0], item[1]))[1])
    for start, end in pairwise(sorted(kept)):
        after = bisect_right(gaps, start)
        if after < len(gaps) and gaps[after] < end:
            kept.add(gaps[after])
    return [points[index] for index in sorted(kept)]


def _not_finite(points: Sequence[CurvePoint], name: str) -> list[int]:
    """Where ``points`` have the value ``name`` as one that is not a finite number. A point
    without that value at all is not among them."""
    return [
        index
        for index, point in enumerate(points)
        if name in point.values and point.values[name] is None
    ]


def view_lines(view: Mapping[str, object]) -> list[str]:
    """What the command prints without ``--json``: the counts, then one line per point."""
    if not view["curve_file"]:
        return [f"run {view['run_id']}: no curve yet: the training has written no point"]
    train = cast(Sequence[Mapping[str, object]], view["train"])
    validation = cast(Sequence[Mapping[str, object]], view["validation"])
    value, metric = str(view["value"]), str(view["metric"])
    lines = [
        f"run {view['run_id']}: {len(train)} of {view['train_points']} training points, "
        f"{len(validation)} of {view['validation_points']} validation points"
    ]
    if view["truncated"]:
        lines.append("the curve file stopped at its size limit: later points are missing")
    if train:
        lines.append(f"epoch  step      training {value}")
    for point in train:
        values = cast(Mapping[str, object], point["values"])
        number = _text(values[value]) if value in values else "none"
        lines.append(f"{point['epoch']!s:>5}  {point['iteration']!s:<8}  {number}")
    if validation:
        lines.append(f"epoch  validation {metric} ({view['better']} is better)")
    for point in validation:
        best = "  best" if point["epoch"] == view["best_epoch"] else ""
        lines.append(f"{point['epoch']!s:>5}  {_text(point['value'])}{best}")
    return lines


def _text(value: object) -> str:
    return f"{value:g}" if isinstance(value, float) else "not a finite number"


def _has_first_line(path: Path) -> bool:
    """Whether the curve file is there with its first line written to the end. A first line
    longer than a header can be is left to the reader, which says what is wrong."""
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        start = handle.read(_HEADER_BYTES)
    return b"\n" in start or len(start) == _HEADER_BYTES


def _train_names(points: Sequence[CurvePoint]) -> list[str]:
    """The names of the training values in the order of the file, the one a chart shows first:
    ``loss`` where the points carry it, else the first of the file."""
    names = dict.fromkeys(name for point in points for name in point.values)
    return sorted(names, key=lambda name: name != "loss")


def _position(point: CurvePoint, longest: int) -> float:
    """Where a step lies in epochs: 1.5 is the middle of the second epoch. The steps of an
    epoch are what the log states, else the most steps one epoch of the file has."""
    steps = point.of or longest
    return point.epoch - 1 + min(1.0, (point.iteration or 0) / max(1, steps))


def _best_epoch(points: Sequence[CurvePoint], metric: str, better: str) -> int | None:
    """The epoch of the best validation value, of equal ones the earliest: the rule of
    ``best_checkpoint``, whether or not that epoch has a checkpoint."""
    values = validation_values(points, metric)
    sign = -1.0 if better == "higher" else 1.0
    return min(values, key=lambda epoch: (sign * values[epoch], epoch), default=None)


__all__ = [
    "CURVE_VIEW_FORMAT",
    "CURVE_VIEW_VERSION",
    "DEFAULT_POINTS",
    "MAX_POINTS",
    "MIN_POINTS",
    "curve_view",
    "thin",
    "view_lines",
]
