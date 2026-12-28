# SPDX-License-Identifier: Apache-2.0
"""Where the agents' ground truth disagrees, per object, agent pair and sample.

Every box is placed in the scene world frame the way the evaluator places it
(:func:`coperceive.evaluation.evaluate.world_box`): a ``world`` box as stored, a
``body`` box through the annotating agent's pose sample at exactly the box time.
Nothing is interpolated, no box is moved in time, and point data is not read.

Pairs of agents that have annotations are compared at the annotation times both
label. The four record kinds (``presence``, ``geometry``, ``class``, ``timing``),
the three ways two boxes count as one object, and the score are defined in
``docs/guides/agent-disagreement.md``, and in full in the design note
``docs/design/v02-b3-agent-disagreement.md``. The scene format does not record
whether an agent could see an object it does not list, so a ``presence`` record
states what the other agent's list holds next to that time and gives no verdict.

Cost per scene: one placement per box, then per pair and common sample the product
of the two box counts left after the id step. Records are held in memory.
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.evaluation.evaluate import world_box
from coperceive.evaluation.geometry import WorldBox, yaw_error_deg
from coperceive.evaluation.union import PAIR_MIN_GATE_M, PAIR_SIZE_FRACTION
from coperceive.model import Annotation, Scene
from coperceive.seen_by import adapter_name, seen_by_for_scene
from coperceive.store import read_scene
from coperceive.validate import distribution
from coperceive.viewdata import scene_directories

FORMAT = "coperceive-disagreement"
FORMAT_VERSION = 1
DEFAULT_MAX_RECORDS = 1000
KINDS: tuple[str, ...] = ("presence", "geometry", "class", "timing")
MATCHES: tuple[str, ...] = ("shared_track", "same_id", "computed")
EXCEEDED: tuple[str, ...] = ("center", "yaw", "length", "width", "height")
LISTED_ADJACENT: tuple[str, ...] = ("both", "before", "after", "neither", "unknown")
COUNT_KEYS: tuple[str, ...] = (
    *(f"presence_{value}" for value in LISTED_ADJACENT),
    "geometry",
    "class",
    "timing",
    "timing_with_pose",
)
SCORED: frozenset[str] = frozenset({"presence_both", "geometry", "class", "timing"})
SCORE_WEIGHTS: Mapping[str, float] = {key: float(key in SCORED) for key in COUNT_KEYS}
SCORE_UNIT = "records"
SCORE_FORMULA = (
    "sample score = number of geometry and class records at that sample time "
    "+ number of timing records there whose agent_b_has_pose is false "
    "+ number of presence records there whose listed_adjacent is both; "
    "scene score = sum of its sample scores"
)


class DisagreementError(CoperceiveError):
    """A threshold or a root cannot be used, or a report does not check."""


@dataclass(frozen=True)
class DisagreementThresholds:
    """Every limit of the analysis. The report states them.

    Defaults are values this repository already uses: ``center_m`` and ``yaw_deg``
    are the localisation limits of ``coperceive/evaluation/failures.py``,
    ``timing_ms`` is ``sync_tolerance_us`` of ``coperceive/validate.py``, and the
    two ``match_`` values are the computed-pair gate of
    ``coperceive/evaluation/union.py``. ``size_m`` is new: the repository had no
    size tolerance, and half the centre limit is our choice.
    """

    center_m: float = 1.0
    yaw_deg: float = 15.0
    size_m: float = 0.5
    timing_ms: float = 0.0
    match_center_m: float = PAIR_MIN_GATE_M
    match_size_fraction: float = PAIR_SIZE_FRACTION

    def __post_init__(self) -> None:
        for item in fields(self):
            value = cast(object, getattr(self, item.name))
            if not _is_number(value) or cast(float, value) < 0:
                raise DisagreementError(
                    f"{item.name} is {value!r}, which is not a finite number of at least 0. "
                    "Give a value of 0 or more."
                )
            object.__setattr__(self, item.name, float(cast(float, value)))
        if self.yaw_deg > 180.0:
            raise DisagreementError(
                f"yaw_deg is {self.yaw_deg}, but a yaw difference is never above 180 degrees. "
                "Give a value from 0 to 180."
            )

    def to_json(self) -> dict[str, float]:
        return {item.name: float(getattr(self, item.name)) for item in fields(self)}


@dataclass(frozen=True, slots=True)
class Disagreement:
    """One record. ``agent_a`` is the agent that has the box (``presence``), the
    earlier agent in scene order (``geometry``, ``class``) or the agent that labels
    ``time_us`` (``timing``). Fields that a kind does not use are ``None``."""

    kind: str
    time_us: int
    agent_a: str
    agent_b: str
    score: float
    row_a: int | None = None
    row_b: int | None = None
    track_id_a: str | None = None
    track_id_b: str | None = None
    category_a: str | None = None
    category_b: str | None = None
    center_a: tuple[float, float, float] | None = None
    match: str | None = None
    center_m: float | None = None
    yaw_deg: float | None = None
    size_m: tuple[float, float, float] | None = None
    exceeded: tuple[str, ...] = ()
    listed_adjacent: str | None = None
    adjacent_time_us: tuple[int | None, int | None] | None = None
    visibility_a: float | None = None
    other_time_us: int | None = None
    gap_ms: float | None = None
    agent_b_has_pose: bool | None = None

    @property
    def count_key(self) -> str:
        if self.kind == "presence":
            return f"presence_{self.listed_adjacent}"
        return "timing_with_pose" if self.agent_b_has_pose else self.kind

    def to_json(self) -> dict[str, object]:
        """The keys of this record's kind, as the report lists them."""
        row: dict[str, object] = {}
        for name in _RECORD_SHAPES[self.kind]:
            value = cast(object, getattr(self, name))
            row[name] = list(cast(tuple[object, ...], value)) if isinstance(value, tuple) else value
        return row


