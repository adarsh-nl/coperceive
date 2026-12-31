# SPDX-License-Identifier: Apache-2.0
"""The review queue: where the agents' ground truth disagrees, in the order to look at it.

Records, scores, thresholds and the order inside a sample are
:func:`coperceive.disagreement.scene_disagreement`'s; there is no second score. Scenes and
the samples of a scene come highest score first, and at equal scores by folder name and by
time. The queue is made for the scene with the patch applied: a record that the edits removed
is listed apart, as resolved, or as replaced when the disagreement only took another form.
Records of identical rows, which no key can tell apart, are one entry with a count.

A mark (a ``review`` entry of the patch) names an entry by :class:`ReviewKey` and keeps what
the person saw: the thresholds, a digest of the boxes' values and a digest of the record's.
It holds only while all three are the same. Otherwise it is stale and the entry is back.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from coperceive.adapters.scene_paths import ScenePathError, safe_scene_id
from coperceive.disagreement import (
    Disagreement,
    DisagreementThresholds,
    SceneView,
    kept_records,
    without_paths,
)
from coperceive.errors import CoperceiveError
from coperceive.evaluation.evaluate import world_box
from coperceive.model import Annotation, Scene
from coperceive.patches.apply import PatchedScene, apply_patch_with_keys
from coperceive.patches.files import PatchConflict, PatchMissing, read_patch_file
from coperceive.patches.format import (
    PATCHES_DIR,
    REVIEW_LIMITS,
    BoxKey,
    Edit,
    Patch,
    PatchError,
    Review,
    ReviewKey,
    row_digest,
)
from coperceive.seen_by import adapter_name
from coperceive.store import read_scene

FORMAT = "coperceive-review-queue"
FORMAT_VERSION = 1
#: Entries listed per scene unless asked otherwise, and the most one answer of the app lists.
DEFAULT_MAX_ENTRIES = 200
MAX_ENTRIES = 1000


@dataclass(frozen=True)
class QueueEntry:
    """One record as an entry of the queue; ``count`` is above 1 where identical rows give the
    same record that many times. ``state`` is ``open``, ``reviewed``, ``stale`` (its mark does
    not hold any more: ``stale_because`` names what changed, of ``boxes``, ``thresholds`` and
    ``record``), ``resolved`` (the patch's edits removed it) or ``replaced`` (they removed it,
    and the entries ``replaced_by`` took its place)."""

    record: Disagreement
    key: ReviewKey
    boxes_sha256: str
    record_sha256: str
    sample_score: float
    pair_gate_m: float | None
    count: int
    state: str
    stale_because: tuple[str, ...] = ()
    replaced_by: tuple[ReviewKey, ...] = ()
    mark: Review | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "state": self.state,
            "stale_because": list(self.stale_because),
            "replaced_by": [key_json(key) for key in self.replaced_by],
            "sample_score": self.sample_score,
            "record": self.record.to_json(),
            "count": self.count,
            "pair_gate_m": self.pair_gate_m,
            "boxes": boxes_json(self.key),
            "boxes_sha256": self.boxes_sha256,
            "record_sha256": self.record_sha256,
            "mark": None if self.mark is None else self.mark.id,
            "note": None if self.mark is None else self.mark.note,
        }


@dataclass(frozen=True)
class Analysis:
    """The entries of a scene with a patch's ``edits`` applied, before any mark, and in
    ``gone`` those of the stored scene that are not there any more. It stays the same while the
    scene, the edits, the thresholds and the adapter do."""

    scene: Scene
    edits: tuple[Edit, ...]
    limits: DisagreementThresholds
    adapter: str | None
    stored: SceneView
    current: SceneView
    entries: tuple[QueueEntry, ...]
    gone: tuple[QueueEntry, ...]


@dataclass(frozen=True)
class ReviewQueue:
    """An analysis with the marks of a patch. ``unused_marks`` counts the marks in effect
    whose entry is not in the queue any more."""

    analysis: Analysis
    patch: Patch | None
    entries: tuple[QueueEntry, ...]
    unused_marks: int

    @property
    def score(self) -> float:
        return self.analysis.current.result.score


def boxes_json(key: ReviewKey) -> list[dict[str, str]]:
    return [
        {"row": box.row} if box.row is not None else {"added_by": cast(str, box.added_by)}
        for box in key.boxes
    ]


def key_json(key: ReviewKey) -> dict[str, object]:
    head = {"kind": key.kind, "time_us": key.time_us}
    return {**head, "agent_a": key.agent_a, "agent_b": key.agent_b, "boxes": boxes_json(key)}


def _digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rounded(value: object) -> object:
    """Numbers to 6 decimals (a micrometre), so that a mark made on one computer holds on
    another whose last bit of a transform differs."""
    if isinstance(value, float):
        return round(value, 6) + 0.0  # never -0.0
    if isinstance(value, (list, tuple)):
        return [_rounded(item) for item in cast(Sequence[object], value)]
    return value


def _box_values(box: Annotation) -> list[object]:
    q = box.box_from_rpy
    turned = (q.qw, q.qx, q.qy, q.qz)
    named = [box.agent_id, box.track_id, box.category, box.frame.value]
    return [*named, box.center, box.size_lwh, turned, box.visibility]


def _place(scene: Scene, box: Annotation) -> list[object]:
    """Centre and rotation of a box in the world frame, as the analysis placed it."""
    placed = (box.center, box.size_lwh, box.box_from_rpy, box.frame)
    world = world_box(scene, box.agent_id, box.time_us, *placed)
    q = world.rotation
    return [world.center, (q.qw, q.qx, q.qy, q.qz)]


def _keys(scene: Scene, keys: Sequence[BoxKey] | None) -> Callable[[Disagreement], ReviewKey]:
    """The key of a record of ``scene``; without ``keys`` its boxes are the scene's own rows."""
    held: dict[int, BoxKey] = {}

    def box(row: int) -> BoxKey:
        if row not in held:
            digest = None if keys is not None else row_digest(scene.annotations[row])
            held[row] = BoxKey(row=digest) if keys is None else keys[row]
        return held[row]

    def key(record: Disagreement) -> ReviewKey:
        rows = [row for row in (record.row_a, record.row_b) if row is not None]
        boxes = tuple(box(row) for row in rows)
        return ReviewKey(record.kind, record.time_us, record.agent_a, record.agent_b, boxes)

    return key


