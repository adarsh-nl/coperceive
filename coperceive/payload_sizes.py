# SPDX-License-Identifier: Apache-2.0
"""What each agent of a scene would send per sample, measured from files that exist.

Sizes in bytes of three alternatives (``docs/viewer.md``, "What agents send"):
raw points as the store keeps them (16 bytes a point, the ``nbytes`` of
``point_index.parquet``; ``points.bin`` is not opened), and the agent's own boxes packed as
:data:`BOX_RECORD` (a run's ``single`` output, or the scene's annotations without a run).
Features are the bytes a run's plugin counted, read from the ``transmitted.json`` that the
run's ``run.json`` lists (``docs/spec/transmitted-features.md``).
A value that cannot be measured is ``None`` with the agent's ``note`` or the sample's
``missing`` code saying why; nothing is filled in. A sample counts as 0 boxes only when the
source holds boxes of some agent there (:func:`measure_payloads`). Nothing here writes;
``coperceive.app.server`` maps :class:`PayloadError` to an HTTP status.
"""

from __future__ import annotations

import math
import struct
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pyarrow.parquet as pq

from coperceive.errors import CoperceiveError
from coperceive.evaluation.evaluate import scene_output_dir
from coperceive.evaluation.predictions import (
    BOXES_FILE,
    RUN_FILE,
    PredictionError,
    check_run_id,
    check_scene_id,
    read_boxes,
    read_run_meta,
)
from coperceive.models.transmitted import SceneSizes, TransmittedError, read_listed_sizes
from coperceive.se3 import SE3
from coperceive.store import read_scene
from coperceive.viewdata import pose_times

FORMAT = "coperceive-payload-sizes"
FORMAT_VERSION = 1
POINT_INDEX_FILE = "point_index.parquet"
POINT_BYTES = 16
"""Bytes per stored point: x, y, z, intensity as little-endian float32 (``store.py``)."""
BOX_RECORD = struct.Struct("<11fH")
"""One box: cx, cy, cz, length, width, height, qw, qx, qy, qz and score as little-endian
float32, then the class as a little-endian uint16 index into the sorted class list."""
SENT_SOURCE = "single"
"""The run source counted as what an agent sends: its own detections."""

POINTS_TEXT = (
    "Raw points as the scene store keeps them: x, y, z and intensity as four "
    f"little-endian float32 per point ({POINT_BYTES} bytes), the nbytes of point_index.parquet "
    "summed over the agent's sweeps at exactly this sample time."
)
BOXES_TEXT = (
    f"Boxes packed as one {BOX_RECORD.size}-byte record each: centre, size and rotation "
    "quaternion as stored (10 float32), score (float32; not a number for an annotation) and "
    "the class as a uint16 index into the sorted class list, little-endian, no header."
)
FEATURES_TEXT = (
    "Features that the agents of an intermediate-fusion run sent to the receiving agent, in the "
    "bytes that the run's plugin counted while the model ran (transmitted.json). Nothing is "
    "worked out here."
)
NO_RUN = "No prediction run is shown, and only a run has transmitted features."
NOT_IN_RUN = "The run was made without this agent, so it sent nothing that could be measured."
NO_POINT_INDEX = "This scene has no point index, so no sweep can be measured."
NO_SWEEPS = "No lidar sweep of this agent is stored in the scene."
NO_ANNOTATIONS = "This agent has no boxes in the scene's annotations."
NOT_RECORDED = "not_recorded"
"""``missing`` code: the agent has neither a pose nor a box at the sample."""
NOT_COVERED = "not_covered"
"""``missing`` code: the agent has a pose and no box, and the source holds no box of any agent
at that sample (for a run, no ``single`` box: its other outputs do not count)."""
NOT_ANSWERED = "not_answered"
"""``missing`` code of features: the run has no transmitted sizes at the sample."""
RECEIVER = "receiver"
"""``missing`` code of features: the agent received at the sample. It sends nothing there, so it
has no size; unlike every other code this is not a measurement that is missing."""


class PayloadError(CoperceiveError):
    """A request that cannot be answered; ``status`` is the HTTP status it maps to."""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class BoxValues:
    """The fields of one box that :data:`BOX_RECORD` packs."""

    category: str
    score: float | None
    geometry: tuple[float, ...]  # cx, cy, cz, length, width, height, qw, qx, qy, qz


def check_ids(scene_id: str, run_id: str | None) -> None:
    """The scene id and the run id pass the predictions name rule (400 otherwise).

    Called before any path is built from them; the scene id is checked only when a run is
    asked for, because the scene folder has its own rule in the server."""
    try:
        if run_id is not None:
            check_run_id(run_id)
            check_scene_id(scene_id)
    except PredictionError as error:
        raise PayloadError(str(error), status=400) from error


