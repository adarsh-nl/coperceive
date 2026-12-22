# SPDX-License-Identifier: Apache-2.0
"""Two evaluated runs on one scene, box by box (``docs/spec/box-comparison.schema.json``).

For every output both runs have, and every time with a record, the document lists each
ground-truth box with its status in run ``a`` and in run ``b`` and a difference class,
each run's true and false positives, counts per frame and per output, and each run's AP
per distance and occlusion bin.

Nothing is matched here. Statuses are the ones ``eval run`` stored: ``outcomes.json``, or
the match table alone when a scene was evaluated before that file existed, which is the
rule of ``eval compare --from-scores``. The scene itself is never opened, so no point
data is read. The per-bin AP is :func:`coperceive.evaluation.breakdown.build_compare`.

The refusals are those of ``eval compare`` (different threshold lists, different
protocols), applied to the two evaluations of this scene, and the lines it prints beside
its numbers travel in ``notes``. The same text is written for the same input: sorted
keys, no clock, no host name and no path.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from coperceive.evaluation import outcomes
from coperceive.evaluation.breakdown import build_compare
from coperceive.evaluation.evaluate import (
    KIND_GT,
    KIND_PREDICTION,
    METRICS_FILE,
    read_metrics,
    scene_file,
    scene_output_dir,
)
from coperceive.evaluation.matching import BELOW_THRESHOLD, FP, IGNORED, MISS, TP
from coperceive.evaluation.outcomes import OutcomeRecord
from coperceive.evaluation.predictions import (
    PredictionError,
    check_run_id,
    check_scene_id,
    read_run_meta,
)
from coperceive.evaluation.report import Row, config_note, protocol_block, protocol_label

BOX_COMPARISON_FORMAT = "coperceive-box-comparison"
BOX_COMPARISON_VERSION = 1
SIDES = ("a", "b")
ABSENT = "absent"  # a ground-truth row one run's evaluation of the scene does not hold
DIFFERENCES = ("both", "only_a", "only_b", "neither", "excluded")
BREAKDOWNS = ("distance", "occlusion")
RUN_COUNT_KEYS = ("tp", "fp", "miss", "ignored_gt", "ignored_predictions", "below_threshold")

Output = tuple[str, str]
Records = Sequence[OutcomeRecord]


def difference(status_a: str, status_b: str) -> str:
    """The difference class of one ground-truth box from its status in each run.

    ``both``, ``only_a``, ``only_b`` and ``neither`` say which run found the box (``tp``)
    and which missed it (``miss``). A box that either run ignored, or that one run's
    evaluation does not hold, is ``excluded``: one side gives no verdict to compare.
    """
    found = {TP: True, MISS: False}
    if status_a not in found or status_b not in found:
        return "excluded"
    if found[status_a]:
        return "both" if found[status_b] else "only_a"
    return "only_b" if found[status_b] else "neither"


def preset_note(a_id: str, a: Sequence[Row], b_id: str, b: Sequence[Row]) -> str | None:
    """One line when the two evaluations record different evaluation presets, else ``None``.

    One small function with the arguments of
    :func:`coperceive.evaluation.report.config_note`. The caller uses only the returned
    line, so a shared helper for the preset warning of ``eval compare`` can take this
    function's place with one changed line there: if that helper returns more than a
    line, the caller takes its message text.
    """
    left = a[0].preset if a else None
    right = b[0].preset if b else None
    if left == right:
        return None
    names = " vs ".join(
        "none" if item is None else f"{item[0]} sha256 {item[1][:12]}" for item in (left, right)
    )
    return (
        f"warning: runs {a_id!r} and {b_id!r} record different evaluation presets ({names}); "
        "to compare like with like, score both with `coperceive eval run --preset <id>` "
        "under one evaluation preset"
    )


def build_box_comparison(
    predictions_root: Path,
    scene_id: str,
    run_a: str,
    run_b: str,
    *,
    distance_edges: Sequence[float] = outcomes.DEFAULT_DISTANCE_EDGES,
    visibility_edges: Sequence[float] = outcomes.DEFAULT_VISIBILITY_EDGES,
) -> dict[str, object]:
    """The box comparison of ``run_a`` (side ``a``) and ``run_b`` (side ``b``) on one scene.

    Raises :class:`PredictionError` with the sentence of ``eval compare`` when the two
    evaluations have different threshold lists or protocols, and when a run or its
    evaluation of the scene is missing. Every id is checked before a path is built.
    """
    check_scene_id(scene_id)
    run_ids = {"a": check_run_id(run_a), "b": check_run_id(run_b)}
    headers: dict[str, Row] = {}
    stopped: dict[str, str | None] = {}
    records: dict[str, tuple[OutcomeRecord, ...]] = {}
    origins: dict[str, str] = {}
    for side in SIDES:
        read_run_meta(predictions_root, run_ids[side])
        directory = scene_output_dir(predictions_root, run_ids[side], scene_id)
        if not (directory / METRICS_FILE).is_file():
            raise PredictionError(
                f"run {run_ids[side]!r} has no evaluation of scene {scene_id!r} (no "
                f"{METRICS_FILE}); run `coperceive eval run {run_ids[side]}` first"
            )
        metrics = read_metrics(directory)
        headers[side] = _header(run_ids[side], scene_id, metrics)
        stopped[side] = _partial_line(directory, run_ids[side], metrics)
        records[side], origins[side] = scene_records(directory, run_ids[side], scene_id)
    first, second = [headers["a"]], [headers["b"]]
    thresholds = cast(tuple[float, ...], headers["a"].values["thresholds"])
    other = cast(tuple[float, ...], headers["b"].values["thresholds"])
    if other != thresholds:
        raise PredictionError(
            f"run {run_b!r} thresholds {list(other)} differ from {run_a!r} {list(thresholds)}"
        )
    if protocol_label(second) != protocol_label(first):
        raise PredictionError(
            f"runs {run_a!r} and {run_b!r} were evaluated under different protocols "
            f"({protocol_label(first)} vs {protocol_label(second)}), so their numbers "
            "cannot be compared; run `coperceive eval run` again with one config"
        )
    notes = (
        *(stopped[side] for side in SIDES),
        config_note(run_a, first, run_b, second),
        preset_note(run_a, first, run_b, second),
        _distance_note(scene_id, run_ids, origins),
    )
    protocol = protocol_block(first)
    stored = all(origin == "outcomes" for origin in origins.values())
    distance_source = "outcomes" if stored else "unavailable"
    found = {side: {(item.agent_id, item.source) for item in records[side]} for side in SIDES}
    shared = sorted(found["a"] & found["b"])
    # The per-bin AP of `eval compare --by distance,occlusion`, from the same records.
    compare = build_compare(
        [(run_ids[side], _of_outputs(records[side], shared)) for side in SIDES],
        thresholds=thresholds,
        breakdowns=BREAKDOWNS,
        distance_edges=distance_edges,
        visibility_edges=visibility_edges,
        distance_source=distance_source,
        ranking_scope=str(protocol["ranking_scope"]),
        protocol=protocol,
    )
    bins: dict[Output, dict[str, object]] = {}
    for block in cast(list[dict[str, object]], compare["outputs"]):
        key = (str(block["agent_id"]), str(block["source"]))
        bins[key] = cast(dict[str, object], block["breakdowns"])
    return {
        "format": BOX_COMPARISON_FORMAT,
        "format_version": BOX_COMPARISON_VERSION,
        "scene_id": scene_id,
        "runs": {side: _run_block(headers[side], origins[side]) for side in SIDES},
        "thresholds": list(thresholds),
        "protocol": protocol,
        "notes": [note for note in notes if note],
        "distance_source": distance_source,
        "distance_edges_m": [float(edge) for edge in distance_edges],
        "visibility_edges": [float(edge) for edge in visibility_edges],
        "outputs": [
            _output_block(
                scene_id,
                output,
                {side: _of_outputs(records[side], [output]) for side in SIDES},
                bins.get(output, {}),
                run_ids,
                distance_edges,
                visibility_edges,
            )
            for output in shared
        ],
        "outputs_only_in": {
            side: [
                {"agent_id": agent_id, "source": source}
                for agent_id, source in sorted(found[side] - set(shared))
            ]
            for side in SIDES
        },
    }


def render_box_comparison(document: Mapping[str, object]) -> str:
    """The file text: sorted keys, two-space indent, one final newline."""
    return json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"


def write_box_comparison(path: Path, document: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_box_comparison(document), encoding="utf-8")


def scene_records(
    directory: Path, run_id: str, scene_id: str
) -> tuple[tuple[OutcomeRecord, ...], str]:
    """The stored outcome records of one evaluated scene, and where they came from.

    ``outcomes`` when ``outcomes.json`` is there; else ``matches``: the match table alone,
    in which distance is unknown and the agent count is a flag. The file is resolved
    under the scene's result directory first, so a link that leaves it is refused.
    """
    stored = scene_file(directory, outcomes.OUTCOMES_FILE)
    if stored.is_file():
        return outcomes.read_outcome_records(stored), "outcomes"
    rows = outcomes.match_rows(directory)
    return outcomes.records_from_rows(None, rows, run_id=run_id, scene_id=scene_id), "matches"


def _partial_line(directory: Path, run_id: str, metrics: Mapping[str, object]) -> str | None:
    """The ``<run>: partial: N of M scenes`` line of ``eval compare`` for a run that stopped
    early, else ``None``. N counts the run's scene folders that hold a ``metrics.json``:
    the scenes the command counts through the scenes root."""
    if metrics.get("run_status") != "partial":
        return None
    missing = metrics.get("missing_scenes")
    count = len(cast(list[object], missing)) if isinstance(missing, list) else 0
    evaluated = sum(1 for item in directory.parent.iterdir() if (item / METRICS_FILE).is_file())
    return f"{run_id}: partial: {evaluated} of {evaluated + count} scenes"


def _distance_note(
    scene_id: str, run_ids: Mapping[str, str], origins: Mapping[str, str]
) -> str | None:
    """One line when exactly one run has no stored distances: that run's objects and AP
    are then all under ``unknown`` while each box is counted in the other run's bin."""
    bare = [run_ids[side] for side in SIDES if origins[side] != "outcomes"]
    if len(bare) != 1:
        return None
    return (
        f"note: run {bare[0]!r} has no outcomes.json for scene {scene_id!r}, so its objects "
        "and AP are all in the `unknown` distance bin while the difference classes are "
        "counted in the other run's bins; run `coperceive eval run "
        f"{bare[0]}` again before reading the distance split"
    )