def _ordered(
    view: SceneView, scene: Scene, named: Sequence[tuple[ReviewKey, Disagreement]], state: str
) -> tuple[QueueEntry, ...]:
    scores = {sample.time_us: sample.score for sample in view.result.samples}
    # A stable sort: the records of one sample keep the order of the analysis.
    same: dict[ReviewKey, list[Disagreement]] = {}
    for key, record in sorted(named, key=lambda item: (-scores[item[1].time_us], item[1].time_us)):
        same.setdefault(key, []).append(record)
    entries: list[QueueEntry] = []
    for key, (record, *others) in same.items():
        rows = [row for row in (record.row_a, record.row_b) if row is not None]
        boxes = [scene.annotations[row] for row in rows]
        count = 1 + len(others)
        said = {
            name: _rounded(value)
            for name, value in record.to_json().items()
            # Not places in a table, the weight, or how the pair was found: the pair is named.
            if name not in ("row_a", "row_b", "score", "match")
        }
        # A record prints the place of agent A's box only: with other poses the boxes can be
        # elsewhere while every value of the record is the same.
        said["places"] = [_rounded(_place(scene, box)) for box in boxes]
        said["count"] = count
        entries.append(
            QueueEntry(
                record=record,
                key=key,
                boxes_sha256=_digest([_rounded(_box_values(box)) for box in boxes]),
                record_sha256=_digest(said),
                sample_score=scores[record.time_us],
                pair_gate_m=view.gate_m(record),
                count=count,
                state=state,
            )
        )
    return tuple(entries)


_New = dict[tuple[int | None, frozenset[str]], list[ReviewKey]]


def _took_place(entry: QueueEntry, new: _New) -> QueueEntry:
    """A gone entry as ``resolved``, or as ``replaced`` when the edits made another entry between
    the same two agents out of it: at its time (or the other label time of a ``timing`` entry),
    about one of its boxes. One of the two without a box is about everything at that time."""
    record, boxes = entry.record, set(entry.key.boxes)
    pair = frozenset((record.agent_a, record.agent_b))
    names = tuple(
        key
        for time_us in (record.time_us, record.other_time_us)
        for key in new.get((time_us, pair), ())
        if not boxes or not key.boxes or not boxes.isdisjoint(key.boxes)
    )
    return replace(entry, state="replaced", replaced_by=names) if names else entry


