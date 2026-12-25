# SPDX-License-Identifier: Apache-2.0
"""Whole-run failure groups and named lists for ``coperceive eval failures``.

A failure is one operating-point miss or one false positive: one term of the
badness sum. Every failure of the run is counted, before the ranking is cut to
``top``. Each cause puts a failure in exactly one bucket, so the buckets of a
cause add up to the run's misses, false positives and badness. A cause is a
rule label: it says where the failures were counted, not why the model failed.

``distance``, ``occlusion``, ``agents`` and ``class`` are read per failure from
the stored scores. A false positive has no ground-truth object, so under
``occlusion`` and ``agents`` it is in the bucket ``no_object``; a box without a
recorded visibility is ``unknown`` and is never guessed.

``pose_disagreement`` (metres) and ``timing_gap`` (milliseconds) are measured
per frame on the scene's pose and box tables, never its points, and shared by
every failure of the frame (:func:`scene_measures`).

Named lists: ``tag:<tag>``, ``bucket:<cause>=<bucket>``, ``fusion-worse`` and,
against a second run, ``run-delta``. The definitions with units and bin edges
are in ``docs/eval.md``.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from coperceive.evaluation.evaluate import (
    KIND_GT,
    KIND_PREDICTION,
    SOURCE_FUSED,
    SOURCE_SINGLE,
    EvaluationError,
)
from coperceive.evaluation.failures import (
    FAILURES_FORMAT,
    FORMULA,
    TAG_ORDER,
    FailureWeights,
    ranked_frames,
)
from coperceive.evaluation.matching import FP, MISS, TP
from coperceive.evaluation.outcomes import (
    DEFAULT_DISTANCE_EDGES,
    DEFAULT_VISIBILITY_EDGES,
    OutcomeRecord,
    distance_bin,
    occlusion_bucket,
)
from coperceive.model import BoxFrame, Scene

GROUPS_VERSION = 2
STORED_CAUSES = ("distance", "occlusion", "agents", "class")
SCENE_CAUSES = ("pose_disagreement", "timing_gap")
CAUSES = (*STORED_CAUSES, *SCENE_CAUSES)
DEFAULT_POSE_EDGES_M: tuple[float, ...] = (0.0, 0.1, 1.0)
DEFAULT_TIMING_EDGES_MS: tuple[float, ...] = (0.0, 1.0, 50.0)
UNKNOWN = "unknown"
NO_OBJECT = "no_object"
LIST_HELP = "tag:<tag>, bucket:<cause>=<bucket> or fusion-worse"
FUSION_WORSE = (
    "Frames where the fused output is worse than the same agent's single output. Only the "
    "agent's own ground-truth boxes that both outputs scored are compared, plus each output's "
    "false positives. Boxes that only other agents annotate are left out: under gt_scope "
    "connected_union the fused output alone is scored against them, so a plain difference "
    "would make fusion look worse. False positives are counted as each output was scored: "
    "under connected_union a single-output detection of an object only other agents annotate "
    "counts against the single output, so a frame can be missing from this list; under "
    "ego_only both outputs are judged alike."
)
DISTANCE_SOURCES = ("scene", "outcomes", "unavailable")

FrameKey = tuple[str, int, str, str]  # scene_id, time_us, agent_id, source
Measure = tuple[float | None, float | None]  # pose_disagreement_m, timing_gap_ms
Measures = Mapping[tuple[str, str, int], Measure]  # by scene_id, agent_id, time_us
Row = tuple[FrameKey, float, float, float | None, list[str]]  # value, badness, reference, ids


@dataclass(frozen=True)
class GroupEdges:
    """Bin edges of the four binned causes. Every one is echoed in the document."""

    distance_m: tuple[float, ...] = DEFAULT_DISTANCE_EDGES
    visibility: tuple[float, ...] = DEFAULT_VISIBILITY_EDGES
    pose_m: tuple[float, ...] = DEFAULT_POSE_EDGES_M
    timing_ms: tuple[float, ...] = DEFAULT_TIMING_EDGES_MS


@dataclass
class _Sum:
    misses: int = 0
    false_positives: int = 0
    badness: float = 0.0
    frames: dict[FrameKey, float] = field(default_factory=lambda: dict[FrameKey, float]())

    def add(self, record: OutcomeRecord, term: float) -> None:
        if record.kind == KIND_GT:
            self.misses += 1
        else:
            self.false_positives += 1
        self.badness += term
        key = _key(record)
        self.frames[key] = self.frames.get(key, 0.0) + term


def frame_id(scene_id: str, agent_id: str, source: str, time_us: int) -> str:
    """The run-independent id of a frame. The same frame of two runs has the same id."""
    return f"frame:{scene_id}:{agent_id}:{source}:{time_us}"


def scene_measures(scene: Scene) -> dict[tuple[str, str, int], Measure]:
    """``(pose_disagreement_m, timing_gap_ms)`` per agent and pose time of one scene.

    Pose disagreement: over every object the agent and another agent both annotate at
    that exact time under a shared track id, the distance between the two box centres
    in the world frame, each placed with its own agent's pose; the median of those
    distances, or ``None`` without such a pair. Timing gap: for every other agent, the
    gap from the time to that agent's nearest pose time; the largest, or ``None`` in a
    scene with one agent. One pass over poses and annotations; no run is involved.
    """
    poses = {
        (agent.agent_id, pose.time_us): pose.world_from_body
        for agent in scene.agents
        for pose in agent.poses
    }
    shared = {item.track_id for item in scene.objects}
    centres: dict[tuple[int, str], dict[str, tuple[float, float, float]]] = {}
    for ann in scene.annotations:
        if ann.track_id is None or ann.track_id not in shared:
            continue
        pose = poses.get((ann.agent_id, ann.time_us))
        if ann.frame is BoxFrame.WORLD:
            point = ann.center
        elif pose is not None:
            point = pose.apply(ann.center)
        else:
            continue
        centres.setdefault((ann.time_us, ann.track_id), {}).setdefault(ann.agent_id, point)
    distances: dict[tuple[str, int], list[float]] = {}
    for (time_us, _track), by_agent in centres.items():
        for agent_id, point in by_agent.items():
            for other, other_point in by_agent.items():
                if other != agent_id:
                    pair = math.dist(point, other_point)
                    distances.setdefault((agent_id, time_us), []).append(pair)
    stamps = {agent.agent_id: [pose.time_us for pose in agent.poses] for agent in scene.agents}
    found: dict[tuple[str, str, int], Measure] = {}
    for agent_id, own in stamps.items():
        others = [times for other, times in stamps.items() if other != agent_id and times]
        for time_us in own:
            pairs = distances.get((agent_id, time_us))
            gaps = [_nearest_gap_us(times, time_us) for times in others]
            found[(scene.scene_id, agent_id, time_us)] = (
                statistics.median(pairs) if pairs else None,
                max(gaps) / 1000.0 if gaps else None,
            )
    return found


def load_measures(
    scenes_root: Path,
    predictions_root: Path,
    run_id: str,
    *,
    measure: Callable[[Path], Measures] | None = None,
) -> dict[tuple[str, str, int], Measure]:
    """:func:`scene_measures` of every scene ``run_id`` has evaluated. Points are never read.

    ``measure`` gives the measures of one scene directory instead (the app keeps them per
    scene: they do not depend on the run).
    """
    from coperceive.evaluation.evaluate import METRICS_FILE, scene_output_dir
    from coperceive.store import read_scene
    from coperceive.viewdata import scene_directories

    found: dict[tuple[str, str, int], Measure] = {}
    for scene_dir in scene_directories(scenes_root):
        directory = scene_output_dir(predictions_root, run_id, scene_dir.name)
        if not (directory / METRICS_FILE).is_file():
            continue
        if measure is None:
            found.update(scene_measures(read_scene(scene_dir, points=False)))
        else:
            found.update(measure(scene_dir))
    return found


def bucket_of(cause: str, record: OutcomeRecord, measure: Measure, edges: GroupEdges) -> str:
    """The one bucket of ``cause`` that a miss or false positive falls in."""
    if cause == "distance":
        return distance_bin(record.distance_m, edges.distance_m)
    if cause == "class":
        return record.category or UNKNOWN
    # The two measures are binned as the document shows them, rounded to six decimals.
    if cause == "pose_disagreement":
        return _bin(_round(measure[0]), edges.pose_m, "m")
    if cause == "timing_gap":
        return _bin(_round(measure[1]), edges.timing_ms, "ms")
    if cause not in ("occlusion", "agents"):
        raise EvaluationError(f"unknown cause {cause!r}; choose from {', '.join(CAUSES)}")
    if record.kind != KIND_GT:
        return NO_OBJECT
    if cause == "occlusion":
        return occlusion_bucket(record.visibility, edges.visibility)
    return record.agent_bin or UNKNOWN


def check_request(group_by: Sequence[str], named_list: str | None, *, against: bool) -> None:
    """Refuse a request that cannot be answered. Needs no record, so it can run first."""
    unknown = [cause for cause in group_by if cause not in CAUSES]
    if unknown:
        raise EvaluationError(f"unknown cause {unknown[0]!r}; choose from {', '.join(CAUSES)}")
    if named_list is None:
        return
    if against:
        raise EvaluationError("--against makes its own list; use --list or --against, not both")
    name, _, selector = named_list.partition(":")
    cause, equals, _bucket = selector.partition("=")
    if name == "bucket" and equals and cause in CAUSES:
        if cause not in group_by:
            raise EvaluationError(f"--list {named_list} needs --group-by {cause}")
    elif named_list != "fusion-worse" and not (name == "tag" and selector in TAG_ORDER):
        raise EvaluationError(
            f"unknown list {named_list!r}; use {LIST_HELP} (tags: {', '.join(TAG_ORDER)}; "
            f"causes: {', '.join(CAUSES)})"
        )


def mine_failure_groups(
    records: Sequence[OutcomeRecord],
    *,
    run_id: str,
    weights: FailureWeights | None = None,
    top: int = 50,
    latency_records: Sequence[OutcomeRecord] | None = None,
    group_by: Sequence[str] = (),
    measures: Measures | None = None,
    edges: GroupEdges | None = None,
    named_list: str | None = None,
    against: tuple[str, Sequence[OutcomeRecord]] | None = None,
    run_perturbation: Mapping[str, object] | None = None,
    distance_source: str | None = None,
) -> dict[str, object]:
    """Version 2 of ``failures.json``: the version 1 keys, ``totals``, and what was asked for.

    ``frames`` is the same top list as version 1. ``groups`` counts every failure of the
    run under each cause of ``group_by``. ``list`` is ``named_list`` or, with ``against``
    (a reference run id and its records), the frames where this run is worse.
    ``distance_source`` is the second value of ``load_run_records`` and is echoed: with
    ``unavailable`` some records have no distance, so their badness uses the
    unknown-distance weight. With ``against``, pass ``unavailable`` when either run was
    read that way: the delta is refused, because the two sides would weigh one box differently.
    """
    if top < 1:
        raise EvaluationError("--top must be at least 1")
    causes = tuple(dict.fromkeys(group_by))
    check_request(causes, named_list, against=against is not None)
    if distance_source is not None and distance_source not in DISTANCE_SOURCES:
        raise EvaluationError(f"distance_source must be one of {', '.join(DISTANCE_SOURCES)}")
    if against is not None and distance_source == "unavailable":
        raise EvaluationError(
            f"runs {run_id!r} and {against[0]!r} cannot be compared: at least one was read "
            "without its stored distances, so the same box would get two badness weights; "
            "evaluate both again with `coperceive eval run` or read the scenes"
        )
    if measures is None and any(cause in SCENE_CAUSES for cause in causes):
        raise EvaluationError(
            f"the causes {' and '.join(SCENE_CAUSES)} are measured on the scene tables; "
            "pass the result of load_measures"
        )
    chosen = weights or FailureWeights()
    limits = edges or GroupEdges()
    measured = measures or {}
    ranked = ranked_frames(records, run_id=run_id, weights=chosen, latency_records=latency_records)
    failures = _failures(records, run_id, chosen)
    whole = _Sum()
    buckets: dict[str, dict[str, _Sum]] = {cause: {} for cause in causes}
    for record, term in failures:
        whole.add(record, term)
        measure = measured.get((record.scene_id, record.agent_id, record.time_us), (None, None))
        for cause in causes:
            name = bucket_of(cause, record, measure, limits)
            buckets[cause].setdefault(name, _Sum()).add(record, term)
    document: dict[str, object] = {
        "format": FAILURES_FORMAT,
        "format_version": GROUPS_VERSION,
        "run_id": run_id,
        "formula": FORMULA,
        "weights": chosen.to_json(),
        "latency_compared": latency_records is not None,
        "frames": ranked[:top],
        "distance_source": distance_source,
        "totals": {
            "frames": len(ranked),
            "failing_frames": len(whole.frames),
            "misses": whole.misses,
            "false_positives": whole.false_positives,
            "badness": _round(whole.badness),
        },
    }
    tags = {_frame_key(frame): _strings(frame["tags"]) for frame in ranked}
    if causes:
        document["groups"] = _groups(failures, ranked, buckets, measured, limits, run_perturbation)
    if against is not None:
        document["list"] = _delta_list(records, run_id, against, chosen, top, tags)
    elif named_list is not None:
        rows, selector, text = _named_rows(named_list, records, run_id, chosen, ranked, buckets)
        name = named_list.partition(":")[0]
        document["list"] = _list(name, selector, text, None, rows, top, tags, None)
    return document


def render_extras(document: Mapping[str, object]) -> str:
    """Plain lines for ``totals``, each group bucket and the named list.

    The list is its description, the delta's summary, ``rows <shown> of <total>`` and the rows.
    """
    lines: list[str] = []
    totals = _dict(document.get("totals"))
    if totals:
        lines.append(
            f"totals\tframes {totals.get('frames')}\tmisses {totals.get('misses')}\t"
            f"false positives {totals.get('false_positives')}\t"
            f"badness {_number(totals.get('badness')):.3f}"
        )
    for cause, block in _dict(_dict(document.get("groups")).get("causes")).items():
        for bucket in _dicts(_dict(block).get("buckets")):
            lines.append(
                f"group\t{cause}\t{bucket.get('bucket')}\tmisses {bucket.get('misses')}\t"
                f"false positives {bucket.get('false_positives')}\t"
                f"badness {_number(bucket.get('badness')):.3f}\tframes {bucket.get('frames')}"
            )
    chosen = _dict(document.get("list"))
    rows = _dicts(chosen.get("rows"))
    if chosen:
        lines.append(f"list\t{chosen.get('name')}\t{chosen.get('description')}")
        summary = _dict(chosen.get("summary"))
        if summary:
            lines.append(
                f"summary\tcompared {summary.get('compared_frames')}\t"
                f"worse {summary.get('worse')}\tbetter {summary.get('better')}\t"
                f"unchanged {summary.get('unchanged')}\t"
                f"outputs only here {summary.get('outputs_only_here')}\t"
                f"only in reference {summary.get('outputs_only_in_reference')}"
            )
        lines.append(f"rows\t{len(rows)} of {chosen.get('total')}")
    for row in rows:
        reference = row.get("reference")
        tail = "" if reference is None else f"\treference {_number(reference):.3f}"
        lines.append(
            f"{row.get('rank')}\t{row.get('scene_id')}\t{row.get('time_us')}\t"
            f"{row.get('agent_id')}/{row.get('source')}\tvalue {_number(row.get('value')):.3f}\t"
            f"badness {_number(row.get('badness')):.3f}{tail}"
        )
    return "\n".join(lines) + ("\n" if lines else "")


def _failures(
    records: Sequence[OutcomeRecord], run_id: str, weights: FailureWeights
) -> list[tuple[OutcomeRecord, float]]:
    """Every miss and false positive of the run with its badness term."""
    found: list[tuple[OutcomeRecord, float]] = []
    for record in records:
        if record.run_id != run_id:
            continue
        miss = record.kind == KIND_GT and record.status == MISS
        false = record.kind == KIND_PREDICTION and record.status == FP
        if miss or false:
            found.append((record, _term(record, weights)))
    return found


def _term(record: OutcomeRecord, weights: FailureWeights) -> float:
    return weights.class_weight(record.category) * weights.distance_weight(record.distance_m)


def _groups(
    failures: Sequence[tuple[OutcomeRecord, float]],
    ranked: Sequence[Mapping[str, object]],
    buckets: Mapping[str, Mapping[str, _Sum]],
    measures: Measures,
    edges: GroupEdges,
    run_perturbation: Mapping[str, object] | None,
) -> dict[str, object]:
    ranks = {_frame_key(frame): frame["rank"] for frame in ranked}
    per_frame: dict[FrameKey, _Sum] = {}
    for record, term in failures:
        per_frame.setdefault(_key(record), _Sum()).add(record, term)
    limits: dict[str, tuple[str | None, tuple[float, ...] | None]] = {
        "distance": ("m", edges.distance_m),
        "occlusion": ("visibility fraction", edges.visibility),
        "agents": ("agents", None),
        "class": (None, None),
        "pose_disagreement": ("m", edges.pose_m),
        "timing_gap": ("ms", edges.timing_ms),
    }
    causes: dict[str, object] = {}
    for cause, found in buckets.items():
        unit, cause_edges = limits[cause]
        # Worst bucket first; equal badness in name order.
        order = sorted((-_number(_round(total.badness)), name) for name, total in found.items())
        causes[cause] = {
            "needs": "scene tables" if cause in SCENE_CAUSES else "stored scores",
            "unit": unit,
            "edges": None if cause_edges is None else list(cause_edges),
            "buckets": [
                {
                    "bucket": name,
                    "misses": found[name].misses,
                    "false_positives": found[name].false_positives,
                    "badness": _round(found[name].badness),
                    "frames": len(found[name].frames),
                    "frame_ids": [_id(key) for key in _worst_first(found[name].frames)],
                }
                for _negative, name in order
            ],
        }
    failing: list[dict[str, object]] = []
    for key in _worst_first({key: total.badness for key, total in per_frame.items()}):
        pose, gap = measures.get((key[0], key[2], key[1]), (None, None))
        failing.append(
            {
                "frame_id": _id(key),
                "rank": ranks.get(key),
                **_place(key),
                "badness": _round(per_frame[key].badness),
                "misses": per_frame[key].misses,
                "false_positives": per_frame[key].false_positives,
                "pose_disagreement_m": _round(pose),
                "timing_gap_ms": _round(gap),
            }
        )
    return {
        "unit": "one operating-point miss or false positive; a cause is a rule label",
        "by": list(buckets),
        "run_perturbation": None if run_perturbation is None else dict(run_perturbation),
        "causes": causes,
        "failing_frames": failing,
    }


def _named_rows(
    spec: str,
    records: Sequence[OutcomeRecord],
    run_id: str,
    weights: FailureWeights,
    ranked: Sequence[Mapping[str, object]],
    buckets: Mapping[str, Mapping[str, _Sum]],
) -> tuple[list[Row], str | None, str]:
    """The rows of one named list, its selector and its description (after check_request)."""
    name, _, selector = spec.partition(":")
    whole = {_frame_key(frame): _number(frame["badness"]) for frame in ranked}
    if name == "fusion-worse":
        return _fusion_rows(records, run_id, weights), None, FUSION_WORSE
    rows: list[Row] = []
    if name == "tag":
        for frame in ranked:
            if selector in _strings(frame["tags"]):
                key = _frame_key(frame)
                evidence = _dict(_dict(frame["evidence"]).get(selector))
                ids = _strings(evidence.get("object_ids"))
                rows.append((key, whole[key], whole[key], None, ids))
        text = f"Worst frames of run {run_id} that carry the tag {selector}, by frame badness."
        return rows, selector, text
    cause, _, bucket = selector.partition("=")
    if bucket not in buckets[cause]:
        raise EvaluationError(
            f"no failure of run {run_id!r} is in the {cause} bucket {bucket!r}; buckets with "
            f"failures: {', '.join(sorted(buckets[cause])) or 'none'}"
        )
    inside = buckets[cause][bucket].frames
    text = (
        f"Worst frames of run {run_id} with a miss or false positive in the {cause} bucket "
        f"{bucket}, by the badness inside that bucket."
    )
    rows = [(key, inside[key], whole.get(key, 0.0), None, []) for key in inside]
    return rows, selector, text


def _fusion_rows(
    records: Sequence[OutcomeRecord], run_id: str, weights: FailureWeights
) -> list[Row]:
    """Per agent and time: fused badness minus single badness on the boxes both scored."""
    sides: dict[tuple[str, int, str], list[float]] = {}  # [fused, single]
    lost: dict[tuple[str, int, str], list[str]] = {}
    sources: dict[tuple[str, str], set[str]] = {}
    scored = (TP, MISS)
    for record in records:
        if record.run_id != run_id:
            continue
        sources.setdefault((record.scene_id, record.agent_id), set()).add(record.source)
        place = (record.scene_id, record.time_us, record.agent_id)
        term = _term(record, weights)
        if record.kind == KIND_GT and record.source == SOURCE_FUSED:
            # A box another agent added has no single status; an ignored box is not scored.
            if record.status_single in scored and record.status_fused in scored:
                side = sides.setdefault(place, [0.0, 0.0])
                side[0] += term if record.status_fused == MISS else 0.0
                side[1] += term if record.status_single == MISS else 0.0
                if record.status_fused == MISS and record.status_single == TP:
                    lost.setdefault(place, []).append(record.key)
        elif record.kind == KIND_PREDICTION and record.status == FP:
            if record.source in (SOURCE_FUSED, SOURCE_SINGLE):
                index = 0 if record.source == SOURCE_FUSED else 1
                sides.setdefault(place, [0.0, 0.0])[index] += term
    both = {pair for pair, seen in sources.items() if {SOURCE_FUSED, SOURCE_SINGLE} <= seen}
    if not both:
        raise EvaluationError(
            f"run {run_id!r} has no agent with both a single and a fused output, so there is "
            "nothing to compare; fusion-worse needs a run that stores both sources"
        )
    rows: list[Row] = []
    for place, (fused, single) in sides.items():
        scene_id, time_us, agent_id = place
        if (scene_id, agent_id) in both and _number(_round(fused - single)) > 0.0:
            key = (scene_id, time_us, agent_id, SOURCE_FUSED)
            rows.append((key, fused - single, fused, single, sorted(lost.get(place, []))))
    return rows


def _scan(
    records: Sequence[OutcomeRecord], run_id: str, weights: FailureWeights
) -> tuple[dict[FrameKey, float], dict[FrameKey, set[str]], set[tuple[str, str, str]]]:
    """Badness per frame (0 for a clean one), missed ground-truth keys, and the run's outputs."""
    badness: dict[FrameKey, float] = {}
    missed: dict[FrameKey, set[str]] = {}
    outputs: set[tuple[str, str, str]] = set()
    for record in records:
        if record.run_id == run_id:
            badness.setdefault(_key(record), 0.0)
            outputs.add((record.scene_id, record.agent_id, record.source))
    for record, term in _failures(records, run_id, weights):
        badness[_key(record)] += term
        if record.kind == KIND_GT:
            missed.setdefault(_key(record), set()).add(record.key)
    return badness, missed, outputs


