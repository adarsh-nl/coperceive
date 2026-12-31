# SPDX-License-Identifier: Apache-2.0
"""Feature maps of one scene of a run, for the viewer (``docs/spec/feature-capture.md``).

Two reads back the viewer's routes: the scene's feature index (which samples have maps, why
they stop, and where each frame's planes lie in the world) and one frame's planes as bytes.
Every file, ``run.json`` included, is read with the capture store's own reader and checked
against what wrote it: ``run.json`` lists the scene index with its SHA-256, the scene index
lists each frame's two files with theirs, and a frame's index gives the size and SHA-256 of
its planes. Nothing is read through a link or from outside the run folder, and no error
names a path.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel

from coperceive.evaluation.predictions import (
    RUN_FILE,
    PredictionError,
    RunMeta,
    check_run_id,
    check_scene_id,
)
from coperceive.evalview import EvalViewError
from coperceive.models.capture import (
    FEATURES_DIR,
    MAX_INDEX_BYTES,
    MAX_SCENE_INDEX_BYTES,
    SCENE_INDEX,
    FeatureError,
    FrameIndex,
    StoredFrame,
    parse_frame_index,
    parse_scene_index,
    read_planes,
    read_regular,
)
from coperceive.se3 import SE3

VIEW_FORMAT = "coperceive-feature-view"
BUDGET_REASON = "byte budget reached"
# run.json is read for the routes with the same bound as a scene index: it lists one entry
# per scene, far below this for any real run.
MAX_RUN_FILE_BYTES = MAX_SCENE_INDEX_BYTES
STORED_STATUSES = ("complete", "partial", "unavailable")


class FeaturePlaneView(BaseModel):
    # weight: the agent's share in the fusion, from 0 to 1 (FeatureWeightsView says which).
    kind: Literal["agent", "fused", "weight"]
    agent_id: str | None
    rows: int
    cols: int
    # A cell's value is about scale * its byte; 0 for a plane with no positive value.
    scale: float
    non_finite: int
    # Where the plane starts in the frame's planes (GET .../features/{time_us}).
    offset: int


class FeatureWeightsView(BaseModel):
    """What a frame's ``weight`` planes hold, or why it has none (``reason``)."""

    measure: Literal["fused_share", "attention_share", "channel_share"] | None
    layer: str | None
    reason: str | None


class FeatureFrameView(BaseModel):
    time_us: int
    # The agent whose body frame the grid is in (the agent the model fuses into).
    agent_id: str
    # The rectangle's outer corners in the world, [x, y, z] in metres: row 0 column 0, row 0
    # last column, last row column 0, last row last column. z is the bottom of the grid's
    # height range (a plane has no height; the viewer draws it there).
    corners: list[list[float]]
    planes: list[FeaturePlaneView]
    bytes: int
    # null for a frame saved in format version 1, which has no fusion weights.
    weights: FeatureWeightsView | None


class FeatureIndexView(BaseModel):
    format: Literal["coperceive-feature-view"]
    format_version: Literal[1]
    run_id: str
    scene_id: str
    # The scene's capture status in run.json; not_captured when the run lists no capture for
    # the scene.
    status: Literal["complete", "partial", "unavailable", "not_captured"]
    # Why maps stop, when they do: the byte budget, another reason capture stopped, a model
    # that cannot be captured, a run made without capture (not_captured), a run that captured
    # but lists nothing for this scene (not_in_capture: the scene did not complete, or it was
    # skipped or not selected while the run captured), or maps the run saved that this copy of
    # it does not have (not_here: the scene has no features folder; status is still the run's).
    stop: (
        Literal["budget", "stopped", "unavailable", "not_captured", "not_in_capture", "not_here"]
        | None
    )
    reason: str | None
    # The samples run.json lists maps for in this scene, and the size of their files.
    saved_frames: int
    saved_bytes: int
    max_bytes: int | None
    model_class: str | None
    agent_layer: str | None
    fused_layer: str | None
    frames: list[FeatureFrameView]


def _refused(error: Exception) -> EvalViewError:
    """A stored file that no longer is what was recorded: said in the reader's own words
    (never a path), with what to do."""
    why = str(error) if isinstance(error, FeatureError) else type(error).__name__
    return EvalViewError(
        f"The scene's feature files do not match what the run recorded ({why}). Run the scene "
        "again with --capture-features and --force to write them again.",
        status=409,
    )