@dataclass(frozen=True)
class PairSummary:
    """What was compared for one agent pair.

    ``samples_skipped`` are common label times at which a body-frame box had no
    pose sample, so nothing was compared. ``samples_offset`` are label times of
    one agent that the other does not label; ``samples_offset_with_pose`` are
    those at which the other agent has a pose sample.
    """

    agent_a: str
    agent_b: str
    samples_compared: int
    samples_skipped: int
    samples_offset: int
    samples_offset_with_pose: int
    matched: dict[str, int]
    counts: dict[str, int]


@dataclass(frozen=True)
class SampleScore:
    time_us: int
    score: float
    counts: dict[str, int]


@dataclass(frozen=True)
class SceneDisagreement:
    """Everything found in one scene. ``records`` and ``samples`` are in time order."""

    scene_id: str
    seen_by: Mapping[str, object]
    agents: tuple[str, ...]
    unlabelled_agents: tuple[str, ...]
    boxes_unplaced: int
    pairs: tuple[PairSummary, ...]
    samples: tuple[SampleScore, ...]
    records: tuple[Disagreement, ...]
    shared_center_m: tuple[float, ...]
    shared_yaw_deg: tuple[float, ...]

    @property
    def score(self) -> float:
        return float(sum(sample.score for sample in self.samples))

    @property
    def counts(self) -> dict[str, int]:
        return _count(self.records)


@dataclass(frozen=True)
class _Box:
    row: int
    ann: Annotation
    world: WorldBox


@dataclass
class _Labels:
    """One agent's list at one label time: placed boxes in row order, and every id."""

    boxes: list[_Box] = field(default_factory=list[_Box])
    ids: set[str] = field(default_factory=set[str])
    unplaced: int = 0


@dataclass(frozen=True)
class _View:
    limits: DisagreementThresholds
    observer_recorded: bool
    lists: Mapping[str, Mapping[int, _Labels]]
    times: Mapping[str, Sequence[int]]
    ids: Mapping[str, frozenset[str]]
    pose_times: Mapping[str, frozenset[int]]
    shared_ids: frozenset[str]
    shared_center: list[float]
    shared_yaw: list[float]


def scene_disagreement(
    scene: Scene,
    *,
    thresholds: DisagreementThresholds | None = None,
    adapter: str | None = None,
) -> SceneDisagreement:
    """Compare the per-agent ground truth of one scene. The scene is not changed.

    ``adapter`` is the adapter name ``COMPLETE.json`` records
    (:func:`coperceive.seen_by.adapter_name`); without it the scene's world frame
    decides whether an observer field is recorded, as in the viewer.
    """
    seen = seen_by_for_scene(scene, adapter)
    lists: dict[str, dict[int, _Labels]] = {}
    unplaced = 0
    for row, ann in enumerate(scene.annotations):
        labels = lists.setdefault(ann.agent_id, {}).setdefault(ann.time_us, _Labels())
        if ann.track_id is not None:
            labels.ids.add(ann.track_id)
        try:
            world = world_box(
                scene,
                ann.agent_id,
                ann.time_us,
                ann.center,
                ann.size_lwh,
                ann.box_from_rpy,
                ann.frame,
            )
        except CoperceiveError:
            labels.unplaced += 1
            unplaced += 1
            continue
        labels.boxes.append(_Box(row, ann, world))
    order = {agent.agent_id: index for index, agent in enumerate(scene.agents)}
    labelling = [agent_id for agent_id in order if agent_id in lists]
    view = _View(
        limits=DisagreementThresholds() if thresholds is None else thresholds,
        observer_recorded=seen.get("available") is True,
        lists=lists,
        times={agent_id: sorted(lists[agent_id]) for agent_id in labelling},
        ids={
            agent_id: frozenset[str]().union(*(labels.ids for labels in lists[agent_id].values()))
            for agent_id in labelling
        },
        pose_times={
            agent.agent_id: frozenset(pose.time_us for pose in agent.poses)
            for agent in scene.agents
        },
        shared_ids=frozenset(obj.track_id for obj in scene.objects),
        shared_center=[],
        shared_yaw=[],
    )
    records: list[Disagreement] = []
    pairs: list[PairSummary] = []
    for index, agent_a in enumerate(labelling):
        for agent_b in labelling[index + 1 :]:
            found, summary = _compare_pair(view, agent_a, agent_b)
            records.extend(found)
            pairs.append(summary)
    records.sort(
        key=lambda record: (
            record.time_us,
            order[record.agent_a],
            order[record.agent_b],
            KINDS.index(record.kind),
            record.track_id_a is None,
            record.track_id_a or "",
            record.center_a or (),
            -1 if record.row_a is None else record.row_a,
            -1 if record.row_b is None else record.row_b,
        )
    )
    by_time: dict[int, list[Disagreement]] = {}
    for record in records:
        by_time.setdefault(record.time_us, []).append(record)
    samples: list[SampleScore] = []
    for time_us in sorted({stamp for agent_id in labelling for stamp in view.times[agent_id]}):
        at_time = by_time.get(time_us, [])
        score = float(sum(record.score for record in at_time))
        samples.append(SampleScore(time_us, score, _count(at_time)))
    return SceneDisagreement(
        scene_id=scene.scene_id,
        seen_by=dict(seen),
        agents=tuple(labelling),
        unlabelled_agents=tuple(agent_id for agent_id in order if agent_id not in lists),
        boxes_unplaced=unplaced,
        pairs=tuple(pairs),
        samples=tuple(samples),
        records=tuple(records),
        shared_center_m=tuple(view.shared_center),
        shared_yaw_deg=tuple(view.shared_yaw),
    )