def _delta_list(
    records: Sequence[OutcomeRecord],
    run_id: str,
    against: tuple[str, Sequence[OutcomeRecord]],
    weights: FailureWeights,
    top: int,
    tags: Mapping[FrameKey, Sequence[str]],
) -> dict[str, object]:
    """Frames where this run is worse than the reference run, joined on the frame."""
    reference_id, reference_records = against
    badness, missed, outputs = _scan(records, run_id, weights)
    before, missed_before, outputs_before = _scan(reference_records, reference_id, weights)
    shared = outputs & outputs_before
    if not shared:
        raise EvaluationError(
            f"runs {run_id!r} and {reference_id!r} have no output in common (the same scene, "
            "agent and source), so no frame can be compared; evaluate both on the same scenes"
        )
    rows: list[Row] = []
    counts = {"worse": 0, "better": 0, "unchanged": 0}
    for key in sorted(set(badness) | set(before)):
        if (key[0], key[2], key[3]) not in shared:
            continue
        now, then = badness.get(key, 0.0), before.get(key, 0.0)
        change = _number(_round(now - then))
        counts["worse" if change > 0.0 else "better" if change < 0.0 else "unchanged"] += 1
        if change > 0.0:
            new = sorted(missed.get(key, set()) - missed_before.get(key, set()))
            rows.append((key, change, now, then, new))
    summary: dict[str, object] = {
        "compared_frames": sum(counts.values()),
        **counts,
        "outputs_only_here": len(outputs - shared),
        "outputs_only_in_reference": len(outputs_before - shared),
    }
    text = (
        f"Frames where run {run_id} is worse than run {reference_id}: badness of {run_id} minus "
        f"badness of {reference_id} for the same scene, time, agent and source. Only outputs "
        "both runs have are compared. object_ids are the ground-truth boxes missed here and "
        "not in the reference run."
    )
    return _list("run-delta", None, text, reference_id, rows, top, tags, summary)