def serialise_boxes(boxes: Sequence[BoxValues], classes: Sequence[str]) -> bytes:
    """The bytes the boxes would take as :data:`BOX_RECORD` records, in order."""
    index = {name: position for position, name in enumerate(classes)}
    parts: list[bytes] = []
    for box in boxes:
        score = math.nan if box.score is None else box.score
        try:
            parts.append(BOX_RECORD.pack(*box.geometry, score, index[box.category]))
        except (OverflowError, struct.error) as error:
            raise PayloadError(
                f"a {box.category} box does not fit the {BOX_RECORD.size}-byte record "
                f"({error}); check the box values in the scene or the run",
                status=422,
            ) from error
    return b"".join(parts)


def measure_payloads(
    scene_dir: Path,
    scene_id: str,
    *,
    points_dir: Path | None = None,
    predictions_root: Path | None = None,
    run_id: str | None = None,
) -> dict[str, object]:
    """The payload sizes of every agent at every sample of the scene in ``scene_dir``.

    ``points_dir`` is the folder whose ``point_index.parquet`` is read (default
    ``scene_dir``). With ``run_id`` the boxes are the run's ``single`` output under
    ``predictions_root``; without it, the scene's annotations. Features need ``run_id``;
    without usable sizes every agent's ``note`` says why, and the other two are still measured.

    An agent with a pose and no box at a sample sends 0 bytes only where the source holds
    boxes of some agent at that time: an annotation, or for a run a ``single`` row (a
    ``fused`` row says nothing about what the agents sent, and a record that the run finished
    the scene does not stand in for per-agent rows). Otherwise the value is missing with the
    code :data:`NOT_COVERED`: an imported run or a dataset may hold boxes for some samples
    only, or per-agent boxes at keyframes only."""
    check_ids(scene_id, run_id)
    try:
        scene = read_scene(scene_dir, points=False)
    except (CoperceiveError, OSError, ValueError, KeyError, TypeError) as error:
        raise PayloadError(
            f"scene {scene_id!r} cannot be read ({error}); prepare it again", status=422
        ) from error
    times = list(pose_times(scene))
    agents = [agent.agent_id for agent in scene.agents]
    posed = {agent.agent_id: {pose.time_us for pose in agent.poses} for agent in scene.agents}
    points = _point_sizes(points_dir or scene_dir, scene_id)
    if run_id is None:
        boxes = [
            BoxValues(ann.category, None, _geometry(ann.center, ann.size_lwh, ann.box_from_rpy))
            for ann in scene.annotations
        ]
        owners = [(ann.agent_id, ann.time_us) for ann in scene.annotations]
        classes = sorted({box.category for box in boxes})
        covered = {ann.time_us for ann in scene.annotations}
        boxes_from: dict[str, object] = {"kind": "annotations", "run_id": None, "source": None}
        absent = {agent: NO_ANNOTATIONS for agent in agents}
        features: SceneSizes | str = NO_RUN
        taking_part: list[object] | None = None
    else:
        if predictions_root is None:
            raise PayloadError("no predictions root", status=404)
        boxes, owners, classes = _run_boxes(predictions_root, run_id, scene_id)
        covered = {time_us for _, time_us in owners}
        boxes_from = {"kind": "run", "run_id": run_id, "source": SENT_SOURCE}
        absent = {
            agent: (
                f"Run {run_id} has no {SENT_SOURCE} boxes for this agent in this scene, so "
                "what it would send is not known. The fused output is not counted."
            )
            for agent in agents
        }
        provenance = read_run_meta(predictions_root, run_id).provenance or {}
        features = _run_features(provenance, predictions_root, run_id, scene_id, agents)
        listed = provenance.get("agents")
        taking_part = cast(list[object], listed) if isinstance(listed, list) else None
    grouped: dict[tuple[str, int], list[BoxValues]] = defaultdict(list)
    for owner, box in zip(owners, boxes, strict=True):
        grouped[owner].append(box)
    with_boxes = {agent for agent, _ in owners}
    features_from: dict[str, object] | None = None
    if isinstance(features, SceneSizes):
        layers = list(features.layers)
        features_from = {"run_id": run_id, "bits": features.bits, "layers": layers}
    rows: list[dict[str, object]] = []
    for agent in scene.agents:
        agent_id = agent.agent_id
        left_in = taking_part is None or agent_id in taking_part
        rows.append(
            {
                "agent_id": agent_id,
                "agent_type": agent.agent_type.value,
                "display_name": agent.display_name,
                "raw_points": _points_column(points, agent_id, times),
                "boxes": _boxes_column(
                    grouped,
                    agent_id,
                    times,
                    posed[agent_id],
                    covered,
                    classes,
                    None if agent_id in with_boxes else absent[agent_id],
                ),
                "features": _features_column(
                    features,
                    agent_id,
                    times,
                    posed[agent_id],
                    None if left_in else NOT_IN_RUN,
                ),
            }
        )
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "scene_id": scene_id,
        "times_us": times,
        "boxes_from": boxes_from,
        "features_from": features_from,
        "serialisations": {
            "raw_points": {"bytes_per_item": POINT_BYTES, "text": POINTS_TEXT},
            "boxes": {"bytes_per_item": BOX_RECORD.size, "text": BOXES_TEXT},
            "features": {"text": FEATURES_TEXT},
        },
        "agents": rows,
    }