def analyse(
    scene: Scene,
    patch: Patch | None,
    limits: DisagreementThresholds,
    adapter: str | None,
    *,
    stored: SceneView | None = None,
    applied: tuple[PatchedScene, tuple[BoxKey, ...]] | None = None,
) -> Analysis:
    """Compare the agents' boxes in the scene as stored and with ``patch`` applied. ``stored``
    and ``applied`` are ``SceneView.of`` and ``apply_patch_with_keys`` of the same scene and
    patch, where the caller has them. Raises :class:`PatchError` when the patch does not
    apply to the scene."""
    stored = SceneView.of(scene, limits, adapter) if stored is None else stored
    now, keys, current = scene, None, stored
    if patch is not None:
        patched, keys = apply_patch_with_keys(scene, patch) if applied is None else applied
        now = patched.scene
        if patch.edits:
            current = SceneView.of(now, limits, adapter)
    name = _keys(now, keys)
    entries = _ordered(
        current, now, [(name(record), record) for record in current.result.records], "open"
    )
    gone: tuple[QueueEntry, ...] = ()
    if current is not stored:
        name = _keys(scene, None)
        before = [(name(record), record) for record in stored.result.records]
        left, known = {entry.key for entry in entries}, {key for key, _record in before}
        new: _New = {}
        for key in (entry.key for entry in entries if entry.key not in known):
            pair = frozenset((key.agent_a, key.agent_b))
            new.setdefault((key.time_us, pair), []).append(key)
        lost = _ordered(stored, scene, [item for item in before if item[0] not in left], "resolved")
        gone = tuple(_took_place(entry, new) for entry in lost)
    return Analysis(
        scene=scene,
        edits=() if patch is None else patch.edits,
        limits=limits,
        adapter=adapter,
        stored=stored,
        current=current,
        entries=entries,
        gone=gone,
    )


def _thresholds(limits: DisagreementThresholds) -> tuple[float, ...]:
    values = limits.to_json()
    return tuple(values[name] for name in REVIEW_LIMITS)


def review_queue(analysis: Analysis, patch: Patch | None) -> ReviewQueue:
    """The analysis with the marks of ``patch`` that are in effect. The last review of an
    entry counts: a mark, or the mark taken back."""
    last: dict[ReviewKey, Review] = {}
    for review in () if patch is None else patch.reviews:
        last[review.key] = review
    marks = {key: review for key, review in last.items() if review.reviewed}
    limits = _thresholds(analysis.limits)

    def marked(entry: QueueEntry) -> QueueEntry:
        mark = marks.get(entry.key)
        if mark is None:
            return entry
        changed = [
            *(("boxes",) if mark.boxes_sha256 != entry.boxes_sha256 else ()),
            *(("thresholds",) if mark.thresholds != limits else ()),
        ]
        if not changed and mark.record_sha256 != entry.record_sha256:
            changed = ["record"]  # a pose, a neighbouring label time or list, or the count
        state = "stale" if changed else "reviewed"
        return replace(entry, state=state, stale_because=tuple(changed), mark=mark)

    entries = tuple(marked(entry) for entry in analysis.entries)
    used = {entry.key for entry in entries}
    return ReviewQueue(analysis, patch, entries, sum(1 for key in marks if key not in used))


