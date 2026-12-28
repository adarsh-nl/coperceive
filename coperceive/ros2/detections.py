# SPDX-License-Identifier: Apache-2.0
"""Boxes from ``vision_msgs/msg/Detection3DArray``: which layout a recording has, the decoder,
the conversion, and the predictions run ``coperceive ros2 convert`` and the recording of a
``coperceive ros2 live`` session write beside the scene.

A detector's boxes are its output, not the truth, and evaluation reads a scene's annotations
as ground truth. So boxes become a predictions run (``docs/spec/predictions.md``), and
annotations only for a topic the configuration marks with ``ground_truth: true``.

``vision_msgs`` has had three layouts of this message. They were read in its public repository
(``docs/design/v02-b10-ros2-bridge.md`` names the branches and commits). A recording's own
message definition says which one it has; without one the configuration does. The bytes are
never used to guess.
"""

from __future__ import annotations

import json
import math
import re
import shutil
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from coperceive.evaluation.predictions import (
    RUN_FILE,
    PredictionBox,
    PredictionError,
    RunMeta,
    check_run_id,
    check_scene_id,
    write_run,
)
from coperceive.model import Annotation
from coperceive.ros2 import cdr
from coperceive.ros2.bag import MAX_DEFINITION_BYTES
from coperceive.ros2.config import BridgeConfig, DetectionTopic, wxyz_from_ros
from coperceive.se3 import SE3

DETECTIONS = "vision_msgs/msg/Detection3DArray"
DEFAULT_RUN = "ros2-detections"
MAX_DETECTIONS = 10_000  # boxes of one message
MAX_HYPOTHESES = 1000  # results of one detection
MAX_METRES = 1e12  # a coordinate or size beyond this is not a place
TILT_DEG = 5.0  # a box leaning more than this is counted: evaluation compares only headings

_LEFT_OUT = "boxes left out: "
OTHER_FRAME = _LEFT_OUT + "the box's own header names another frame than the message's"
NO_CLASS = _LEFT_OUT + "no class with a finite score"
OTHER_CLASS = _LEFT_OUT + "the class is not in the configuration's classes"
LOW_SCORE = _LEFT_OUT + "the score is below min_score"
NO_ROTATION = _LEFT_OUT + "the orientation is not a unit quaternion"
NO_PLACE = _LEFT_OUT + "the centre is not finite, or a size is not a positive number"
OTHER_STAMP = "boxes whose own header has another time (the message's time is used)"
SAME_ID = "box ids left out because an earlier box of the message has the same id"
TILTED = f"boxes leaning more than {TILT_DEG:g} degrees (kept; evaluation compares only headings)"

# --- layouts -------------------------------------------------------------------------
# Type -> its fields in order, constants and default values left out, names without /msg/.
_COMMON = {
    "vision_msgs/Detection3DArray": "std_msgs/Header header, vision_msgs/Detection3D[] detections",
    "vision_msgs/BoundingBox3D": "geometry_msgs/Pose center, geometry_msgs/Vector3 size",
    "std_msgs/Header": "builtin_interfaces/Time stamp, string frame_id",
    "builtin_interfaces/Time": "int32 sec, uint32 nanosec",
    "geometry_msgs/Pose": "geometry_msgs/Point position, geometry_msgs/Quaternion orientation",
    "geometry_msgs/Point": "float64 x, float64 y, float64 z",
    "geometry_msgs/Quaternion": "float64 x, float64 y, float64 z, float64 w",
    "geometry_msgs/Vector3": "float64 x, float64 y, float64 z",
}
_COVARIANCE = {
    "geometry_msgs/PoseWithCovariance": "geometry_msgs/Pose pose, float64[36] covariance"
}
_CLOUD = {
    "sensor_msgs/PointCloud2": "std_msgs/Header header, uint32 height, uint32 width, "
    "sensor_msgs/PointField[] fields, bool is_bigendian, uint32 point_step, uint32 row_step, "
    "uint8[] data, bool is_dense",
    "sensor_msgs/PointField": "string name, uint32 offset, uint8 datatype, uint32 count",
}
_BOX = (
    "std_msgs/Header header, vision_msgs/ObjectHypothesisWithPose[] results, "
    "vision_msgs/BoundingBox3D bbox"
)
_DEFINITIONS: dict[str, dict[str, str]] = {
    "vision_msgs_1": {
        **_COMMON,
        **_CLOUD,
        "vision_msgs/Detection3D": f"{_BOX}, sensor_msgs/PointCloud2 source_cloud",
        "vision_msgs/ObjectHypothesisWithPose": "int64 id, float64 score, geometry_msgs/Pose pose",
    },
    "vision_msgs_2": {
        **_COMMON,
        **_CLOUD,
        **_COVARIANCE,
        "vision_msgs/Detection3D": f"{_BOX}, sensor_msgs/PointCloud2 source_cloud, "
        "bool is_tracking, string tracking_id",
        "vision_msgs/ObjectHypothesisWithPose": "string id, float64 score, "
        "geometry_msgs/PoseWithCovariance pose",
    },
    "vision_msgs_4": {  # and vision_msgs_3, which is the same
        **_COMMON,
        **_COVARIANCE,
        "vision_msgs/Detection3D": f"{_BOX}, string id",
        "vision_msgs/ObjectHypothesisWithPose": "vision_msgs/ObjectHypothesis hypothesis, "
        "geometry_msgs/PoseWithCovariance pose",
        "vision_msgs/ObjectHypothesis": "string class_id, float64 score",
    },
}
_SECTION = re.compile(r"MSG:\s*(\S+)")
_FIELD = re.compile(r"([A-Za-z0-9_/]+)((?:\[[0-9]*\])?)")
_PRIMITIVES = frozenset(
    "bool byte char float32 float64 int8 uint8 int16 uint16 int32 uint32 int64 uint64 string "
    "wstring".split()
)

