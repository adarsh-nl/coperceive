# SPDX-License-Identifier: Apache-2.0
"""Statistics of a folder of prepared scenes, as one JSON document.

The document describes the scenes that were read and nothing else: no path, no
user and no host name is written into it, and the same scenes give the same
bytes. Only the scene tables are read (``read_scene(points=False)``): no point
data. Timing, pose steps and cross-agent agreement come from the helpers that
``coperceive validate`` uses, not from a copy of them.

Cost, per scene: one pass over the pose, box and image tables. The cross-agent
time difference asks twice, for every pose of the reference agent and every
other agent, for the nearest pose of every agent, and each answer scans that
agent's poses: poses per agent squared times agents squared. Agreement looks
only at boxes whose track id two agents share: at each time and for each pair
of agents it matches the two agents' shared boxes (their product), and each
body-frame box costs a scan of its agent's poses. Boxes without a shared id are
never paired. Memory: every measured value is held until the end, so it grows
with the number of boxes and poses.
"""

from __future__ import annotations

import math
import os
from bisect import bisect_right
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import cast

from coperceive.dataset_stats.spec import (
    DEFINITIONS,
    FORMAT,
    FORMAT_VERSION,
    MEASURED,
    MEASURES,
    NO_BOXES,
    NO_POSE_AT_BOX,
    NOT_APPLICABLE,
    NOT_RECORDED,
    NOTE,
    PER_CLASS,
    SHARED_APART,
    SIDECAR,
    TIMING,
    DatasetStatsError,
    Measure,
)
from coperceive.errors import CoperceiveError
from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.se3 import SE3
from coperceive.seen_by import adapter_name
from coperceive.store import read_scene
from coperceive.validate import (
    Pools,
    Thresholds,
    agreement,
    cross_sync,
    distribution,
    pose_steps,
    time_sync,
)
from coperceive.viewdata import pose_times, scene_directories


def stats_target(root: Path, out: Path | None) -> Path:
    """Where the document of ``root`` is written. Raises before any scene is read when
    the folder of that place cannot be written to, or when no ``out`` is given and the
    default place would be inside a scene folder."""
    if out is None:
        if (root / "manifest.json").is_file():
            raise DatasetStatsError(
                f"{root} is one scene folder, and nothing is written inside a scene folder. "
                "Pass --out FILE to say where the statistics go."
            )
        out = root / SIDECAR
    if out.is_dir():
        raise DatasetStatsError(
            f"{out} is a folder. Pass --out with the name of the file to write."
        )
    parent = out.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.is_dir() or not os.access(parent, os.W_OK):
        raise DatasetStatsError(
            f"Cannot write {out}: {parent} is not a folder you can write to. Pass --out FILE "
            "to write the statistics somewhere else."
        )
    return out