def pair_gate_m(limits: DisagreementThresholds, length_a: float, length_b: float) -> float:
    """The pairing gate of two boxes in metres: ``max(match_center_m, match_size_fraction
    x the longer box length)``. A pair further apart than this is paired only by a
    shared track id."""
    return max(limits.match_center_m, limits.match_size_fraction * max(length_a, length_b))


def _count(records: Sequence[Disagreement]) -> dict[str, int]:
    counts = dict.fromkeys(COUNT_KEYS, 0)
    for record in records:
        counts[record.count_key] += 1
    return counts


def _compare_pair(
    view: _View, agent_a: str, agent_b: str
) -> tuple[list[Disagreement], PairSummary]:
    records: list[Disagreement] = []
    matched = dict.fromkeys(MATCHES, 0)
    common = view.ids[agent_a] & view.ids[agent_b]
    compared = 0
    skipped = 0
    for time_us in view.times[agent_a]:
        right = view.lists[agent_b].get(time_us)
        if right is None:
            continue
        left = view.lists[agent_a][time_us]
        if left.unplaced or right.unplaced:
            skipped += 1
            continue
        compared += 1
        pairs, lone_a, lone_b = _pair_boxes(view, left.boxes, right.boxes, common)
        for box_a, box_b, match, distance in pairs:
            matched[match] += 1
            records.extend(_pair_records(view, box_a, box_b, match, distance))
        records.extend(_presence(view, box, agent_b) for box in lone_a)
        records.extend(_presence(view, box, agent_a) for box in lone_b)
    offset = 0
    with_pose = 0
    for owner, other in ((agent_a, agent_b), (agent_b, agent_a)):
        for time_us in view.times[owner]:
            if time_us in view.lists[other]:
                continue
            offset += 1
            if time_us in view.pose_times[other]:
                with_pose += 1
            record = _timing(view, owner, other, time_us)
            if record is not None:
                records.append(record)
    summary = PairSummary(
        agent_a, agent_b, compared, skipped, offset, with_pose, matched, _count(records)
    )
    return records, summary


def _pair_boxes(
    view: _View, left: Sequence[_Box], right: Sequence[_Box], common: frozenset[str]
) -> tuple[list[tuple[_Box, _Box, str, float]], list[_Box], list[_Box]]:
    """Pairs in match order, then the boxes of each side that found no partner.

    ``common`` holds the track ids both agents use somewhere in the scene.
    """
    limits = view.limits

    def inside_gate(box: _Box, other: _Box, distance: float) -> bool:
        return distance <= pair_gate_m(limits, box.world.size_lwh[0], other.world.size_lwh[0])

    by_id: dict[str, list[int]] = {}
    for j, box in enumerate(right):
        if box.ann.track_id is not None:
            by_id.setdefault(box.ann.track_id, []).append(j)
    used_left: set[int] = set()
    used_right: set[int] = set()
    pairs: list[tuple[_Box, _Box, str, float]] = []
    for i, box in enumerate(left):
        track_id = box.ann.track_id
        if track_id is None:
            continue
        promoted = track_id in view.shared_ids
        for j in by_id.get(track_id, []):
            distance = math.dist(box.world.center, right[j].world.center)
            # An id the scene did not promote is not evidence by itself (coperceive.assoc).
            if j in used_right or not (promoted or inside_gate(box, right[j], distance)):
                continue
            match = "shared_track" if promoted else "same_id"
            pairs.append((box, right[j], match, distance))
            used_left.add(i)
            used_right.add(j)
            break
    candidates: list[tuple[float, int, int]] = []
    for i, box in enumerate(left):
        if i in used_left:
            continue
        for j, other in enumerate(right):
            if j in used_right:
                continue
            ids = (box.ann.track_id, other.ann.track_id)
            if None not in ids and ids[0] != ids[1] and not common.isdisjoint(ids):
                continue  # the dataset shares ids between these agents: two objects
            distance = math.dist(box.world.center, other.world.center)
            if inside_gate(box, other, distance):
                candidates.append((distance, i, j))
    candidates.sort()
    for distance, i, j in candidates:
        if i in used_left or j in used_right:
            continue
        pairs.append((left[i], right[j], "computed", distance))
        used_left.add(i)
        used_right.add(j)
    lone_left = [box for i, box in enumerate(left) if i not in used_left]
    lone_right = [box for j, box in enumerate(right) if j not in used_right]
    return pairs, lone_left, lone_right