def _header(run_id: str, scene_id: str, metrics: Mapping[str, object]) -> Row:
    """One row that carries the scene's evaluation config and preset, as ``collect`` reads them."""
    raw, named = metrics.get("config"), metrics.get("preset")
    config: dict[str, object] = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
    reference: dict[str, object] = {}
    if isinstance(named, dict):
        reference = cast(dict[str, object], named)
    preset_id, digest = reference.get("id"), reference.get("sha256")
    preset: tuple[str, str] | None = None
    if isinstance(preset_id, str) and isinstance(digest, str):
        preset = (preset_id, digest)
    listed = config.get("thresholds")
    values: list[float] = cast(list[float], listed) if isinstance(listed, list) else []
    thresholds = tuple(float(value) for value in values)
    return Row(scene_id, "", "", {"thresholds": thresholds}, run_id, config=config, preset=preset)


def _run_block(header: Row, origin: str) -> dict[str, object]:
    config = header.config or {}
    preset = header.preset
    return {
        "run_id": header.run_id,
        "preset": None if preset is None else {"id": preset[0], "sha256": preset[1]},
        "display_threshold": config.get("display_threshold"),
        "score_threshold": config.get("score_threshold"),
        "records": origin,
    }


def _of_outputs(records: Records, wanted: Sequence[Output]) -> tuple[OutcomeRecord, ...]:
    return tuple(record for record in records if (record.agent_id, record.source) in wanted)