class _Tally:
    """What the scenes add up to, before it is written out."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str | None], list[float]] = {}
        self.left_out: Counter[str] = Counter()
        self.adapters: Counter[str] = Counter()
        self.agent_types: Counter[str] = Counter()
        self.classes: Counter[str] = Counter()
        self.scenes: list[dict[str, object]] = []
        self.unreadable: list[dict[str, object]] = []
        self.with_visibility = 0
        self.with_track = 0
        self.agents_timed = 0
        self.intervals = 0
        self.gaps = 0
        self.two_agent_scenes = 0
        self.shared_ids = 0
        self.pools = Pools()

    def add(self, name: str, value: float, category: str | None = None) -> None:
        self.values.setdefault((name, category), []).append(value)


def dataset_stats(root: Path, *, label: str | None = None) -> dict[str, object]:
    """Read every scene folder under ``root`` and return the statistics document.

    A scene folder that cannot be read is listed under ``unreadable`` by folder name
    and error type (the message can hold a path, so it is not kept) and left out.
    """
    if not root.is_dir():
        raise DatasetStatsError(
            f"{root} is not a folder. Pass the folder that holds your prepared scenes."
        )
    try:
        folders = scene_directories(root)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise DatasetStatsError(
            f"Cannot list {root}: {reason}. Check that you can read that folder."
        ) from None
    if not folders:
        raise DatasetStatsError(
            f"There are no scene folders in {root}. A scene folder contains manifest.json. "
            "Pass the folder that holds your prepared scenes, or prepare the dataset first."
        )
    tally = _Tally()
    limits = Thresholds()
    for folder in folders:
        try:
            scene = read_scene(folder, points=False)
        except (OSError, ValueError, KeyError, TypeError, CoperceiveError) as exc:
            tally.unreadable.append({"folder": folder.name, "error": type(exc).__name__})
            continue
        tally.adapters[adapter_name(folder) or "unknown"] += 1
        _add_scene(scene, tally, limits)
    if not tally.scenes:
        raise DatasetStatsError(
            f"None of the {len(folders)} scene folders in {root} could be read. Run "
            "`coperceive validate` on that folder to see each error, or prepare the "
            "scenes again."
        )
    return _document(tally, limits, label)


def _add_scene(scene: Scene, tally: _Tally, limits: Thresholds) -> None:
    samples = pose_times(scene)
    tally.scenes.append(
        {
            "scene_id": scene.scene_id,
            "samples": len(samples),
            "agents": len(scene.agents),
            "boxes": len(scene.annotations),
        }
    )
    tally.add("agents_per_scene", len(scene.agents))
    poses: dict[str, dict[int, SE3]] = {}
    at_sample: Counter[int] = Counter()
    boxes_at: Counter[tuple[str, int]] = Counter()
    for agent in scene.agents:
        tally.agent_types[agent.agent_type.value] += 1
        poses[agent.agent_id] = {pose.time_us: pose.world_from_body for pose in agent.poses}
        for pose in agent.poses:
            at_sample[pose.time_us] += 1
            boxes_at[(agent.agent_id, pose.time_us)] += 0
        for first, second in zip(agent.poses, agent.poses[1:], strict=False):
            tally.add("pose_interval_ms", (second.time_us - first.time_us) / 1000.0)
    for count in at_sample.values():
        tally.add("agents_per_sample", count)
    shared: set[str] = set()
    if len(scene.agents) > 1:
        shared = {item.track_id for item in scene.objects}
    shared_at: dict[int, list[Annotation]] = {}
    for box in scene.annotations:
        boxes_at[(box.agent_id, box.time_us)] += 1
        if box.track_id in shared:
            shared_at.setdefault(box.time_us, []).append(box)
        tally.classes[box.category] += 1
        tally.with_visibility += int(box.visibility is not None)
        tally.with_track += int(box.track_id is not None)
        for name, size in zip(PER_CLASS, box.size_lwh, strict=True):
            tally.add(name, size, box.category)
        pose = poses[box.agent_id].get(box.time_us)
        if pose is None:
            tally.left_out["object_range_m"] += 1
            continue
        centre = box.center if box.frame is BoxFrame.WORLD else pose.apply(box.center)
        tally.add("object_range_m", math.hypot(centre[0] - pose.tx, centre[1] - pose.ty))
    for count in boxes_at.values():
        tally.add("boxes_per_agent_sample", count)
    rows, missing = time_sync(scene, limits)
    tally.pools.missing_frames += missing
    for row in rows:
        rate = row["rate_hz"]
        if isinstance(rate, float):
            tally.add("nominal_rate_hz", rate)
            tally.agents_timed += 1
        else:
            tally.left_out["nominal_rate_hz"] += 1
        tally.gaps += cast(int, row["gaps_over_nominal"])
        tally.intervals += max(0, cast(int, row["samples"]) - 1)
    cross_sync(scene, limits, tally.pools)
    pose_steps(scene, limits, tally.pools)
    tally.two_agent_scenes += int(len(scene.agents) > 1)
    tally.shared_ids += len(shared)
    # The helper gets one time at a time and only the boxes of shared tracks. It pairs
    # shared ids first and in box order, so its shared-track pairs are the ones it finds on
    # the whole scene, without scanning every box for every time and without its second
    # stage (nearest-centre pairing of all other boxes), whose pairs are not used here. One
    # difference: on the whole scene the helper gives up on two agents at a time when one
    # of their other boxes has no pose to place it; here their shared tracks still count.
    for time_us in sorted(shared_at):
        boxes = tuple(shared_at[time_us])
        if len({box.agent_id for box in boxes}) > 1:
            agreement(replace(scene, annotations=boxes, images=()), limits, tally.pools)


def _document(tally: _Tally, limits: Thresholds, label: str | None) -> dict[str, object]:
    pools = tally.pools
    for name, pooled in (
        ("cross_agent_time_difference_ms", [value / 1000.0 for value in pools.nearest_abs_dt]),
        ("pose_step_speed_m_s", pools.speeds),
        ("shared_track_centre_error_m", pools.shared_center),
        ("shared_track_yaw_error_deg", pools.shared_yaw),
        (
            "shared_track_size_error_m",
            [
                max(sizes)
                for sizes in zip(
                    pools.shared_length, pools.shared_width, pools.shared_height, strict=True
                )
            ],
        ),
    ):
        if pooled:
            tally.values[(name, None)] = pooled
    tally.left_out["cross_agent_time_difference_ms"] = pools.cross_queries - len(
        pools.nearest_abs_dt
    )
    measures: list[dict[str, object]] = []
    for measure in MEASURES:
        if measure.name in PER_CLASS:
            for category in sorted(tally.classes):
                measures.append(_measure_json(measure, category, tally, limits))
        else:
            measures.append(_measure_json(measure, None, tally, limits))
    boxes = sum(tally.classes.values())
    scenes = sorted(tally.scenes, key=lambda row: str(row["scene_id"]))
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "label": label or "+".join(sorted(tally.adapters)),
        "note": NOTE,
        "definitions": DEFINITIONS,
        "adapters": dict(sorted(tally.adapters.items())),
        "totals": {
            "scenes": len(scenes),
            "samples": sum(cast(int, row["samples"]) for row in scenes),
            "agents": sum(tally.agent_types.values()),
            "boxes": boxes,
        },
        "scenes": scenes,
        "unreadable": tally.unreadable,
        "agent_types": dict(sorted(tally.agent_types.items())),
        "classes": dict(sorted(tally.classes.items())),
        "coverage": {
            "visibility": _coverage_json(
                "Boxes that have a visibility value. Its scale is the dataset's own, so the "
                "values themselves are not binned.",
                "No box in these scenes has a visibility value.",
                tally.with_visibility,
                boxes,
            ),
            "track_id": _coverage_json(
                "Boxes that have a track id.",
                "No box in these scenes has a track id.",
                tally.with_track,
                boxes,
            ),
        },
        "timing": {
            "definition": TIMING,
            "gap_factor": limits.gap_factor,
            "sync_tolerance_us": limits.sync_tolerance_us,
            "nearest_tolerance_us": limits.nearest_tolerance_us,
            "agents_timed": tally.agents_timed,
            "intervals": tally.intervals,
            "gaps": tally.gaps,
            "missing_frames": pools.missing_frames,
            "cross_agent_queries": pools.cross_queries,
            "cross_agent_misses": pools.cross_misses,
        },
        "measures": measures,
    }


def _coverage_json(definition: str, absent: str, with_value: int, boxes: int) -> dict[str, object]:
    if with_value:
        status, reason = MEASURED, None
    elif boxes:
        status, reason = NOT_RECORDED, absent
    else:
        status, reason = NOT_APPLICABLE, NO_BOXES
    return {
        "definition": definition,
        "status": status,
        "reason": reason,
        "boxes": boxes,
        "with_value": with_value,
        "share": with_value / boxes if with_value else None,
    }


def _why_empty(measure: Measure, tally: _Tally, limits: Thresholds) -> tuple[str, str]:
    """The status and reason of a measure without values, from what was counted."""
    if measure.name.startswith("shared_track_"):
        if not tally.two_agent_scenes:
            return NOT_APPLICABLE, "No scene has two agents."
        if tally.shared_ids:
            return NOT_RECORDED, SHARED_APART
    elif measure.name == "object_range_m" and tally.classes:
        return NOT_RECORDED, NO_POSE_AT_BOX
    elif measure.name == "cross_agent_time_difference_ms" and tally.pools.cross_queries:
        limit_s = limits.nearest_tolerance_us / 1_000_000.0
        return (
            NOT_RECORDED,
            f"No other agent has a pose within {limit_s:g} s of a pose of the reference agent.",
        )
    return measure.empty_status, measure.empty_reason


def _measure_json(
    measure: Measure, category: str | None, tally: _Tally, limits: Thresholds
) -> dict[str, object]:
    found = tally.values.get((measure.name, category), [])
    values = [float(value) for value in found if math.isfinite(value)]
    row: dict[str, object] = {
        "name": measure.name,
        "class": category,
        "unit": measure.unit,
        "whole": measure.whole,
        "definition": measure.definition,
        "status": MEASURED,
        "reason": None,
        "left_out": tally.left_out[measure.name] + len(found) - len(values),
        "summary": distribution(values).as_json(),
        "histogram": None,
    }
    if not values:
        row["status"], row["reason"] = _why_empty(measure, tally, limits)
        return row
    counts = [0] * (len(measure.edges) + 1)
    for value in values:
        counts[bisect_right(measure.edges, value)] += 1
    row["histogram"] = {
        "edges": list(measure.edges),
        "counts": counts[1:-1],
        "below": counts[0],
        "above": counts[-1],
    }
    return row