def _pair_records(
    view: _View, box_a: _Box, box_b: _Box, match: str, distance: float
) -> list[Disagreement]:
    limits = view.limits
    yaw = yaw_error_deg(box_a.world, box_b.world)
    if match == "shared_track":
        view.shared_center.append(distance)
        view.shared_yaw.append(yaw)
    size_a, size_b = box_a.world.size_lwh, box_b.world.size_lwh
    sizes = (abs(size_a[0] - size_b[0]), abs(size_a[1] - size_b[1]), abs(size_a[2] - size_b[2]))
    values = (distance, yaw, *sizes)
    limit_of = (limits.center_m, limits.yaw_deg, limits.size_m, limits.size_m, limits.size_m)
    exceeded = tuple(
        name for name, value, limit in zip(EXCEEDED, values, limit_of, strict=True) if value > limit
    )
    common = Disagreement(
        kind="class",
        time_us=box_a.ann.time_us,
        agent_a=box_a.ann.agent_id,
        agent_b=box_b.ann.agent_id,
        score=SCORE_WEIGHTS["class"],
        row_a=box_a.row,
        row_b=box_b.row,
        track_id_a=box_a.ann.track_id,
        track_id_b=box_b.ann.track_id,
        category_a=box_a.ann.category,
        category_b=box_b.ann.category,
        center_a=box_a.world.center,
        match=match,
    )
    found: list[Disagreement] = []
    if exceeded:
        found.append(
            replace(
                common,
                kind="geometry",
                score=SCORE_WEIGHTS["geometry"],
                center_m=distance,
                yaw_deg=yaw,
                size_m=sizes,
                exceeded=exceeded,
            )
        )
    if box_a.ann.category != box_b.ann.category:
        found.append(common)
    return found


def _presence(view: _View, box: _Box, other: str) -> Disagreement:
    listed, adjacent = _listed_adjacent(view, box, other)
    return Disagreement(
        kind="presence",
        time_us=box.ann.time_us,
        agent_a=box.ann.agent_id,
        agent_b=other,
        score=SCORE_WEIGHTS[f"presence_{listed}"],
        row_a=box.row,
        track_id_a=box.ann.track_id,
        category_a=box.ann.category,
        center_a=box.world.center,
        listed_adjacent=listed,
        adjacent_time_us=adjacent,
        visibility_a=box.ann.visibility,
    )


def _listed_adjacent(
    view: _View, box: _Box, other: str
) -> tuple[str, tuple[int | None, int | None]]:
    """Whether ``other``'s list holds the box's track id at its label time just
    before and just after the box time (which ``other`` labels too), and those two
    times. This is what the lists say, not whether ``other`` could see the object."""
    stamps = view.times[other]
    index = bisect.bisect_left(stamps, box.ann.time_us)
    before = stamps[index - 1] if index > 0 else None
    after = stamps[index + 1] if index + 1 < len(stamps) else None
    track_id = box.ann.track_id
    if not view.observer_recorded or track_id is None or (before is None and after is None):
        return "unknown", (before, after)
    lists = view.lists[other]
    held_before = before is not None and track_id in lists[before].ids
    held_after = after is not None and track_id in lists[after].ids
    listed = ("neither", "after", "before", "both")[2 * held_before + held_after]
    return listed, (before, after)


def _nearest(stamps: Sequence[int], time_us: int) -> int:
    """The entry of the sorted, non-empty ``stamps`` closest to ``time_us``; a tie
    keeps the earlier one, as the scene format's nearest-time rule does."""
    index = bisect.bisect_left(stamps, time_us)
    if index == 0:
        return stamps[0]
    if index == len(stamps):
        return stamps[-1]
    before, after = stamps[index - 1], stamps[index]
    return before if time_us - before <= after - time_us else after


def _timing(view: _View, owner: str, other: str, time_us: int) -> Disagreement | None:
    near = _nearest(view.times[other], time_us)
    mutual = near not in view.lists[owner] and _nearest(view.times[owner], near) == time_us
    if mutual and near < time_us:
        return None  # the record at the earlier time already carries this gap
    gap_ms = abs(near - time_us) / 1000.0
    if gap_ms <= view.limits.timing_ms:
        return None
    # With a pose sample at this time the other agent was recorded: its list may be empty.
    has_pose = time_us in view.pose_times[other]
    return Disagreement(
        kind="timing",
        time_us=time_us,
        agent_a=owner,
        agent_b=other,
        score=SCORE_WEIGHTS["timing_with_pose" if has_pose else "timing"],
        other_time_us=near,
        gap_ms=gap_ms,
        agent_b_has_pose=has_pose,
    )


def without_paths(text: str, *paths: Path) -> str:
    """``text`` with the absolute forms of ``paths`` replaced by ``.``, longest first.

    Only a whole path is replaced, never the start of a longer name, and never a
    relative spelling: a short relative root such as ``data`` is part of other words.
    """
    forms: set[str] = set()
    for path in paths:
        for form in (path.resolve(), path.absolute()):
            if form != Path(form.anchor):
                forms.update((str(form), repr(str(form))[1:-1]))
    for form in sorted(forms, key=lambda item: (-len(item), item)):
        text = re.sub(rf"(?<![\w.-]){re.escape(form)}(?![\w-])", ".", text)
    return text