def _output_block(
    scene_id: str,
    output: Output,
    sides: Mapping[str, Records],
    breakdowns: Mapping[str, object],
    run_ids: Mapping[str, str],
    distance_edges: Sequence[float],
    visibility_edges: Sequence[float],
) -> dict[str, object]:
    by_time: dict[str, dict[int, list[OutcomeRecord]]] = {side: {} for side in SIDES}
    for side in SIDES:
        for record in sides[side]:
            if record.kind in (KIND_GT, KIND_PREDICTION):
                by_time[side].setdefault(record.time_us, []).append(record)
    frames: list[dict[str, object]] = []
    totals = _zero_counts()
    in_bins: dict[str, dict[str, dict[str, int]]] = {name: {} for name in BREAKDOWNS}
    for time_us in sorted(set(by_time["a"]) | set(by_time["b"])):
        at = {side: by_time[side].get(time_us, []) for side in SIDES}
        boxes = _ground_truth(scene_id, output[0], time_us, at, distance_edges, visibility_edges)
        counts = _zero_counts()
        for box in boxes:
            kind = str(box["difference"])
            counts["differences"][kind] += 1
            for name, label in (("distance", "distance_bin"), ("occlusion", "occlusion")):
                cell = in_bins[name].setdefault(str(box[label]), dict.fromkeys(DIFFERENCES, 0))
                cell[kind] += 1
        for side in SIDES:
            for record in at[side]:
                key = _count_key(record)
                if key is not None:
                    counts[side][key] += 1
        for group, values in counts.items():
            for key, value in values.items():
                totals[group][key] += value
        frames.append(
            {
                "time_us": time_us,
                "ground_truth": boxes,
                "predictions": {side: _predictions(at[side]) for side in SIDES},
                "counts": counts,
            }
        )
    return {
        "agent_id": output[0],
        "source": output[1],
        "frames": frames,
        "totals": totals,
        "breakdowns": {
            name: [
                _bin_block(cast(dict[str, object], block), run_ids, in_bins[name])
                for block in cast(list[object], breakdowns.get(name, []))
            ]
            for name in BREAKDOWNS
        },
    }