def _locate(root: Path, run_id: str, scene_id: str) -> tuple[Path, Mapping[str, object] | None]:
    """The run folder, resolved, and its ``feature_capture`` block (``None`` without one)."""
    try:
        check_run_id(run_id)
        check_scene_id(scene_id)
    except PredictionError as error:
        raise EvalViewError(str(error), status=400) from None
    base = root.resolve()
    run_dir = base / run_id
    try:
        linked = run_dir.is_symlink()
    except OSError:
        # An over-long name (Python before 3.13 raises here, with the path in the message):
        # read_regular below refuses it with the error's type name, as on later versions.
        linked = False
    if linked:
        raise EvalViewError(
            f"Run {run_id!r} is a link. Feature maps are read only from a run's own folder; "
            "open the folder it leads to as the predictions root instead.",
            status=403,
        )
    try:
        data = read_regular(run_dir, RUN_FILE, MAX_RUN_FILE_BYTES)
    except (FileNotFoundError, NotADirectoryError):
        raise EvalViewError(
            f"Run {run_id!r} has no {RUN_FILE} in the predictions root. Choose a run listed "
            "under Predictions.",
            status=404,
        ) from None
    except (FeatureError, OSError) as error:
        why = str(error) if isinstance(error, FeatureError) else type(error).__name__
        raise EvalViewError(
            f"The {RUN_FILE} of run {run_id!r} cannot be read ({why}). Feature maps are read "
            "only from a run's own files; copy the run folder here again.",
            status=409,
        ) from None
    try:
        meta = RunMeta.from_json(json.loads(data.decode("utf-8")), directory_name=run_id)
    except (PredictionError, ValueError, RecursionError) as error:
        why = str(error) if isinstance(error, PredictionError) else type(error).__name__
        raise EvalViewError(
            f"The {RUN_FILE} of run {run_id!r} is not a run record Coperceive can read ({why}). "
            "Copy the run folder here again, or run the model again.",
            status=409,
        ) from None
    block = (meta.provenance or {}).get("feature_capture")
    return run_dir, cast(Mapping[str, object], block) if isinstance(block, Mapping) else None


def _scene_entry(block: Mapping[str, object] | None, scene_id: str) -> Mapping[str, object] | None:
    scenes = block.get("scenes") if block is not None else None
    if not isinstance(scenes, Mapping):
        return None
    entry = cast(Mapping[str, object], scenes).get(scene_id)
    return cast(Mapping[str, object], entry) if isinstance(entry, Mapping) else None


def _not_here(run_dir: Path, scene_id: str, entry: Mapping[str, object] | None) -> bool:
    """Whether the run saved maps for the scene and this copy of it has no features folder (a
    copy of a cluster run the desktop app made, before the scene's maps are fetched)."""
    if entry is None or entry.get("index") is None or entry.get("frames") == 0:
        return False
    folder = run_dir / scene_id / FEATURES_DIR
    return not (folder.is_symlink() or folder.exists())


def _stored(run_dir: Path, scene_id: str, entry: Mapping[str, object]) -> tuple[StoredFrame, ...]:
    """The scene index's frames, after its bytes matched the hash ``run.json`` lists."""
    if entry.get("index") is None or entry.get("frames") == 0:
        return ()
    if _not_here(run_dir, scene_id, entry):
        raise EvalViewError(
            f"Run {run_dir.name!r} saved feature maps for scene {scene_id!r}, but this copy of "
            "the run has no features folder for it. Copy the scene's features folder into this "
            "copy of the run to see them.",
            status=404,
        )
    try:
        data = read_regular(run_dir / scene_id / FEATURES_DIR, SCENE_INDEX, MAX_SCENE_INDEX_BYTES)
        if hashlib.sha256(data).hexdigest() != entry.get("index_sha256"):
            raise FeatureError("the scene index is not the file run.json lists")
        frames = parse_scene_index(data, scene_id)
        if len(frames) != entry.get("frames"):
            raise FeatureError("the scene index does not hold the frames run.json counts")
    except (FeatureError, OSError) as error:
        raise _refused(error) from None
    return frames


def _frame_index(run_dir: Path, scene_id: str, frame: StoredFrame) -> FrameIndex:
    try:
        data = read_regular(run_dir / scene_id / FEATURES_DIR, frame.index, MAX_INDEX_BYTES)
        if hashlib.sha256(data).hexdigest() != frame.index_sha256:
            raise FeatureError(f"{frame.index} is not the file the scene index lists")
        index = parse_frame_index(data)
        same = (index.scene_id, index.time_us, index.planes_sha256)
        if same != (scene_id, frame.time_us, frame.planes_sha256):
            raise FeatureError(f"{frame.index} names another scene, time or planes file")
    except (FeatureError, OSError) as error:
        raise _refused(error) from None
    return index