def scene_json(
    result: SceneDisagreement, *, directory: str, max_records: int = DEFAULT_MAX_RECORDS
) -> dict[str, object]:
    """One scene of the report. Counts, pairs and samples are always complete;
    ``records`` lists at most ``max_records`` (0 lists all), scored records first."""
    keep = kept_records(result.records, max_records)
    return {
        "scene_id": result.scene_id,
        "directory": directory,
        "seen_by": dict(result.seen_by),
        "agents": list(result.agents),
        "unlabelled_agents": list(result.unlabelled_agents),
        "boxes_unplaced": result.boxes_unplaced,
        "score": result.score,
        "counts": result.counts,
        "pairs": [asdict(pair) for pair in result.pairs],
        "shared_track": {
            "center_m": distribution(list(result.shared_center_m)).as_json(),
            "yaw_deg": distribution(list(result.shared_yaw_deg)).as_json(),
        },
        "samples": [asdict(sample) for sample in result.samples],
        "records": [result.records[index].to_json() for index in keep],
        "records_total": len(result.records),
        "records_omitted": len(result.records) - len(keep),
    }


def kept_records(records: Sequence[Disagreement], max_records: int) -> list[int]:
    """Indexes of the records to list, in order: all, or ``max_records`` of them with the
    scored ones first (0 lists all)."""
    keep = list(range(len(records)))
    if 0 < max_records < len(keep):
        keep.sort(key=lambda index: (records[index].score <= 0.0, index))
        keep = sorted(keep[:max_records])
    return keep


# --- one sample at a time, for the viewer's route -----------------------------------

VIEW_MAX_RECORDS = 1000


@dataclass(frozen=True)
class SceneView:
    """``scene_disagreement`` of one scene, kept to answer the viewer one sample at a time.

    ``positions[row]`` is the place of annotation ``row`` among the boxes of its own time,
    in table order: the index of that box in the viewer's frame document.
    """

    result: SceneDisagreement
    limits: DisagreementThresholds
    lengths: tuple[float, ...]
    positions: tuple[int, ...]
    id_pairs_beyond_gate: int

    @classmethod
    def of(cls, scene: Scene, limits: DisagreementThresholds, adapter: str | None) -> SceneView:
        result = scene_disagreement(scene, thresholds=limits, adapter=adapter)
        seen: dict[int, int] = {}
        positions: list[int] = []
        for ann in scene.annotations:
            positions.append(seen.get(ann.time_us, 0))
            seen[ann.time_us] = positions[-1] + 1
        view = cls(result, limits, tuple(a.size_lwh[0] for a in scene.annotations), (), 0)
        far = sum(view.beyond_gate(record) for record in result.records)
        return replace(view, positions=tuple(positions), id_pairs_beyond_gate=far)

    def gate_m(self, record: Disagreement) -> float | None:
        """The pairing gate of a record's two boxes, or None for a record of one box."""
        if record.row_a is None or record.row_b is None:
            return None
        return pair_gate_m(self.limits, self.lengths[record.row_a], self.lengths[record.row_b])

    def beyond_gate(self, record: Disagreement) -> bool:
        """A pair taken as one object only by its shared track id, whose centres are further
        apart than the pairing gate: on a dataset that reuses ids, possibly two objects."""
        gate = self.gate_m(record)
        distance = record.center_m
        return gate is not None and distance is not None and distance > gate

    def at(self, time_us: int, *, max_records: int = VIEW_MAX_RECORDS) -> dict[str, object]:
        """The scene summary, every sample's score, and the records at ``time_us`` (at most
        ``max_records``, scored ones first), each with its boxes' places in the frame."""
        result = self.result
        start = bisect.bisect_left(result.records, time_us, key=lambda record: record.time_us)
        end = bisect.bisect_right(result.records, time_us, key=lambda record: record.time_us)
        here = result.records[start:end]
        keep = kept_records(here, max_records)
        sample = next((item for item in result.samples if item.time_us == time_us), None)
        return {
            "scene_id": result.scene_id,
            "thresholds": self.limits.to_json(),
            "score_rule": {
                "formula": SCORE_FORMULA,
                "unit": SCORE_UNIT,
                "weights": dict(SCORE_WEIGHTS),
            },
            "seen_by": dict(result.seen_by),
            "agents": list(result.agents),
            "unlabelled_agents": list(result.unlabelled_agents),
            "boxes_unplaced": result.boxes_unplaced,
            "score": result.score,
            "counts": result.counts,
            "id_pairs_beyond_gate": self.id_pairs_beyond_gate,
            "samples": [{"time_us": item.time_us, "score": item.score} for item in result.samples],
            "time_us": time_us,
            "sample": None if sample is None else asdict(sample),
            "records": [self._entry(here[index]) for index in keep],
            "records_total": len(here),
            "records_omitted": len(here) - len(keep),
            "max_records": max_records,
        }

    def _entry(self, record: Disagreement) -> dict[str, object]:
        def place(row: int | None) -> int | None:
            return None if row is None else self.positions[row]

        return {
            "record": record.to_json(),
            "box_a": place(record.row_a),
            "box_b": place(record.row_b),
            "pair_gate_m": self.gate_m(record),
        }