def _list(
    name: str,
    selector: str | None,
    description: str,
    against: str | None,
    rows: Sequence[Row],
    top: int,
    tags: Mapping[FrameKey, Sequence[str]],
    summary: Mapping[str, object] | None,
) -> dict[str, object]:
    """Largest value first, then scene, time, agent and source; cut to ``top``."""
    ordered = sorted(rows, key=lambda row: (-_number(_round(row[1])), row[0]))
    return {
        "name": name,
        "selector": selector,
        "description": description,
        "against": against,
        "total": len(ordered),
        "summary": None if summary is None else dict(summary),
        "rows": [
            {
                "rank": index,
                "frame_id": _id(key),
                **_place(key),
                "value": _round(value),
                "badness": _round(badness),
                "reference": _round(reference),
                "tags": list(tags.get(key, ())),
                "object_ids": ids,
            }
            for index, (key, value, badness, reference, ids) in enumerate(ordered[:top], start=1)
        ],
    }


def _key(record: OutcomeRecord) -> FrameKey:
    return (record.scene_id, record.time_us, record.agent_id, record.source)


def _frame_key(frame: Mapping[str, object]) -> FrameKey:
    time_us = frame.get("time_us")
    return (
        str(frame.get("scene_id")),
        time_us if isinstance(time_us, int) else 0,
        str(frame.get("agent_id")),
        str(frame.get("source")),
    )