def _numbers(value: object) -> list[float]:
    return [float(item) for item in cast(list[float], value)]


def _frame_view(index: FrameIndex) -> dict[str, object]:
    grid = index.grid
    placed = cast(dict[str, float], grid["world_from_body"])
    pose = {key: float(value) for key, value in placed.items()}
    world = SE3(pose["qw"], pose["qx"], pose["qy"], pose["qz"], pose["tx"], pose["ty"], pose["tz"])
    (x, y), (cx, cy), (rx, ry) = (
        _numbers(grid[key]) for key in ("corner_xy_m", "col_edge_xy_m", "row_edge_xy_m")
    )
    z = _numbers(grid["z_range_m"])[0]
    body = [(x, y), (x + cx, y + cy), (x + rx, y + ry), (x + cx + rx, y + cy + ry)]
    planes: list[dict[str, object]] = []
    offset = 0
    for plane in index.planes:
        planes.append(
            {
                "kind": plane.kind,
                "agent_id": plane.agent_id,
                "rows": plane.rows,
                "cols": plane.cols,
                "scale": plane.scale,
                "non_finite": plane.non_finite,
                "offset": offset,
            }
        )
        offset += plane.rows * plane.cols
    return {
        "time_us": index.time_us,
        "agent_id": str(grid["agent_id"]),
        "corners": [list(world.apply((px, py, z))) for px, py in body],
        "planes": planes,
        "bytes": index.planes_bytes,
        "weights": asdict(index.weights) if index.weights is not None else None,
    }


def _stop(status: str, reason: str | None, *, captured: bool) -> str | None:
    """``captured``: the run has a ``feature_capture`` block (it was made with the option)."""
    if status == "complete":
        return None
    if status == "partial":
        return "budget" if (reason or "").startswith(BUDGET_REASON) else "stopped"
    if status == "not_captured":
        return "not_in_capture" if captured else "not_captured"
    return status  # unavailable


def scene_features(root: Path, run_id: str, scene_id: str) -> dict[str, object]:
    """The body of ``GET /api/scenes/{scene_id}/predictions/{run_id}/features``."""
    run_dir, block = _locate(root, run_id, scene_id)
    entry = _scene_entry(block, scene_id)
    status = "not_captured" if entry is None else str(entry.get("status"))
    if entry is not None and status not in STORED_STATUSES:
        raise _refused(FeatureError("run.json gives the scene an unknown capture status"))
    reason = entry.get("reason") if entry is not None else None
    reason = reason if isinstance(reason, str) else None
    absent = _not_here(run_dir, scene_id, entry)
    stored = () if entry is None or absent else _stored(run_dir, scene_id, entry)
    indexes = [_frame_index(run_dir, scene_id, frame) for frame in stored]
    model = dict(indexes[0].model) if indexes else {}
    limit = block.get("max_bytes") if block is not None else None

    def text(key: str) -> str | None:
        value = model.get(key)
        return value if isinstance(value, str) else None

    def count(key: str) -> int:
        value = entry.get(key) if entry is not None else None
        return value if type(value) is int else 0

    return {
        "format": VIEW_FORMAT,
        "format_version": 1,
        "run_id": run_id,
        "scene_id": scene_id,
        "status": status,
        "stop": "not_here" if absent else _stop(status, reason, captured=block is not None),
        "reason": reason,
        "saved_frames": count("frames"),
        "saved_bytes": count("bytes") + count("index_bytes"),
        "max_bytes": limit if type(limit) is int else None,
        "model_class": text("class"),
        "agent_layer": text("agent_layer"),
        "fused_layer": text("fused_layer"),
        "frames": [_frame_view(index) for index in indexes],
    }


def frame_planes(root: Path, run_id: str, scene_id: str, time_us: int) -> bytes:
    """The planes file of one stored frame, after its size and SHA-256 matched its index.
    Bounded by the format's limits on a frame (``planes_bytes``)."""
    run_dir, block = _locate(root, run_id, scene_id)
    entry = _scene_entry(block, scene_id)
    stored = () if entry is None else _stored(run_dir, scene_id, entry)
    frame = next((item for item in stored if item.time_us == time_us), None)
    if frame is None:
        raise EvalViewError(
            f"Scene {scene_id!r} of run {run_id!r} has no feature map at time {time_us}. The "
            "scene's feature index lists the times that have one.",
            status=404,
        )
    index = _frame_index(run_dir, scene_id, frame)
    try:
        data = read_regular(run_dir / scene_id / FEATURES_DIR, frame.planes, index.planes_bytes)
        read_planes(index, data)
    except (FeatureError, OSError) as error:
        raise _refused(error) from None
    return data