LAYOUT_ADVICE = (
    "Add layout to its detections entry: vision_msgs_1, vision_msgs_2, vision_msgs_3 or "
    "vision_msgs_4, the major version of the vision_msgs package the publisher was built with "
    "(ROS 2 Dashing to Foxy released version 2, Galactic version 3, Humble and later version 4)."
)


class DetectionError(ValueError):
    """The detections cannot be converted, or their run not written. Says what to do."""


@dataclass(frozen=True)
class Advice:
    """What a refusal of the predictions run tells the user to change: here, options of
    ``ros2 convert``. A recording names the fields of the live card instead."""

    run: str = "Choose another run with --run"
    name: str = "Choose another name with --run"
    scene: str = "another scene name with --out"
    again: str = "run the command again"


COMMAND = Advice()


def layout_of(definition: str) -> str | None:
    """The layout a recording's message definition describes, or None when it is not known.

    The text is the ``.msg`` file of ``Detection3DArray``, then the files of the types it uses,
    each after a line of ``=`` and a line ``MSG: package/Type``. Every ``vision_msgs`` type of
    a known layout has to be there with exactly its fields; a type of another package has to
    agree when it is there."""
    found = _read_definition(definition)
    for name, wanted in _DEFINITIONS.items():
        if all(
            found.get(kind, None if kind.startswith("vision_msgs/") else fields) == fields
            for kind, fields in wanted.items()
        ):
            return name
    return None


def _read_definition(text: str) -> dict[str, str]:
    types: dict[str, list[str]] = {}
    current = _plain(DETECTIONS)
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        section = _SECTION.fullmatch(line)
        if section is not None:
            current = _plain(section[1])
        elif line and line.strip("="):
            words = line.replace("=", " = ").split()
            if len(words) > 2 and words[2] == "=":  # a constant takes no bytes
                continue
            kind = _FIELD.fullmatch(words[0])
            name = words[1] if len(words) > 1 else ""
            base = "?" if kind is None else _plain(kind[1])
            if "/" not in base and base not in _PRIMITIVES:
                base = f"{current.split('/')[0]}/{base}"
            suffix = "" if kind is None else kind[2]
            types.setdefault(current, []).append(f"{base}{suffix} {name}")
    return {kind: ", ".join(fields) for kind, fields in types.items()}


def _plain(name: str) -> str:
    return name.replace("/msg/", "/")


def choose_layout(entry: DetectionTopic, definitions: Sequence[str]) -> tuple[str, str]:
    """``(layout, where it was read)`` for one topic of a recording. The recording's own
    definition decides; ``layout`` of the configuration only when the recording has none."""
    if definitions:
        if not all(definitions):
            raise DetectionError(
                f"{entry.topic}: the recording's definition of {DETECTIONS} is empty, not a text, "
                f"or larger than the limit of {MAX_DEFINITION_BYTES} bytes, so its boxes are not "
                "read. The file may be damaged: copy the recording again from where it was made, "
                "or take the topic out of detections to convert the rest."
            )
        layout, *others = {layout_of(text) for text in definitions}
        if others:
            raise DetectionError(
                f"{entry.topic}: the recording lists more than one definition of {DETECTIONS}, "
                "with different fields, and does not say which one a message has, so its boxes "
                "are not read. Take the topic out of detections to convert the rest, or record "
                "it again with publishers that all use one version of vision_msgs."
            )
        if layout is None:
            raise DetectionError(
                f"{entry.topic}: the recording defines {DETECTIONS} in a way this converter does "
                "not know (it knows the definitions of vision_msgs 1, 2, 3 and 4), so its boxes "
                "are not read. Take the topic out of detections to convert the rest, or record "
                "it again from a publisher that uses one of those versions."
            )
        where = "the recording's own message definition"
        if entry.layout is not None and _decoder_name(entry.layout) != layout:
            where += f"; the configuration's {entry.layout} is not used"
        return layout, where
    if entry.layout is None:
        raise DetectionError(
            f"{entry.topic}: the recording does not carry the definition of {DETECTIONS}, whose "
            f"layout differs between versions of vision_msgs. {LAYOUT_ADVICE}"
        )
    return entry.layout, "the configuration; the recording carries no definition"


