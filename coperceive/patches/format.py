# SPDX-License-Identifier: Apache-2.0
"""The annotation patch document, version 1: its checks and its undo and redo log.

A patch is one JSON object (``docs/spec/annotation-patch.schema.json``). It names its
scene by id and by a fingerprint of the scene's annotation table, and holds an
append-only ``log``. A log entry is an edit (one operation on one box), a ``review``
(an entry of the review queue marked as reviewed, or that taken back), an ``undo`` or a
``redo``. Replaying the log from the start gives the edits and reviews in effect:

- an edit or a review goes into effect and ends the chance to redo anything undone before it;
- ``undo`` takes the most recent step in effect out of effect;
- ``redo`` puts the most recently undone step back into effect.

A step is one review, one edit, or several edits that follow each other in the log and carry
the same ``group``: the id of the first of them. Nothing is ever removed from the log, so it is
also the history of the patch.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from coperceive.adapters.scene_paths import ScenePathError, safe_scene_id
from coperceive.errors import CoperceiveError
from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.se3 import SE3

FORMAT = "coperceive-annotation-patch"
FORMAT_VERSION = 1
#: The folder beside the scene folders that holds ``<scene_id>/<patch_id>.json``. Never a
#: folder inside a scene: preparing a scene again can delete and rewrite the scene's folder.
PATCHES_DIR = "annotation-patches"
ENTRIES = ("edit", "review", "undo", "redo")
OPS = (
    "set_center",
    "set_rotation",
    "set_size",
    "set_class",
    "add",
    "delete",
    "keyframe",
    "clear_keyframe",
)
FRAMES = ("body", "world")
#: The kinds of disagreement a review can name, with the number of boxes each is about.
REVIEW_KINDS = {"presence": 1, "geometry": 2, "class": 2, "timing": 0}
#: The limits of the analysis a review was made under (``DisagreementThresholds``).
REVIEW_LIMITS = (
    "center_m",
    "yaw_deg",
    "size_m",
    "timing_ms",
    "match_center_m",
    "match_size_fraction",
)

Vec3 = tuple[float, float, float]
_Check = Callable[[object], str | None]
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_HEX = re.compile(r"[0-9a-f]{64}")
# Shapes that never belong in a patch: it is kept beside a dataset and shared with it.
# A "/" or a drive letter starts a path wherever no letter or digit stands before it, so
# "left/right", "N/A", "km/h" and "1/2" pass and a path in quotes or brackets does not.
_HOST = r"(?i)(?<![a-z0-9-])(?:[a-z0-9-]+\.)+(?:edu|com|org|net|io|gov|nl|uk|de|local)\b"
_NOT_IN_A_PATCH = (
    (re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://"), "a URL"),
    (re.compile(r"(?<!\w)(?:~[\w.-]*)?/[\w.]"), "an absolute path"),
    (re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]|\\\\[^\s\\]"), "an absolute path"),
    (re.compile(r"[^\s@]+@[^\s@]+"), "an account or e-mail address"),
    (re.compile(_HOST), "a host name"),
    (re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)"), "a network address"),
)


class PatchError(CoperceiveError):
    """A patch cannot be read, checked, applied or written. The message says what to do."""


@dataclass(frozen=True)
class BoxKey:
    """How an edit names its box; exactly one field is set. ``track_id``: the box of the
    edit's agent and time with this track id. ``row``: the box whose row in the scene's
    table has this digest (:func:`row_digest`), whatever edits changed it since.
    ``added_by``: the box that the earlier ``add`` edit with this id created."""

    track_id: str | None = None
    row: str | None = None
    added_by: str | None = None


@dataclass(frozen=True)
class PredictionSource:
    """The row of a run's ``boxes.parquet`` that an ``add`` edit took its box from.

    ``agent_id`` and ``source`` name the output the row belongs to, ``boxes_sha256`` is the
    digest of the file's bytes and ``row`` counts its rows from 0. ``score`` is the row's.
    ``model`` is None when the run names no model, or one that may not stand in a patch.
    """

    run_id: str
    model: str | None
    agent_id: str
    source: str
    boxes_sha256: str
    row: int
    score: float


@dataclass(frozen=True)
class Edit:
    """One operation on one box of ``agent_id`` at ``time_us``. ``frame`` says how
    ``center`` and ``rotation`` are given: in the body frame of ``agent_id`` at
    ``time_us``, or in the world frame. ``prediction`` says which row of a run an added
    box was taken from. Fields an operation does not use are None."""

    id: str
    op: str
    agent_id: str
    time_us: int
    box: BoxKey | None = None
    frame: BoxFrame | None = None
    center: Vec3 | None = None
    rotation: SE3 | None = None
    size_lwh: Vec3 | None = None
    category: str | None = None
    track_id: str | None = None
    note: str | None = None
    prediction: PredictionSource | None = None


@dataclass(frozen=True)
class ReviewKey:
    """What names one entry of the review queue: the kind of disagreement, the time, the two
    agents, and the boxes it is about (``row`` or ``added_by``), agent A's first."""

    kind: str
    time_us: int
    agent_a: str
    agent_b: str
    boxes: tuple[BoxKey, ...]