def disagreement_report(
    root: Path,
    thresholds: DisagreementThresholds | None = None,
    *,
    max_records: int = DEFAULT_MAX_RECORDS,
) -> dict[str, object]:
    """Read every scene directory under ``root`` (or ``root`` itself) without its
    points and return the JSON-ready report. A scene that cannot be read is a row
    of ``unreadable`` and does not stop the run. The path of ``root`` is not written:
    a scene is named by its folder name under ``root`` (the name of ``root`` when it
    is the scene), and the absolute paths of the scene and of ``root`` are taken out
    of error texts."""
    limits = DisagreementThresholds() if thresholds is None else thresholds
    if max_records < 0:
        raise DisagreementError(
            f"max_records is {max_records}. Give 0 to list every record, or a positive number."
        )
    folder = root.resolve()
    try:
        paths = scene_directories(folder) if folder.is_dir() else None
    except OSError as error:
        raise DisagreementError(
            f"cannot list {root}: {error}. Check that the folder exists and that you may read it."
        ) from None
    if paths is None:
        raise DisagreementError(
            f"not a directory: {root}. Give a scene directory or a directory of scene directories."
        )
    if not paths:
        raise DisagreementError(
            f"no scene directory under {root}: a scene directory holds manifest.json. "
            "Check the path, or prepare the dataset first."
        )
    scenes: list[dict[str, object]] = []
    unreadable: list[dict[str, object]] = []
    totals = dict.fromkeys(COUNT_KEYS, 0)
    score = 0.0
    for path in paths:
        try:
            scene = read_scene(path, points=False)
        except (OSError, ValueError, KeyError, CoperceiveError) as exc:
            # KeyError: the reader's own error for a manifest without schema_version.
            text = without_paths(f"{type(exc).__name__}: {exc}", path, folder, root)
            unreadable.append({"directory": path.name, "error": text})
            continue
        result = scene_disagreement(scene, thresholds=limits, adapter=adapter_name(path))
        for key, value in result.counts.items():
            totals[key] += value
        score += result.score
        scenes.append(scene_json(result, directory=path.name, max_records=max_records))
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "thresholds": limits.to_json(),
        "score": {"formula": SCORE_FORMULA, "unit": SCORE_UNIT, "weights": dict(SCORE_WEIGHTS)},
        "max_records": max_records,
        "summary": {
            "scenes": len(scenes),
            "unreadable": len(unreadable),
            "score": score,
            "counts": totals,
        },
        "scenes": scenes,
        "unreadable": unreadable,
    }


# --- the report file: checker, writer, text summary --------------------------------
#
# The shape of a version 1 report, kept by hand in step with
# docs/spec/disagreement.schema.json. A string names a value rule, a tuple is a choice
# of constants, a dict is an object with exactly those keys, a one-item list is a list
# of that shape and a longer list is a list of exactly those items.


def _is_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return isinstance(value, int) or math.isfinite(value)


def _is_integer(value: object) -> bool:
    """An integer as JSON Schema reads it: 5 and 5.0, not true."""
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and value.is_integer())


def _is_count(value: object) -> bool:
    return _is_integer(value) and cast(float, value) >= 0


def _is_amount(value: object) -> bool:
    return _is_number(value) and cast(float, value) >= 0