# --- decoder -------------------------------------------------------------------------


@dataclass(frozen=True)
class Detection:
    """What is read of one ``Detection3D``, as ROS stores it."""

    header: cdr.Header
    hypotheses: tuple[tuple[str, float], ...]  # (class id, score); their poses are not read
    center: tuple[float, float, float]
    orientation_xyzw: tuple[float, float, float, float]
    size: tuple[float, float, float]
    box_id: str | None  # the tracker's id, None when it gives none


@dataclass(frozen=True)
class DetectionArray:
    header: cdr.Header
    detections: tuple[Detection, ...]


def decode(layout: str, data: bytes) -> DetectionArray:
    """One ``Detection3DArray`` in ``layout``. Raises :class:`~coperceive.ros2.cdr.CdrError`."""
    one = _DECODERS[_decoder_name(layout)]
    reader = cdr.Reader(data)
    header = cdr.read_header(reader)
    # The least a detection takes: stamp, two empty strings or counts, and ten float64.
    count = reader.count(MAX_DETECTIONS, 96, "detections")
    message = DetectionArray(header, tuple(one(reader) for _ in range(count)))
    reader.finish()
    return message


def _decoder_name(layout: str) -> str:
    return "vision_msgs_4" if layout == "vision_msgs_3" else layout


def _detection(
    reader: cdr.Reader,
    class_id: Callable[[cdr.Reader], str],
    pose_numbers: int,
    rest: Callable[[cdr.Reader], str | None],
) -> Detection:
    header = cdr.read_header(reader)
    hypotheses: list[tuple[str, float]] = []
    for _ in range(reader.count(MAX_HYPOTHESES, 12 + 8 * pose_numbers, "results")):
        name = class_id(reader)
        (score,) = reader.f64s(1, "results.score")
        hypotheses.append((name, score))
        reader.f64s(pose_numbers, "results.pose", skip=True)
    x, y, z, qx, qy, qz, qw, length, width, height = reader.f64s(10, "bbox")
    return Detection(
        header,
        tuple(hypotheses),
        (x, y, z),
        (qx, qy, qz, qw),
        (length, width, height),
        rest(reader),
    )


def _version_1(reader: cdr.Reader) -> Detection:
    def rest(reader: cdr.Reader) -> None:
        cdr.read_point_cloud2(reader)  # source_cloud: passed over

    return _detection(reader, lambda r: str(r.i64("results.id")), 7, rest)


def _version_2(reader: cdr.Reader) -> Detection:
    def rest(reader: cdr.Reader) -> str | None:
        cdr.read_point_cloud2(reader)  # source_cloud: passed over
        tracking = reader.u8("is_tracking") != 0
        name = reader.string("tracking_id")
        return name if tracking and name else None

    return _detection(reader, lambda r: r.string("results.id"), 7 + 36, rest)


def _version_4(reader: cdr.Reader) -> Detection:
    return _detection(
        reader,
        lambda r: r.string("results.hypothesis.class_id"),
        7 + 36,
        lambda r: r.string("id") or None,  # "this field may be empty"
    )


_DECODERS: dict[str, Callable[[cdr.Reader], Detection]] = {
    "vision_msgs_1": _version_1,
    "vision_msgs_2": _version_2,
    "vision_msgs_4": _version_4,
}


# --- conversion ----------------------------------------------------------------------


@dataclass(frozen=True)
class Box:
    """One converted box, in the frame of its topic's configuration (body or world)."""

    category: str
    score: float
    track_id: str | None  # as published
    center: tuple[float, float, float]
    size_lwh: tuple[float, float, float]
    rotation: SE3  # pure rotation