def _zero_counts() -> dict[str, dict[str, int]]:
    return {
        "differences": dict.fromkeys(DIFFERENCES, 0),
        "a": dict.fromkeys(RUN_COUNT_KEYS, 0),
        "b": dict.fromkeys(RUN_COUNT_KEYS, 0),
    }


def _gt_status(record: OutcomeRecord | None) -> str:
    """``tp``, ``miss`` or ``ignored`` as stored (anything else reads as ignored, the rule
    of the ``compare.json`` object table); ``absent`` without a record."""
    if record is None:
        return ABSENT
    return record.status if record.status in (TP, MISS) else IGNORED


def _count_key(record: OutcomeRecord) -> str | None:
    """The per-run count one record adds to; ``None`` for a true-positive prediction,
    because a pair counts once, on its ground-truth box."""
    if record.kind == KIND_GT:
        return {TP: "tp", MISS: "miss"}.get(record.status, "ignored_gt")
    if record.status == TP:
        return None
    return {FP: "fp", BELOW_THRESHOLD: "below_threshold"}.get(record.status, "ignored_predictions")


def _ground_truth(
    scene_id: str,
    agent_id: str,
    time_us: int,
    at: Mapping[str, Records],
    distance_edges: Sequence[float],
    visibility_edges: Sequence[float],
) -> list[dict[str, object]]:
    """One entry per ground-truth row either run holds at this time, in row order."""
    rows = {
        side: {record.row: record for record in at[side] if record.kind == KIND_GT}
        for side in SIDES
    }
    boxes: list[dict[str, object]] = []
    for row in sorted(set(rows["a"]) | set(rows["b"])):
        pair = [rows[side].get(row) for side in SIDES]
        # to_json rounds as outcomes.json does, so both record sources print alike.
        held = [record.to_json() for record in pair if record is not None]
        distance = _first_number(held, "distance_m")
        visibility = _first_number(held, "visibility")
        status_a, status_b = _gt_status(pair[0]), _gt_status(pair[1])
        boxes.append(
            {
                "key": outcomes.gt_key(scene_id, agent_id, time_us, row),
                "row": row,
                "track_id": held[0]["track_id"],
                "category": held[0]["category"],
                "distance_m": distance,
                "distance_bin": outcomes.distance_bin(distance, distance_edges),
                "visibility": visibility,
                "occlusion": outcomes.occlusion_bucket(visibility, visibility_edges),
                "a": status_a,
                "b": status_b,
                "difference": difference(status_a, status_b),
            }
        )
    return boxes


def _first_number(held: Sequence[Mapping[str, object]], key: str) -> float | None:
    """The value of the first run that has one: the match table alone records no distance."""
    for item in held:
        value = item[key]
        if isinstance(value, float):
            return value
    return None


def _predictions(records: Records) -> list[dict[str, object]]:
    """One run's true and false positives at one time, in ``boxes.parquet`` row order.

    ``gt_row`` is the ground-truth row a true positive was paired with at the operating
    point. Ignored predictions and those under the score threshold are counted, not listed.
    """
    paired = {
        record.pair_id: record.row
        for record in records
        if record.kind == KIND_GT and record.pair_id is not None
    }
    listed: list[dict[str, object]] = []
    for record in sorted(records, key=lambda item: item.row):
        if record.kind != KIND_PREDICTION or record.status not in (TP, FP):
            continue
        gt_row = None if record.pair_id is None else paired.get(record.pair_id)
        listed.append(
            {
                "row": record.row,
                "category": record.category,
                "score": record.to_json()["score"],
                "status": record.status,
                "gt_row": gt_row if record.status == TP else None,
            }
        )
    return listed


def _bin_block(
    block: Mapping[str, object],
    run_ids: Mapping[str, str],
    in_bins: Mapping[str, Mapping[str, int]],
) -> dict[str, object]:
    """A bin of ``build_compare`` with its runs under ``a`` and ``b`` and the box classes in it."""
    runs = cast(dict[str, object], block["runs"])
    label = str(block["bin"])
    return {
        "bin": label,
        "runs": {side: runs[run_ids[side]] for side in SIDES},
        "delta_b_minus_a": block["delta_b_minus_a"],
        "differences": dict(in_bins.get(label, dict.fromkeys(DIFFERENCES, 0))),
    }