def _geometry(center: Iterable[float], size: Iterable[float], rotation: SE3) -> tuple[float, ...]:
    quaternion = (rotation.qw, rotation.qx, rotation.qy, rotation.qz)
    return (*center, *size, *quaternion)


_PointSizes = dict[tuple[str, int], tuple[int, int, int]] | None
"""(agent, time) -> (bytes, points, sweeps); None when the scene has no point index."""


def _point_sizes(directory: Path, scene_id: str) -> _PointSizes:
    path = directory / POINT_INDEX_FILE
    if not path.is_file():
        return None
    try:
        rows = pq.read_table(path, columns=["agent_id", "time_us", "nbytes", "count"]).to_pylist()
    except Exception as error:  # pyarrow error types are not in the stubs
        raise PayloadError(
            f"scene {scene_id!r}: {POINT_INDEX_FILE} cannot be read ({error}); prepare it again",
            status=422,
        ) from error
    sizes: dict[tuple[str, int], tuple[int, int, int]] = {}
    for number, row in enumerate(rows):
        nbytes, count = row.get("nbytes"), row.get("count")
        agent_id, time_us = row.get("agent_id"), row.get("time_us")
        if type(nbytes) is not int or type(count) is not int or nbytes != count * POINT_BYTES:
            raise PayloadError(
                f"scene {scene_id!r}: {POINT_INDEX_FILE} row {number} has nbytes {nbytes!r} for "
                f"{count!r} points, not {POINT_BYTES} bytes a point; the scene is damaged, "
                "prepare it again",
                status=422,
            )
        if count < 0 or not isinstance(agent_id, str) or type(time_us) is not int:
            raise PayloadError(
                f"scene {scene_id!r}: {POINT_INDEX_FILE} row {number} has no agent, no time or "
                "a negative point count; the scene is damaged, prepare it again",
                status=422,
            )
        key = (agent_id, time_us)
        total, points, sweeps = sizes.get(key, (0, 0, 0))
        sizes[key] = (total + nbytes, points + count, sweeps + 1)
    return sizes


def _points_column(sizes: _PointSizes, agent_id: str, times: Sequence[int]) -> dict[str, object]:
    if sizes is None:
        note: str | None = NO_POINT_INDEX
        found: list[tuple[int, int, int] | None] = [None for _ in times]
    else:
        found = [sizes.get((agent_id, time_us)) for time_us in times]
        stored = any(key[0] == agent_id for key in sizes)
        note = None if stored else NO_SWEEPS
    return {
        "note": note,
        "bytes": [None if item is None else item[0] for item in found],
        "points": [None if item is None else item[1] for item in found],
        "sweeps": [None if item is None else item[2] for item in found],
    }


def _boxes_column(
    grouped: dict[tuple[str, int], list[BoxValues]],
    agent_id: str,
    times: Sequence[int],
    posed: set[int],
    covered: set[int],
    classes: Sequence[str],
    note: str | None,
) -> dict[str, object]:
    sizes: list[int | None] = []
    counts: list[int | None] = []
    missing: list[str | None] = []
    for time_us in times:
        boxes = grouped.get((agent_id, time_us))
        gap = None
        if boxes is None and note is None:
            if time_us not in posed:
                gap = NOT_RECORDED
            elif time_us not in covered:
                gap = NOT_COVERED
        if note is not None or gap is not None:
            sizes.append(None)  # the whole agent (note) or this sample (gap) is not measured
            counts.append(None)
            missing.append(gap)
            continue
        boxes = boxes or []
        sizes.append(len(serialise_boxes(boxes, classes)))
        counts.append(len(boxes))
        missing.append(None)
    return {"note": note, "bytes": sizes, "boxes": counts, "missing": missing}