def boxes_from_ros(
    message: DetectionArray,
    entry: DetectionTopic,
    note: Callable[[str], None],
    unmapped: set[str],
) -> tuple[Box, ...]:
    """The boxes of one message. Each is a whole detection or left out with its reason: ``note``
    is called once per box and reason, and ``unmapped`` gets class ids that are not mapped.

    The class is the one with the highest score. ``bbox.size`` is x, y, z of the box's own axes,
    which are length, width, height when x is its forward axis, as for every ROS body. The
    whole rotation is kept; a box that leans is only counted (:data:`TILT_DEG`).
    """
    boxes: list[Box] = []
    ids: set[str] = set()
    for item in message.detections:
        if item.header.frame_id not in ("", message.header.frame_id):
            note(OTHER_FRAME)
            continue
        scored = [pair for pair in item.hypotheses if math.isfinite(pair[1])]
        if not scored:
            note(NO_CLASS)
            continue
        class_id, score = max(scored, key=lambda pair: pair[1])
        category = entry.classes.get(class_id)
        if category is None:
            note(OTHER_CLASS)
            if len(unmapped) < 8:
                unmapped.add(class_id[:80])
            continue
        if entry.min_score is not None and score < entry.min_score:
            note(LOW_SCORE)
            continue
        rotation = wxyz_from_ros(*item.orientation_xyzw)
        if rotation is None:
            note(NO_ROTATION)
            continue
        placed = all(abs(value) <= MAX_METRES for value in item.center)  # False for NaN too
        if not placed or not all(0.0 < side <= MAX_METRES for side in item.size):
            note(NO_PLACE)
            continue
        pose = entry.body_from_sensor.compose(SE3(*rotation, *item.center))
        if (item.header.sec, item.header.nanosec) not in (
            (0, 0),
            (message.header.sec, message.header.nanosec),
        ):
            note(OTHER_STAMP)
        if 1.0 - 2.0 * (pose.qx**2 + pose.qy**2) < math.cos(math.radians(TILT_DEG)):
            note(TILTED)
        box_id = item.box_id
        if box_id is not None and box_id in ids:
            note(SAME_ID)
            box_id = None
        elif box_id is not None:
            ids.add(box_id)
        boxes.append(
            Box(
                category,
                score,
                box_id,
                (pose.tx, pose.ty, pose.tz),
                item.size,
                replace(pose, tx=0.0, ty=0.0, tz=0.0),
            )
        )
    return tuple(boxes)


def annotation(agent_id: str, entry: DetectionTopic, time_us: int, box: Box) -> Annotation:
    """A ground truth box. In a scene one track id on two agents is one object, so an id is
    written as ``<agent>/<id>`` unless the configuration says that ids are shared."""
    track_id = box.track_id
    if track_id is not None and not entry.shared_ids:
        track_id = f"{agent_id}/{track_id}"
    return Annotation(
        agent_id=agent_id,
        time_us=time_us,
        track_id=track_id,
        category=box.category,
        center=box.center,
        size_lwh=box.size_lwh,
        box_from_rpy=box.rotation,
        frame=entry.frame,
    )


def prediction(
    scene_id: str, agent_id: str, entry: DetectionTopic, time_us: int, box: Box
) -> PredictionBox:
    return PredictionBox(
        scene_id=scene_id,
        agent_id=agent_id,
        source=entry.source or "",
        time_us=time_us,
        category=box.category,
        score=box.score,
        track_id=box.track_id,
        center=box.center,
        size_lwh=box.size_lwh,
        box_from_rpy=box.rotation,
        frame=entry.frame,
    )


# --- the predictions run -------------------------------------------------------------


@dataclass(frozen=True)
class PlannedRun:
    """The run the detector topics go to, checked before a message is read. ``meta`` is what its
    ``run.json`` holds, or will hold."""

    root: Path  # <scenes root>/predictions
    meta: RunMeta
    scene_id: str
    advice: Advice = COMMAND

    @property
    def folder(self) -> Path:
        return self.root / self.meta.run_id