@dataclass(frozen=True)
class Review:
    """An entry of the review queue marked as reviewed (``reviewed`` false: taken back).
    ``thresholds``, ``boxes_sha256`` and ``record_sha256`` say what the person saw: a mark
    holds only while all three are what the queue finds now (:mod:`coperceive.patches.queue`).
    """

    id: str
    key: ReviewKey
    reviewed: bool
    thresholds: tuple[float, ...]
    boxes_sha256: str
    record_sha256: str
    note: str | None = None


@dataclass(frozen=True)
class HistoryRow:
    """One log entry. ``state`` is ``applied`` or ``undone`` for an edit or a review;
    ``target`` is what an undo or a redo acted on, or the first edit of the step it acted on.
    ``group`` is the id of the first edit of the step an edit belongs to, when it has one.
    ``prediction`` is where an added box came from, when a run predicted it."""

    id: str
    entry: str
    op: str | None
    state: str | None
    target: str | None
    group: str | None = None
    prediction: PredictionSource | None = None


@dataclass(frozen=True)
class Patch:
    """A checked patch: ``edits`` and ``reviews`` are those in effect, in log order."""

    patch_id: str
    scene_id: str
    annotation_count: int
    annotations_sha256: str
    edits: tuple[Edit, ...]
    history: tuple[HistoryRow, ...]
    reviews: tuple[Review, ...] = ()


def row_digest(box: Annotation) -> str:
    """sha256 of one annotation row: the identity of a box that has no usable track id.

    The row is the compact JSON array ``[agent_id, time_us, track_id, category, cx, cy,
    cz, length, width, height, qw, qx, qy, qz, visibility, frame]`` in UTF-8, with each
    float written as its C99 hexadecimal string (``float.hex``) so no digit is lost.
    """
    rotation = box.box_from_rpy
    floats = (*box.center, *box.size_lwh, rotation.qw, rotation.qx, rotation.qy, rotation.qz)
    row: list[object] = [box.agent_id, box.time_us, box.track_id, box.category]
    row.extend(float(value).hex() for value in floats)
    row.append(None if box.visibility is None else float(box.visibility).hex())
    row.append(box.frame.value)
    text = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fingerprint(row_digests: Iterable[str]) -> str:
    """sha256 over the sorted row digests, one per line: the same for any row order."""
    return hashlib.sha256("\n".join(sorted(row_digests)).encode("ascii")).hexdigest()


def annotations_fingerprint(annotations: Iterable[Annotation]) -> str:
    """The fingerprint of an annotation table that a patch records and is checked against."""
    return fingerprint(row_digest(box) for box in annotations)


def new_patch(scene: Scene, patch_id: str) -> dict[str, object]:
    """An empty patch for ``scene`` as it is now."""
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "patch_id": patch_id,
        "scene": {
            "scene_id": scene.scene_id,
            "annotation_count": len(scene.annotations),
            "annotations_sha256": annotations_fingerprint(scene.annotations),
        },
        "log": [],
    }


def counted(count: int, one: str, many: str) -> str:
    """``1 box`` or ``3 boxes``: a count with its noun, for messages."""
    return f"{count} {one if count == 1 else many}"