def _is_text(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _is_exceeded(value: object) -> bool:
    if not isinstance(value, list) or not value:
        return False
    return all(item in EXCEEDED for item in cast(list[object], value))


def _table(value: object) -> dict[str, object] | None:
    """``value`` as a string-keyed dict, or None when it is not an object."""
    if not isinstance(value, dict):
        return None
    return {str(key): item for key, item in cast(dict[object, object], value).items()}


_VALUE_RULES: Mapping[str, tuple[str, Callable[[object], bool]]] = {
    "int": ("an integer", _is_integer),
    "int?": ("an integer or null", lambda value: value is None or _is_integer(value)),
    "count": ("an integer of at least 0", _is_count),
    "number": ("a number", _is_number),
    "number?": ("a number or null", lambda value: value is None or _is_number(value)),
    "amount": ("a number of at least 0", _is_amount),
    "yaw": ("a number from 0 to 180", lambda v: _is_amount(v) and cast(float, v) <= 180),
    "text": ("a non-empty string", _is_text),
    "text?": ("a non-empty string or null", lambda value: value is None or _is_text(value)),
    "bool": ("true or false", lambda value: isinstance(value, bool)),
    "exceeded": (f"a non-empty list of {', '.join(EXCEEDED)}", _is_exceeded),
}
_COUNTS: dict[str, object] = {key: "count" for key in COUNT_KEYS}
_DISTRIBUTION: dict[str, object] = {
    "count": "count",
    "min": "number?",
    "p05": "number?",
    "median": "number?",
    "p95": "number?",
    "max": "number?",
}
_HEAD: dict[str, object] = {
    "kind": KINDS,
    "time_us": "int",
    "agent_a": "text",
    "agent_b": "text",
    "score": "amount",
}
_BOX_A: dict[str, object] = {
    "row_a": "count",
    "track_id_a": "text?",
    "category_a": "text",
    "center_a": ["number", "number", "number"],
}
_BOX_B: dict[str, object] = {
    "match": MATCHES,
    "row_b": "count",
    "track_id_b": "text?",
    "category_b": "text",
}
_RECORD_SHAPES: Mapping[str, dict[str, object]] = {
    "presence": {
        **_HEAD,
        **_BOX_A,
        "listed_adjacent": LISTED_ADJACENT,
        "adjacent_time_us": ["int?", "int?"],
        "visibility_a": "number?",
    },
    "geometry": {
        **_HEAD,
        **_BOX_A,
        **_BOX_B,
        "center_m": "amount",
        "yaw_deg": "yaw",
        "size_m": ["amount", "amount", "amount"],
        "exceeded": "exceeded",
    },
    "class": {**_HEAD, **_BOX_A, **_BOX_B},
    "timing": {**_HEAD, "other_time_us": "int", "gap_ms": "amount", "agent_b_has_pose": "bool"},
}
_SCENE_SHAPE: dict[str, object] = {
    "scene_id": "text",
    "directory": "text",
    "seen_by": {"available": "bool", "dataset": "text", "field": "text"},
    "agents": ["text"],
    "unlabelled_agents": ["text"],
    "boxes_unplaced": "count",
    "score": "amount",
    "counts": _COUNTS,
    "pairs": [
        {
            "agent_a": "text",
            "agent_b": "text",
            "samples_compared": "count",
            "samples_skipped": "count",
            "samples_offset": "count",
            "samples_offset_with_pose": "count",
            "matched": dict.fromkeys(MATCHES, "count"),
            "counts": _COUNTS,
        }
    ],
    "shared_track": {"center_m": _DISTRIBUTION, "yaw_deg": _DISTRIBUTION},
    "samples": [{"time_us": "int", "score": "amount", "counts": _COUNTS}],
    "records": "records",
    "records_total": "count",
    "records_omitted": "count",
}
_REPORT_SHAPE: dict[str, object] = {
    "format": (FORMAT,),
    "format_version": (FORMAT_VERSION,),
    "thresholds": dict.fromkeys((item.name for item in fields(DisagreementThresholds)), "amount"),
    "score": {
        "formula": "text",
        "unit": (SCORE_UNIT,),
        "weights": dict.fromkeys(COUNT_KEYS, "amount"),
    },
    "max_records": "count",
    "summary": {"scenes": "count", "unreadable": "count", "score": "amount", "counts": _COUNTS},
    "scenes": [_SCENE_SHAPE],
    "unreadable": [{"directory": "text", "error": "text"}],
}


def _check(value: object, shape: object, path: str, problems: list[str]) -> None:
    if shape == "records":
        rows = cast(list[object], value) if isinstance(value, list) else None
        if rows is None:
            problems.append(f"{path}: expected a list")
        for index, row in enumerate(rows or []):
            record = _table(row)
            kind = None if record is None else record.get("kind")
            if isinstance(kind, str) and kind in _RECORD_SHAPES:
                _check(row, _RECORD_SHAPES[kind], f"{path}[{index}]", problems)
            else:
                problems.append(f"{path}[{index}].kind: expected one of {', '.join(KINDS)}")
    elif isinstance(shape, str):
        description, accepts = _VALUE_RULES[shape]
        if not accepts(value):
            problems.append(f"{path}: expected {description}")
    elif isinstance(shape, tuple):
        choices = cast(tuple[object, ...], shape)
        # A string equals a string and a number a number (1.0 is 1), as in JSON Schema.
        kind = _is_text if isinstance(choices[0], str) else _is_integer
        if not (kind(value) and value in choices):
            problems.append(f"{path}: expected {' or '.join(str(choice) for choice in choices)}")
    elif isinstance(shape, list):
        parts = cast(list[object], shape)
        items = cast(list[object], value) if isinstance(value, list) else None
        if items is None or (len(parts) > 1 and len(items) != len(parts)):
            wanted = "a list" if len(parts) == 1 else f"a list of {len(parts)} items"
            problems.append(f"{path}: expected {wanted}")
            return
        for index, item in enumerate(items):
            _check(item, parts[min(index, len(parts) - 1)], f"{path}[{index}]", problems)
    else:
        keys = cast(dict[str, object], shape)
        table = _table(value)
        if table is None:
            problems.append(f"{path}: expected an object")
            return
        problems.extend(f"{path}: missing {key}" for key in keys if key not in table)
        problems.extend(f"{path}: unexpected {key}" for key in table if key not in keys)
        for key, child in keys.items():
            if key in table:
                _check(table[key], child, f"{path}.{key}", problems)


def check_report(document: object) -> list[str]:
    """Problems that stop a reader of a version 1 report; empty when there are none.

    A report with a higher ``format_version`` gets one problem that says so.
    """
    top = _table(document)
    version = None if top is None else top.get("format_version")
    if _is_integer(version) and cast(float, version) > FORMAT_VERSION:
        newer = (
            f"$.format_version: this report is version {int(cast(float, version))} and this build "
            f"reads version {FORMAT_VERSION}. Update Coperceive to read it."
        )
        return [newer]
    problems: list[str] = []
    _check(document, _REPORT_SHAPE, "$", problems)
    return problems


def report_text(report: Mapping[str, object]) -> str:
    """``report`` as JSON text, checked first: a report that does not check is refused."""
    problems = check_report(dict(report))
    if problems:
        raise DisagreementError(
            f"the report is not a valid {FORMAT} document ({len(problems)} problems, first: "
            f"{problems[0]}). Nothing was written or printed; please report this as a bug."
        )
    return json.dumps(report, indent=2, allow_nan=False) + "\n"


def write_report(path: Path, report: Mapping[str, object]) -> None:
    """Check ``report`` and write it as JSON; nothing is written when it does not check."""
    text = report_text(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def render_summary(report: Mapping[str, object], *, top: int = 5) -> str:
    """A short plain-text summary: one line per scene and the highest-scoring samples."""
    limits = cast(dict[str, float], report["thresholds"])
    summary = cast(dict[str, object], report["summary"])
    thresholds = (
        f"Thresholds: centre {limits['center_m']:g} m, yaw {limits['yaw_deg']:g} deg, "
        f"size {limits['size_m']:g} m per axis, timing {limits['timing_ms']:g} ms. "
        f"Matching gate: max({limits['match_center_m']:g} m, "
        f"{limits['match_size_fraction']:g} x the longer box length)."
    )
    score = (
        "Score, in records: geometry + class + timing where the other agent has no pose at "
        "that time + presence where the other agent lists the object just before and just "
        f"after. Total {cast(float, summary['score']):g}."
    )
    columns = (
        "geometry\tclass\ttiming\ttiming with pose\t"
        f"presence {'/'.join(LISTED_ADJACENT)}\tpairs\tsamples\tobserver"
    )
    lines = [
        f"Agent disagreement. Scenes read: {summary['scenes']}, not read: {summary['unreadable']}.",
        thresholds,
        score,
        "",
        f"scene\tscore\t{columns}",
    ]
    ranked: list[tuple[float, str, int]] = []
    for scene in cast(list[dict[str, object]], report["scenes"]):
        counts = cast(dict[str, int], scene["counts"])
        samples = cast(list[dict[str, object]], scene["samples"])
        recorded = cast(dict[str, object], scene["seen_by"])["available"] is True
        presence = "/".join(str(counts[f"presence_{value}"]) for value in LISTED_ADJACENT)
        lines.append(
            f"{scene['directory']}\t{cast(float, scene['score']):g}\t{counts['geometry']}\t"
            f"{counts['class']}\t{counts['timing']}\t{counts['timing_with_pose']}\t{presence}\t"
            f"{len(cast(list[object], scene['pairs']))}\t{len(samples)}\t"
            f"{'recorded' if recorded else 'not recorded'}"
        )
        for sample in samples:
            value = cast(float, sample["score"])
            if value > 0:
                ranked.append((-value, str(scene["directory"]), cast(int, sample["time_us"])))
    for row in cast(list[dict[str, object]], report["unreadable"]):
        lines.append(f"{row['directory']}\tnot read: {row['error']}")
    if ranked:
        lines.extend(["", f"Highest-scoring samples (scene, time_us, score), at most {top}:"])
        for negative, directory, time_us in sorted(ranked)[:top]:
            lines.append(f"{directory}\t{time_us}\t{-negative:g}")
    return "\n".join(lines) + "\n"


# --- command line ------------------------------------------------------------------


def add_threshold_options(command: argparse.ArgumentParser) -> None:
    """One option per threshold of the analysis, with its default."""
    defaults = DisagreementThresholds()
    options = (
        ("center_m", "M", "Report a pair whose centres are more than M metres apart (3D)."),
        ("yaw_deg", "DEG", "Report a pair whose headings differ by more than DEG degrees."),
        ("size_m", "M", "Report a pair with a length, width or height difference above M metres."),
        ("timing_ms", "MS", "Report a label time more than MS ms from the other agent's nearest."),
        ("match_center_m", "M", "Pair boxes without a common id within max(M, FRACTION x length)."),
        ("match_size_fraction", "FRACTION", "The FRACTION of the longer box length in that gate."),
    )
    for name, metavar, text in options:
        default = cast(float, getattr(defaults, name))
        command.add_argument(
            f"--{name.replace('_', '-')}",
            type=float,
            default=default,
            metavar=metavar,
            help=f"{text} Default {default:g}.",
        )


def thresholds_of(args: argparse.Namespace) -> DisagreementThresholds:
    """The thresholds given with :func:`add_threshold_options`."""
    names = [item.name for item in fields(DisagreementThresholds)]
    return DisagreementThresholds(**{name: getattr(args, name) for name in names})


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:  # type: ignore[type-arg]
    command = sub.add_parser(
        "disagreement",
        help="Report where the agents' ground truth disagrees, per scene.",
        description="Compare the per-agent ground truth of prepared scenes in the world frame: "
        "objects one agent has and another does not, the same object with a pose, size or class "
        "difference, and label times that do not line up. Point data is not read and the scenes "
        "are not changed.",
    )
    command.add_argument("root", help="A scene directory, or a directory of scene directories.")
    command.add_argument(
        "--json",
        nargs="?",
        const="-",
        default=None,
        metavar="PATH",
        help="Write the report (schema docs/spec/disagreement.schema.json) to this path, "
        "or print it when the path is omitted. Without --json a text summary is printed.",
    )
    add_threshold_options(command)
    command.add_argument(
        "--max-records",
        type=int,
        default=DEFAULT_MAX_RECORDS,
        metavar="N",
        help="List at most N records per scene in the report, scored records first; "
        f"0 lists all. Counts and scores always cover every record. Default {DEFAULT_MAX_RECORDS}.",
    )
    command.set_defaults(func=disagreement_command)


def disagreement_command(args: argparse.Namespace) -> None:
    try:
        report = disagreement_report(
            Path(args.root), thresholds_of(args), max_records=args.max_records
        )
    except DisagreementError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from None
    to_stdout = args.json == "-"
    try:  # the report is checked before anything is printed or written
        text = report_text(report) if to_stdout else ""
        if args.json is not None and not to_stdout:
            write_report(Path(args.json), report)
    except DisagreementError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None
    except OSError as error:
        print(
            f"cannot write {args.json}: {error}. Give a path in a folder you can write to.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    if to_stdout:
        print(text, end="")
        return
    print(render_summary(report), end="")
    if args.json is not None:
        print(f"wrote {args.json}", file=sys.stderr)