def plan_run(
    config: BridgeConfig,
    final: Path,
    recording: Path | None,
    run_id: str | None,
    advice: Advice = COMMAND,
) -> PlannedRun | None:
    """Where the detector topics of ``config`` are written, or None when it has none. A run that
    exists gains this scene only when it was written from the same topics, sources, class maps
    and lowest scores; a scene it already holds is never written over. Its creation time and
    its notes, a sentence for the reader, are kept as they are and not compared."""
    topics = [
        (agent.agent_id, entry)
        for agent in config.agents
        for entry in agent.detections
        if not entry.ground_truth
    ]
    if not topics:
        if run_id is not None:
            raise DetectionError(
                "--run names the predictions run a detector's boxes go to, and the configuration "
                "has no detections topic with a source. Leave --run out."
            )
        return None
    root = final.parent / "predictions"
    if final.name.casefold() == root.name:
        raise DetectionError(
            f"{final} is where the predictions run of the detections goes, so it cannot be the "
            "scene too. Choose another folder name for --out."
        )
    if recording is not None and recording.resolve() in (root.resolve(), *root.resolve().parents):
        raise DetectionError(
            f"The predictions run would go to {root}, inside the recording's folder, which is "
            "never written to. Choose a folder somewhere else for --out."
        )
    try:
        name = check_run_id(DEFAULT_RUN if run_id is None else run_id)
        check_scene_id(final.name)
        meta = _run_meta(name, topics)
    except PredictionError as exc:
        raise DetectionError(
            f"The predictions run cannot be written: {exc}. {advice.name}, or {advice.scene}."
        ) from None
    folder = root / name
    if (folder / final.name).exists():
        raise DetectionError(
            f"The predictions run {folder} already holds the scene {final.name}, and nothing is "
            f"written over. {advice.run}, or {advice.scene}. "
            f"There is no scene at {final} yet, so {folder / final.name} may be left from a "
            "conversion that was interrupted, or from a scene that was removed: if you do not "
            f"need it, remove that folder and {advice.again}."
        )
    if folder.exists():
        stored = _stored(folder / RUN_FILE)
        created, notes = stored.get("created_utc"), stored.get("notes")
        kept = {"created_utc": created, "notes": notes}
        if (
            not isinstance(created, str)
            or not isinstance(notes, str)
            or {**meta.to_json(), **kept} != stored
        ):
            raise DetectionError(
                f"The predictions run {folder} was not written from the same detections topics, "
                "sources, classes and min_score, and one run holds the output of one detector. "
                f"{advice.run}."
            )
        meta = replace(meta, created_utc=created, notes=notes)
    return PlannedRun(root, meta, final.name, advice)


def _stored(path: Path) -> dict[str, object]:
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cast(dict[str, object], loaded) if isinstance(loaded, dict) else {}


def _run_meta(run_id: str, topics: Sequence[tuple[str, DetectionTopic]]) -> RunMeta:
    """What ``run.json`` holds. The class map is in the source's text, so that comparing two
    ``run.json`` finds a map that gives the same classes to other ids."""
    names = ", ".join(entry.topic for _, entry in topics)
    sources: dict[str, list[str]] = {}
    for agent_id, entry in topics:
        classes = json.dumps(entry.classes, ensure_ascii=False, sort_keys=True)
        text = f"{agent_id}: {entry.topic}, classes {classes}"
        if entry.min_score is not None:
            text += f", score {entry.min_score!r} or more"
        sources.setdefault(entry.source or "", []).append(text)
    return RunMeta(
        run_id=run_id,
        model=f"ROS 2 detections: {names}",
        score_note=(
            "score of the highest-scoring class of each detection, as published in "
            f"{DETECTIONS}; what the detector means by it is not in the message"
        ),
        categories=tuple(sorted({name for _, entry in topics for name in entry.classes.values()})),
        sources=tuple((source, "; ".join(texts)) for source, texts in sources.items()),
        created_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        notes=(
            "Written by coperceive ros2 from detections published on ROS 2 topics: a detector's "
            "output, not ground truth."
        ),
    )


@contextmanager
def written_run(
    run: PlannedRun | None, boxes: Sequence[PredictionBox]
) -> Generator[None, None, None]:
    """Write ``boxes`` into the planned run, then let the caller write the scene. When either
    fails, what was added is removed again, so neither is left without the other."""
    if run is None:
        yield
        return
    folder = run.folder / run.scene_id
    made = [path for path in folder.parents if not path.exists()]  # deepest first
    if folder.exists():
        raise DetectionError(
            f"The predictions run {run.folder} got the scene {run.scene_id} meanwhile, and "
            f"nothing is written over. {run.advice.run}."
        )
    try:
        write_run(run.root, run.meta.run_id, run.meta, boxes, scene_ids=(run.scene_id,))
        yield
    except BaseException as exc:
        shutil.rmtree(folder, ignore_errors=True)
        if run.folder in made:
            (run.folder / RUN_FILE).unlink(missing_ok=True)
        for path in made:
            with suppress(OSError):  # not empty: something else was put there meanwhile
                path.rmdir()
        if isinstance(exc, PredictionError):
            raise DetectionError(f"The predictions run was not written: {exc}") from None
        raise