def queue_document(
    queue: ReviewQueue,
    *,
    kind: str | None = None,
    unreviewed: bool = False,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> dict[str, object]:
    """The queue of one scene as the app's route and ``coperceive patches queue --json`` give
    it. ``progress`` always counts the whole queue. ``entries`` and ``gone`` list what the
    filters leave, at most ``max_entries`` each (0 lists all); when some are left out, records
    with a score stay before those without."""
    analysis = queue.analysis
    states = Counter(entry.state for entry in (*queue.entries, *analysis.gone))

    def listed(items: Sequence[QueueEntry]) -> tuple[list[dict[str, object]], int]:
        chosen = [entry for entry in items if kind is None or entry.record.kind == kind]
        if unreviewed:
            chosen = [entry for entry in chosen if entry.state in ("open", "stale")]
        keep = kept_records([entry.record for entry in chosen], max_entries)
        return [chosen[index].to_json() for index in keep], len(chosen)

    entries, total = listed(queue.entries)
    gone, gone_total = listed(analysis.gone)
    return {
        "scene_id": analysis.scene.scene_id,
        "patch_id": None if queue.patch is None else queue.patch.patch_id,
        "log_entries": 0 if queue.patch is None else len(queue.patch.history),
        "thresholds": analysis.limits.to_json(),
        "seen_by": dict(analysis.current.result.seen_by),
        "score": queue.score,
        "stored_score": analysis.stored.result.score,
        "progress": {
            "entries": len(queue.entries),
            "reviewed": states["reviewed"],
            "stale": states["stale"],
            "resolved": states["resolved"],
            "replaced": states["replaced"],
            "unused_marks": queue.unused_marks,
        },
        "kind": kind,
        "unreviewed": unreviewed,
        "entries": entries,
        "entries_total": total,
        "gone": gone,
        "gone_total": gone_total,
    }


def review_entry(
    queue: ReviewQueue,
    key: ReviewKey,
    *,
    reviewed: bool,
    boxes_sha256: str,
    record_sha256: str,
    note: str | None = None,
) -> dict[str, object]:
    """The log entry, without its id, that marks an entry of the queue as reviewed, or takes
    its mark back. The digests are those the entry was shown with; when the queue has no such
    entry now, or with other values, :class:`PatchConflict` says so and nothing is marked."""
    entry = next((item for item in queue.entries if item.key == key), None)
    if entry is None or (entry.boxes_sha256, entry.record_sha256) != (boxes_sha256, record_sha256):
        raise PatchConflict(
            "this entry of the review queue is not there any more, or not as it was shown: a box, "
            "a pose or a threshold changed. Nothing was written: read the queue again."
        )
    if not reviewed and entry.mark is None:
        raise PatchError("this entry is not marked as reviewed, so there is no mark to take back.")
    limits = dict(zip(REVIEW_LIMITS, _thresholds(queue.analysis.limits), strict=True))
    return {
        "entry": "review",
        "reviewed": reviewed,
        **key_json(key),
        "thresholds": limits,
        "boxes_sha256": boxes_sha256,
        "record_sha256": record_sha256,
        **({} if note is None else {"note": note}),
    }


@dataclass(frozen=True)
class FolderQueue:
    """The queue of one scene folder, or ``error``: why there is none, without a path.
    ``has_patch``: the scene has a patch of the id asked for, usable or not."""

    queue: ReviewQueue | None
    error: str | None
    has_patch: bool


def _refuse_unsafe(scene_id: str) -> None:
    """Raise :class:`PatchError` for a scene id that is no single folder name. It is read from
    the manifest, which anyone can have written, and names the folder of the patches: with
    such an id nothing is looked for, not even whether the place exists."""
    try:
        safe_scene_id(scene_id)
    except ScenePathError as error:
        raise PatchError(
            f"{error}. The scene's manifest.json records this id, and the scene's patches are "
            "found by it. Prepare the scene again under an id that is one folder name."
        ) from None


def folder_queue(
    scenes: Path,
    folder: Path,
    limits: DisagreementThresholds,
    *,
    patch_id: str | None = None,
    patches: Path | None = None,
) -> FolderQueue:
    """The queue of the scene ``folder`` of ``scenes``, read from disk: with the patch
    ``patch_id`` applied and with its marks where the scene has one, else as it is stored.
    Both :func:`library_queue` and the app's list of scenes are made of this."""
    kept_in = scenes / PATCHES_DIR if patches is None else patches
    has_patch = False
    try:
        scene = read_scene(folder, points=False)
        patch = None
        if patch_id is not None:
            _refuse_unsafe(scene.scene_id)
        # Finding a patch's place looks at every scene of the folder: only where one can be.
        if patch_id is not None and os.path.lexists(kept_in / scene.scene_id):
            try:
                patch = read_patch_file(scenes, scene.scene_id, patch_id, patches=patches)[2]
            except PatchMissing:
                pass
            except PatchError:
                has_patch = True  # a patch of that id is there, but cannot be used
                raise
            else:
                has_patch = True
        queue = review_queue(analyse(scene, patch, limits, adapter_name(folder)), patch)
    except (OSError, ValueError, KeyError, CoperceiveError) as error:
        kind_of = "" if isinstance(error, PatchError) else f"{type(error).__name__}: "
        roots = (folder, scenes) if patches is None else (folder, scenes, patches)
        return FolderQueue(None, without_paths(f"{kind_of}{error}", *roots), has_patch)
    return FolderQueue(queue, None, has_patch)


def library_queue(
    scenes: Path,
    folders: Sequence[Path],
    limits: DisagreementThresholds,
    *,
    patch_id: str | None = None,
    patches: Path | None = None,
    kind: str | None = None,
    unreviewed: bool = False,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> dict[str, object]:
    """The queues of the scene ``folders`` of ``scenes``, highest scene score first. With
    ``patch_id`` each scene that has a patch of that id is taken with it applied and with its
    marks; the others are as they are stored, and ``scenes_with_patch`` counts the former. A
    scene that cannot be read, or whose patch cannot be used, is a row of ``unreadable`` and
    does not stop the run."""
    found: list[tuple[float, str, dict[str, object]]] = []
    having = 0
    unreadable: list[dict[str, str]] = []
    for folder in folders:
        made = folder_queue(scenes, folder, limits, patch_id=patch_id, patches=patches)
        having += made.has_patch
        if made.queue is None:
            unreadable.append({"directory": folder.name, "error": made.error or ""})
            continue
        document = queue_document(
            made.queue, kind=kind, unreviewed=unreviewed, max_entries=max_entries
        )
        found.append((made.queue.score, folder.name, document))
    found.sort(key=lambda item: (-item[0], item[1]))
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "thresholds": limits.to_json(),
        "patch_id": patch_id,
        "scenes_with_patch": None if patch_id is None else having,
        "scenes": [{"directory": name, "queue": document} for _score, name, document in found],
        "unreadable": unreadable,
    }