def _id(key: FrameKey) -> str:
    return frame_id(key[0], key[2], key[3], key[1])


def _place(key: FrameKey) -> dict[str, object]:
    return {"scene_id": key[0], "time_us": key[1], "agent_id": key[2], "source": key[3]}


def _worst_first(values: Mapping[FrameKey, float]) -> list[FrameKey]:
    order = sorted((-_number(_round(value)), key) for key, value in values.items())
    return [key for _negative, key in order]


def _bin(value: float | None, edges: Sequence[float], unit: str) -> str:
    """``[lo, hi)`` is ``<lo>-<hi><unit>``; from the last edge up it is ``<last><unit>+``."""
    if value is None or not edges or value < edges[0]:
        return UNKNOWN
    for lo, hi in zip(edges, edges[1:], strict=False):
        if value < hi:
            return f"{lo:g}-{hi:g}{unit}"
    return f"{edges[-1]:g}{unit}+"


def _nearest_gap_us(times: Sequence[int], query_us: int) -> int:
    """Distance from ``query_us`` to the nearest of the ascending, non-empty ``times``."""
    index = bisect.bisect_left(times, query_us)
    return min(abs(times[i] - query_us) for i in (index - 1, index) if 0 <= i < len(times))


def _round(value: float | None) -> float | None:
    if value is None:
        return None
    rounded = round(float(value), 6)
    return 0.0 if rounded == 0.0 else rounded


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    items = cast(list[object], value)
    return [cast(dict[str, object], item) for item in items if isinstance(item, dict)]


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in cast(list[object], value)]