def _table(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    table = cast(dict[object, object], value)
    if not all(isinstance(key, str) for key in table):
        return None
    return cast(dict[str, object], table)


def _numbers(value: object, count: int) -> tuple[float, ...] | None:
    if not isinstance(value, list):
        return None
    numbers: list[float] = []
    for item in cast(list[object], value):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        try:
            number = float(item)
        except OverflowError:
            return None
        if not math.isfinite(number):
            return None
        numbers.append(number)
    return tuple(numbers) if len(numbers) == count else None


def _leak(value: str) -> str | None:
    for pattern, what in _NOT_IN_A_PATCH:
        if pattern.search(value):
            return (
                f"looks like {what}; a patch is shared with the dataset, so leave paths, "
                "host names, addresses and account names out"
            )
    return None


def _text(limit: int) -> _Check:
    def check(value: object) -> str | None:
        if not isinstance(value, str) or not value or len(value) > limit:
            return f"must be a non-empty string of at most {limit} characters"
        return _leak(value)

    return check


_TEXT = _text(200)


def _name(value: object) -> str | None:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        return "must be 1 to 64 letters, digits, '.', '_' or '-', starting with a letter or digit"
    return _leak(value)


def _scene_id(value: object) -> str | None:
    problem = _TEXT(value)
    if problem is None:
        try:
            safe_scene_id(value)
        except ScenePathError:
            problem = "must be one folder name, without a path separator or a colon"
    return problem


def patch_id_problem(value: object) -> str | None:
    """Why the checker refuses ``value`` as a ``patch_id``, or None when it accepts it."""
    return _name(value)


def scene_id_problem(value: object) -> str | None:
    """Why the checker refuses ``value`` as a scene id, or None when it accepts it."""
    return _scene_id(value)


def text_problem(value: object) -> str | None:
    """Why the checker refuses ``value`` as a class, an agent id, a track id or another short
    text of a patch, or None when it accepts it."""
    return _TEXT(value)


def box_key(value: object) -> BoxKey:
    """The checked box key of ``{"track_id": ...}``, ``{"row": ...}`` or ``{"added_by": ...}``."""
    problem = _box(value)
    if problem is not None:
        raise PatchError(f"box: {problem}. Give the one key that names the box.")
    return BoxKey(**cast(dict[str, str], value))


def _digest(value: object) -> str | None:
    if isinstance(value, str) and _HEX.fullmatch(value):
        return None
    return "must be 64 lower-case hexadecimal digits (a sha256)"


def _whole(low: int, high: int, what: str) -> _Check:
    def check(value: object) -> str | None:
        return None if type(value) is int and low <= value < high else f"must be {what}"

    return check


def _vector(count: int, what: str, *, positive: bool = False) -> _Check:
    def check(value: object) -> str | None:
        numbers = _numbers(value, count)
        ok = numbers is not None and not (positive and min(numbers) <= 0.0)
        if ok and numbers is not None and count == 4:
            ok = abs(math.sqrt(sum(n * n for n in numbers)) - 1.0) <= 1e-6
        return None if ok else f"must be {what}"

    return check


_KEY_CHECKS: dict[str, _Check] = {"track_id": _TEXT, "row": _digest, "added_by": _name}


def _box(value: object) -> str | None:
    table = _table(value)
    if table is None or len(table) != 1 or next(iter(table)) not in _KEY_CHECKS:
        return "must be an object with exactly one of track_id, row or added_by"
    key, item = next(iter(table.items()))
    problem = _KEY_CHECKS[key](item)
    return None if problem is None else f"{key} {problem}"


def _score(value: object) -> str | None:
    return None if _numbers([value], 1) is not None else "must be a finite number"


def _optional_text(value: object) -> str | None:
    return None if value is None else _TEXT(value)


_PREDICTION_CHECKS: dict[str, _Check] = {
    "run_id": _TEXT,
    "model": _optional_text,
    "agent_id": _TEXT,
    "source": _TEXT,
    "boxes_sha256": _digest,
    "row": _whole(0, 2**63, "a whole number, 0 or more"),
    "score": _score,
}


def _prediction(value: object) -> str | None:
    table = _table(value)
    if table is None or set(table) != set(_PREDICTION_CHECKS):
        return f"must be an object with exactly {', '.join(_PREDICTION_CHECKS)}"
    for key, check in _PREDICTION_CHECKS.items():
        problem = check(table[key])
        if problem is not None:
            return f"{key} {problem}"
    return None


def _reviewed_boxes(value: object) -> str | None:
    if not isinstance(value, list):
        return "must be a list of box keys"
    for index, item in enumerate(cast(list[object], value)):
        problem = _box(item)
        if problem is not None:
            return f"[{index}] {problem}"
        if "track_id" in cast(dict[str, object], item):
            return f"[{index}] must name the box by row or added_by"
    return None


def _thresholds(value: object) -> str | None:
    table = _table(value)
    if table is not None and set(table) == set(REVIEW_LIMITS):
        numbers = _numbers(list(table.values()), len(REVIEW_LIMITS))
        yaw = cast(float, table["yaw_deg"])  # a number, when `numbers` is not None
        if numbers is not None and min(numbers) >= 0.0 and yaw <= 180.0:
            return None
    names = ", ".join(REVIEW_LIMITS)
    return f"must be an object with exactly {names}: numbers of 0 or more, yaw_deg at most 180"


_CHECKS: dict[str, _Check] = {
    "patch_id": _name,
    "scene_id": _scene_id,
    "annotation_count": _whole(0, 2**63, "a whole number, 0 or more"),
    "annotations_sha256": _digest,
    "id": _name,
    "agent_id": _TEXT,
    "time_us": _whole(-(2**63), 2**63, "a whole number of microseconds that fits in 64 bits"),
    "note": _text(500),
    "group": _name,
    "box": _box,
    "frame": lambda value: None if value in FRAMES else 'must be "body" or "world"',
    "center": _vector(3, "three finite numbers [x, y, z] in metres"),
    "rotation": _vector(4, "a unit quaternion [qw, qx, qy, qz] (norm within 1e-6 of 1)"),
    "size_lwh": _vector(3, "three numbers above 0 [length, width, height], metres", positive=True),
    "category": _TEXT,
    "track_id": _optional_text,
    "prediction": _prediction,
    "reviewed": lambda value: None if isinstance(value, bool) else "must be true or false",
    "kind": lambda value: (
        None
        if isinstance(value, str) and value in REVIEW_KINDS
        else f"must be one of {', '.join(REVIEW_KINDS)}"
    ),
    "agent_a": _TEXT,
    "agent_b": _TEXT,
    "boxes": _reviewed_boxes,
    "thresholds": _thresholds,
    "boxes_sha256": _digest,
    "record_sha256": _digest,
}
_TOP = ("format", "format_version", "patch_id", "scene", "log")
_SCENE = ("scene_id", "annotation_count", "annotations_sha256")
_SAMPLE = ("id", "entry", "op", "agent_id", "time_us")
#: The keys each operation needs. Optional are ``note`` (any entry), ``group`` (an edit) and
#: ``prediction`` (an ``add`` edit).
OP_KEYS: dict[str, tuple[str, ...]] = {
    "set_center": (*_SAMPLE, "box", "frame", "center"),
    "set_rotation": (*_SAMPLE, "box", "frame", "rotation"),
    "set_size": (*_SAMPLE, "box", "size_lwh"),
    "set_class": (*_SAMPLE, "box", "category"),
    "add": (*_SAMPLE, "frame", "track_id", "category", "center", "rotation", "size_lwh"),
    "delete": (*_SAMPLE, "box"),
    "keyframe": (*_SAMPLE, "box"),
    "clear_keyframe": (*_SAMPLE, "box"),
}
_REVIEW = (
    *("id", "entry", "reviewed", "kind", "time_us", "agent_a", "agent_b", "boxes"),
    *("thresholds", "boxes_sha256", "record_sha256"),
)


def _fields(
    table: dict[str, object],
    path: str,
    required: Sequence[str],
    problems: list[str],
    optional: Sequence[str] = ("note",),
) -> None:
    for key in required:
        if key not in table:
            problems.append(f"{path}: {key} is missing")
    for key, value in table.items():
        if key not in required and key not in optional:
            problems.append(f"{path}.{key}: is not part of an annotation patch")
        elif key in _CHECKS:
            problem = _CHECKS[key](value)
            if problem is not None:
                problems.append(f"{path}.{key}: {problem}")


def _replay(
    log: list[object], problems: list[str]
) -> tuple[list[dict[str, object]], list[HistoryRow]]:
    """Check every entry and replay the log: the edits and reviews in effect, and one row
    per entry."""
    tables: dict[str, dict[str, object]] = {}
    seen: set[str] = set()
    done: list[list[str]] = []  # the steps in effect: the ids of the entries of each
    undone: list[list[str]] = []
    rows: list[HistoryRow] = []
    group: str | None = None  # the group of the entry before this one, when it is an edit
    for index, item in enumerate(log):
        path = f"$.log[{index}]"
        before, group = group, None
        entry = _table(item)
        kind = None if entry is None else entry.get("entry")
        if entry is None or not isinstance(kind, str) or kind not in ENTRIES:
            problems.append(
                f"{path}: must be an object whose entry is edit, review, undo or redo; an entry "
                "of another kind needs a newer Coperceive"
            )
            continue
        op = entry.get("op") if kind == "edit" else None
        if kind == "edit" and (not isinstance(op, str) or op not in OP_KEYS):
            problems.append(f"{path}.op: must be one of {', '.join(OPS)}")
            continue
        if isinstance(op, str):
            origin = ("prediction",) if op == "add" else ()
            _fields(entry, path, OP_KEYS[op], problems, optional=("note", "group", *origin))
        elif kind == "review":
            _fields(entry, path, _REVIEW, problems)
            boxes, about = entry.get("boxes"), entry.get("kind")
            count = REVIEW_KINDS.get(about) if isinstance(about, str) else None
            if isinstance(boxes, list) and count not in (None, len(cast(list[object], boxes))):
                named = counted(count, "box", "boxes")
                problems.append(f"{path}.boxes: a {about} entry is about {named}")
        else:
            _fields(entry, path, ("id", "entry"), problems)
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or _name(entry_id) is not None:
            continue  # missing or malformed: reported by _fields
        if entry_id in seen:
            problems.append(f"{path}.id: {entry_id!r} is already the id of an earlier entry")
            continue
        seen.add(entry_id)
        target: str | None = None
        if kind == "edit":
            tables[entry_id] = entry
            named = entry.get("group")
            group = named if isinstance(named, str) else None
            if group is not None and group not in (entry_id, before):
                problems.append(
                    f"{path}.group: must be the edit's own id (the first edit of a step) or "
                    "the group of the edit directly before it in the log"
                )
            if group is not None and group == before:
                done[-1].append(entry_id)
            else:
                done.append([entry_id])
            undone.clear()
        elif kind == "review":
            tables[entry_id] = entry
            done.append([entry_id])
            undone.clear()
        elif kind == "undo":
            if not done:
                problems.append(f"{path}: undo, but no edit is in effect at this point of the log")
                continue
            undone.append(done.pop())
            target = undone[-1][0]
        else:
            if not undone:
                problems.append(
                    f"{path}: redo, but no undone edit is waiting at this point of the log "
                    "(a new edit after an undo ends the chance to redo)"
                )
                continue
            done.append(undone.pop())
            target = done[-1][0]
        op = op if isinstance(op, str) else None
        source = entry.get("prediction")
        came_from = None if _prediction(source) is not None else prediction_source(source)
        rows.append(HistoryRow(entry_id, kind, op, None, target, group, came_from))
    in_effect = [entry_id for step in done for entry_id in step]
    applied = set(in_effect)
    history = [
        replace(row, state="applied" if row.id in applied else "undone")
        if row.entry in ("edit", "review")
        else row
        for row in rows
    ]
    return [tables[entry_id] for entry_id in in_effect], history


def next_targets(history: Iterable[HistoryRow]) -> tuple[str | None, str | None]:
    """The edit or review that an ``undo`` appended now would take out of effect, and the one
    that a ``redo`` would put back, from a checked patch's history; None where there is none. A
    step of several edits is named by its first edit, whose id is the step's ``group``."""
    done: list[str] = []
    undone: list[str] = []
    for row in history:
        if row.entry in ("edit", "review"):
            if row.group is None or row.group == row.id:
                done.append(row.id)
            undone.clear()
        elif row.entry == "undo" and done:
            undone.append(done.pop())
        elif row.entry == "redo" and undone:
            done.append(undone.pop())
    return (done[-1] if done else None), (undone[-1] if undone else None)


def check_patch(document: object) -> list[str]:
    """Every problem that stops ``document`` being a version 1 patch. Empty: it is one.

    The checks are the ones of the JSON Schema, plus what a schema cannot say: no
    string that looks like an absolute path, a URL, an account, a host name or a network
    address, ids unique in the log, a ``group`` that names the first edit of an unbroken
    run of edits, and no undo or redo with nothing to act on.
    """
    top = _table(document)
    if top is None:
        return ["$: a patch is a JSON object with string keys"]
    problems: list[str] = []
    _fields(top, "$", _TOP, problems, optional=())
    if "format" in top and top["format"] != FORMAT:
        problems.append(f"$.format: must be {FORMAT!r}")
    version = top.get("format_version")
    if "format_version" in top and (type(version) is not int or version != FORMAT_VERSION):
        problems.append(
            f"$.format_version: this Coperceive reads version {FORMAT_VERSION} only; a newer "
            "patch needs a newer Coperceive"
        )
    scene = _table(top.get("scene"))
    if scene is not None:
        _fields(scene, "$.scene", _SCENE, problems, optional=())
    elif "scene" in top:
        problems.append("$.scene: must be an object")
    log = top.get("log")
    if isinstance(log, list):
        _replay(cast(list[object], log), problems)
    elif "log" in top:
        problems.append("$.log: must be a list")
    return problems


def _vec3(value: object) -> Vec3 | None:
    numbers = _numbers(value, 3)
    return None if numbers is None else (numbers[0], numbers[1], numbers[2])


def prediction_source(value: object) -> PredictionSource:
    """The ``prediction`` object of an ``add`` edit that passed the checks."""
    table = cast(dict[str, object], value)
    return PredictionSource(
        run_id=cast(str, table["run_id"]),
        model=cast(str | None, table["model"]),
        agent_id=cast(str, table["agent_id"]),
        source=cast(str, table["source"]),
        boxes_sha256=cast(str, table["boxes_sha256"]),
        row=cast(int, table["row"]),
        score=float(cast(float, table["score"])),
    )


def _edit(table: dict[str, object]) -> Edit:
    key = cast(dict[str, str] | None, table.get("box"))
    frame = table.get("frame")
    q = _numbers(table.get("rotation"), 4)
    return Edit(
        id=cast(str, table["id"]),
        op=cast(str, table["op"]),
        agent_id=cast(str, table["agent_id"]),
        time_us=cast(int, table["time_us"]),
        box=None if key is None else BoxKey(**key),
        frame=None if frame is None else BoxFrame.parse(frame),
        center=_vec3(table.get("center")),
        rotation=None if q is None else SE3(q[0], q[1], q[2], q[3], 0.0, 0.0, 0.0),
        size_lwh=_vec3(table.get("size_lwh")),
        category=cast(str | None, table.get("category")),
        track_id=cast(str | None, table.get("track_id")),
        note=cast(str | None, table.get("note")),
        prediction=prediction_source(table["prediction"]) if "prediction" in table else None,
    )


def _review(table: dict[str, object]) -> Review:
    limits = cast(dict[str, float], table["thresholds"])
    return Review(
        id=cast(str, table["id"]),
        key=ReviewKey(
            kind=cast(str, table["kind"]),
            time_us=cast(int, table["time_us"]),
            agent_a=cast(str, table["agent_a"]),
            agent_b=cast(str, table["agent_b"]),
            boxes=tuple(BoxKey(**key) for key in cast(list[dict[str, str]], table["boxes"])),
        ),
        reviewed=cast(bool, table["reviewed"]),
        thresholds=tuple(float(limits[name]) for name in REVIEW_LIMITS),
        boxes_sha256=cast(str, table["boxes_sha256"]),
        record_sha256=cast(str, table["record_sha256"]),
        note=cast(str | None, table.get("note")),
    )


def load_patch(document: object) -> Patch:
    """The checked patch, or :class:`PatchError` naming what is wrong with the document."""
    problems = check_patch(document)
    if problems:
        more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
        raise PatchError(
            "this is not a usable annotation patch: "
            + "; ".join(problems[:5])
            + more
            + ". Correct the file; `coperceive patches check` lists every problem."
        )
    top = cast(dict[str, object], document)
    scene = cast(dict[str, object], top["scene"])
    tables, history = _replay(cast(list[object], top["log"]), [])
    return Patch(
        patch_id=cast(str, top["patch_id"]),
        scene_id=cast(str, scene["scene_id"]),
        annotation_count=cast(int, scene["annotation_count"]),
        annotations_sha256=cast(str, scene["annotations_sha256"]),
        edits=tuple(_edit(table) for table in tables if table["entry"] == "edit"),
        history=tuple(history),
        reviews=tuple(_review(table) for table in tables if table["entry"] == "review"),
    )


def read_document(path: Path) -> object:
    """The JSON value in a patch file. The file is only read."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:  # unreadable, not JSON, too deep
        raise PatchError(
            f"cannot read {path} as a patch file ({error}). A patch is one JSON object in a "
            "UTF-8 text file: check the path and the file."
        ) from None