def _run_features(
    provenance: Mapping[str, object],
    root: Path,
    run_id: str,
    scene_id: str,
    agents: Sequence[str],
) -> SceneSizes | str:
    """The sizes that ``run.json`` lists for the scene, or a sentence: why there are none. Sizes
    that name an agent the scene lacks are not used: its bytes would be missing unseen."""
    block = provenance.get("transmitted_features")
    if block is None:
        return (
            f"Run {run_id} has no transmitted sizes. A run has them when its plugin measured its "
            "features (the OpenCOOD plugin: --option transmit_bits=32, which changes no box)."
        )
    scenes = cast(dict[str, object], block).get("scenes") if isinstance(block, dict) else None
    entries = cast(dict[str, object], scenes) if isinstance(scenes, dict) else {}
    if scene_id not in entries:
        return (
            f"Run {run_id} has transmitted sizes for other scenes and none for this one. Run the "
            "model again on this scene with the option that measures them."
        )
    try:
        sizes = read_listed_sizes(root / run_id, scene_id, entries[scene_id])
    except TransmittedError as error:
        return (
            f"The transmitted sizes of run {run_id} cannot be used: {error}. If the run is on a "
            "cluster, choose Open predictions for its job again: the app copies the file with the "
            "run. Otherwise open a complete copy of the run, or run the model again with --force."
        )
    named = {agent for frame in sizes.frames for agent in (frame.receiver, *frame.agents)}
    if gone := sorted(named - set(agents)):
        return (
            f"The transmitted sizes of run {run_id} name agent {gone[0]}, which this scene "
            "does not have: the scene was prepared again after the run. Run the model again with "
            "--force."
        )
    return sizes


def _features_column(
    found: SceneSizes | str,
    agent_id: str,
    times: Sequence[int],
    posed: set[int],
    left_out: str | None,
) -> dict[str, object]:
    """One agent's features. The receiver of a frame has no size there and the code
    :data:`RECEIVER`. An agent with a pose that a measured frame does not name sent nothing in
    it, which is 0 bytes; a sample without a frame was not measured."""
    sizes: list[int | None] = [None] * len(times)
    missing: list[str | None] = [None] * len(times)
    if isinstance(found, str):
        return {"note": found, "bytes": sizes, "missing": missing}
    by_time = {frame.time_us: frame for frame in found.frames}
    frames = [by_time.get(time_us) for time_us in times]
    named = any(
        frame is not None and (agent_id in frame.agents or frame.receiver == agent_id)
        for frame in frames
    )
    if left_out is not None and not named:
        return {"note": left_out, "bytes": sizes, "missing": missing}
    for index, (time_us, frame) in enumerate(zip(times, frames, strict=True)):
        if frame is not None and agent_id in frame.agents:
            sizes[index] = frame.agents[agent_id]
        elif frame is not None and frame.receiver == agent_id:
            missing[index] = RECEIVER
        elif time_us not in posed:
            missing[index] = NOT_RECORDED
        elif frame is None:
            missing[index] = NOT_ANSWERED
        else:
            sizes[index] = 0
    return {"note": None, "bytes": sizes, "missing": missing}


def _run_boxes(
    root: Path, run_id: str, scene_id: str
) -> tuple[list[BoxValues], list[tuple[str, int]], list[str]]:
    """The run's ``single`` boxes of the scene, their (agent, time) and the class list."""
    try:
        scene_output_dir(root, run_id, scene_id)  # refused when it leaves the predictions root
    except PredictionError as error:
        raise PayloadError(str(error), status=400) from error
    try:
        if not (root / run_id / RUN_FILE).is_file():
            raise PayloadError(f"no run {run_id!r} under the predictions root", status=404)
        if not (root / run_id / scene_id / BOXES_FILE).is_file():
            raise PayloadError(
                f"run {run_id!r} has no predictions for scene {scene_id!r}", status=404
            )
        meta = read_run_meta(root, run_id)
        every = read_boxes(root, run_id, scene_id)
    except PredictionError as error:
        raise PayloadError(f"run {run_id!r}: {error}", status=422) from error
    rows = [box for box in every if box.source == SENT_SOURCE]
    boxes = [
        BoxValues(row.category, row.score, _geometry(row.center, row.size_lwh, row.box_from_rpy))
        for row in rows
    ]
    classes = sorted({*meta.categories, *(box.category for box in boxes)})
    return boxes, [(row.agent_id, row.time_us) for row in rows], classes
