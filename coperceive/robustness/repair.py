# SPDX-License-Identifier: Apache-2.0
"""Repair methods: correct the poses of a faulted frame before the model receives it.

A repair method runs inside coperceive's own process, after the fault spec has been applied
and before the frame is sent. It gets what a real system would have: the poses as received,
the time each agent's data is from, the sensor mounts and the LiDAR sweeps as sent. It never
gets ground truth or the true poses. It returns corrected poses and per-agent diagnostics.

Methods come from the built-in table or from the ``coperceive.repairs`` entry-point group.
None runs unless its name is given (``model run --repair NAME``); a package's method is
imported only then, and a package cannot replace a built-in name. The contract is
``docs/spec/repair-plugin.md``.
"""

from __future__ import annotations

import array
import math
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import metadata
from types import MappingProxyType
from typing import Protocol, cast

import numpy as np
import numpy.typing as npt

from coperceive.errors import CoperceiveError
from coperceive.model import Scene, Sensor
from coperceive.se3 import SE3
from coperceive.transform import lookup_pose

GROUP = "coperceive.repairs"
BEV_GRID_SEARCH = "bev-grid-search"
REPAIR_FILE = "repair.json"
REPAIR_FORMAT = "coperceive-repair-diagnostics"
REPAIR_VERSION = 1

DiagnosticValue = bool | int | float | str
Points = npt.NDArray[np.float64]
Cells = npt.NDArray[np.int64]


class RepairError(CoperceiveError):
    """An unknown method, a bad option, or a method that broke the contract."""


@dataclass(frozen=True)
class RepairInput:
    """One frame as the model would receive it. Never ground truth or a true pose."""

    scene_id: str
    time_us: int
    ego_agent_id: str
    poses: Mapping[str, SE3]  # world <- body, as received (faulted)
    source_times_us: Mapping[str, int]  # the sample time each agent's data is from
    sensors: tuple[Sensor, ...]  # body <- sensor, as stored (believed)
    points: Mapping[tuple[str, str], bytes]  # (agent, sensor) -> xyzi_f32le sweep, as sent


@dataclass(frozen=True)
class RepairOutput:
    """Corrected poses (an agent left out keeps its received pose) and diagnostics."""

    poses: Mapping[str, SE3] = field(default_factory=dict[str, SE3])
    diagnostics: Mapping[str, Mapping[str, DiagnosticValue]] = field(
        default_factory=dict[str, Mapping[str, DiagnosticValue]]
    )


class RepairMethod(Protocol):
    name: str
    version: str
    modalities: tuple[str, ...]  # what the method reads from a frame

    def check_options(self, options: Mapping[str, str]) -> dict[str, str]:
        """Every option with its value in one canonical spelling; raises RepairError."""
        ...

    def repair(self, frame: RepairInput, options: Mapping[str, str]) -> RepairOutput: ...


@dataclass(frozen=True)
class RepairSelection:
    """``--repair NAME`` and its ``--repair-option K=V`` values, in the order given."""

    name: str
    options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class FrameRepair:
    """What the parent keeps of one repaired frame for the diagnostics file."""

    time_us: int
    received: Mapping[str, SE3]
    source_times_us: Mapping[str, int]
    output: RepairOutput


@dataclass
class ActiveRepair:
    """A resolved method with its checked options, and the frames of the current scene."""

    method: RepairMethod
    options: dict[str, str]
    frames: list[FrameRepair] = field(default_factory=list[FrameRepair])

    def record(self) -> dict[str, object]:
        """``provenance.repair`` and the cache key's ``repair``."""
        options = {key: self.options[key] for key in sorted(self.options)}
        return {"name": self.method.name, "version": self.method.version, "options": options}

    def apply(self, frame: RepairInput) -> dict[str, SE3]:
        """The poses to send: the method's checked corrections over the received poses.

        The method gets read-only copies of the frame's mappings, and everything the parent
        sends and records is built from its own snapshot taken before the call, so a method
        can change a pose only by returning it (and is refused for the ego)."""
        name = self.method.name
        received = dict(frame.poses)
        times = dict(frame.source_times_us)
        view = RepairInput(
            frame.scene_id,
            frame.time_us,
            frame.ego_agent_id,
            MappingProxyType(dict(received)),
            MappingProxyType(dict(times)),
            tuple(frame.sensors),
            MappingProxyType(dict(frame.points)),
        )
        try:
            output: object = self.method.repair(view, dict(self.options))
        except Exception as exc:  # the method is code from another package
            raise RepairError(
                f"repair method {name!r} failed on scene {frame.scene_id!r} at "
                f"{frame.time_us} µs ({type(exc).__name__}: {exc}). A method returns its "
                "corrections in a RepairOutput and cannot change the frame it is given; fix "
                "the method, or run without --repair"
            ) from exc
        checked = _checked_output(name, frame, received, output)
        self.frames.append(FrameRepair(frame.time_us, received, times, checked))
        return {agent: checked.poses.get(agent, pose) for agent, pose in received.items()}


_FIX = "; fix the method, or run without --repair"


def _checked_output(
    name: str, frame: RepairInput, received: Mapping[str, SE3], output: object
) -> RepairOutput:
    """A copy of ``output`` that the method can no longer change, or a RepairError."""
    where = f"repair method {name!r} at {frame.time_us} µs of scene {frame.scene_id!r}"
    if not isinstance(output, RepairOutput):
        raise RepairError(f"{where} returned {type(output).__name__}, not a RepairOutput{_FIX}")
    raw_poses = cast(object, output.poses)  # a method may build one with anything in it
    raw_diagnostics = cast(object, output.diagnostics)
    if not isinstance(raw_poses, Mapping) or not isinstance(raw_diagnostics, Mapping):
        raise RepairError(f"{where} returned poses or diagnostics that are not mappings{_FIX}")
    poses: dict[str, SE3] = {}
    for agent, pose in cast(Mapping[object, object], raw_poses).items():
        if agent == frame.ego_agent_id:
            raise RepairError(f"{where} changed the pose of the ego {agent!r}; it never may{_FIX}")
        if not isinstance(agent, str) or agent not in received or not isinstance(pose, SE3):
            raise RepairError(f"{where} returned a pose for {agent!r}, which the frame lacks{_FIX}")
        poses[agent] = pose
    diagnostics: dict[str, Mapping[str, DiagnosticValue]] = {}
    for agent, values in cast(Mapping[object, object], raw_diagnostics).items():
        if not isinstance(agent, str) or agent not in received or not isinstance(values, Mapping):
            raise RepairError(
                f"{where} returned diagnostics for {agent!r}, not one of its agents{_FIX}"
            )
        kept: dict[str, DiagnosticValue] = {}
        for key, value in cast(Mapping[object, object], values).items():
            finite = not isinstance(value, float) or math.isfinite(value)
            if not isinstance(key, str) or not isinstance(value, bool | int | float | str):
                finite = False
            if not finite:
                raise RepairError(
                    f"{where} returned the diagnostic {key!r}: {value!r}; a diagnostic is text, "
                    "a whole number, a finite number or a boolean under a text key"
                    f"{_FIX}"
                )
            kept[cast(str, key)] = cast(DiagnosticValue, value)
        diagnostics[agent] = kept
    return RepairOutput(poses, diagnostics)


# -- registry ----------------------------------------------------------------------------


_entries: dict[str, metadata.EntryPoint] | None = None


def clear_cache() -> None:
    global _entries
    _entries = None


def _entry_points() -> dict[str, metadata.EntryPoint]:
    global _entries
    if _entries is None:
        _entries = {entry.name: entry for entry in metadata.entry_points(group=GROUP)}
    return _entries


def repair_names() -> tuple[str, ...]:
    """Every name ``--repair`` accepts. No package is imported to list them."""
    return tuple(sorted({*_BUILTIN, *_entry_points()}))


def listed_repairs() -> list[dict[str, object]]:
    """Every name ``--repair`` accepts, in name order, for the fault studio's model list. A
    built-in method comes with its version, what it reads from a frame and the options a run
    records when none is given; a package's method by name only, with ``None`` for the rest,
    because listing never imports a package."""
    rows: list[dict[str, object]] = []
    for name in repair_names():
        builtin = _BUILTIN.get(name)
        if builtin is None:
            row: dict[str, object] = {"name": name, "source": "package"}
            rows.append({**row, "version": None, "modalities": None, "options": None})
            continue
        method = builtin()
        rows.append(
            {
                "name": name,
                "source": "builtin",
                "version": method.version,
                "modalities": list(method.modalities),
                "options": method.check_options({}),
            }
        )
    return rows


def resolve_repair(name: str) -> RepairMethod:
    """The built-in method ``name``, or the one an installed package registers under it."""
    builtin = _BUILTIN.get(name)
    if builtin is not None:
        return builtin()
    entry = _entry_points().get(name)
    if entry is None:
        raise RepairError(
            f"no repair method named {name!r}; known: {', '.join(repair_names())}. Check the "
            "spelling, or install the package that provides it"
        )
    package = "; fix or reinstall the package that provides it, or run without --repair"
    try:
        loaded: object = entry.load()
        made: object = loaded() if callable(loaded) else loaded
    except Exception as exc:  # importing and building run the package's own code
        raise RepairError(f"repair method {name!r} could not be loaded ({exc}){package}") from exc
    for attribute, kind in (("name", str), ("version", str), ("modalities", tuple)):
        if not isinstance(getattr(made, attribute, None), kind):
            raise RepairError(
                f"repair method {name!r} has no {attribute} of type {kind.__name__}{package}"
            )
    if getattr(made, "name", None) != name:
        called = getattr(made, "name", None)
        raise RepairError(
            f"entry point {name!r} names a repair method called {called!r}, so it is not "
            f"loaded under either name{package}"
        )
    for attribute in ("check_options", "repair"):
        if not callable(getattr(made, attribute, None)):
            raise RepairError(f"repair method {name!r} has no {attribute}(){package}")
    return cast(RepairMethod, made)


def activate(
    selection: RepairSelection, *, perturbed: bool, modalities: Sequence[str]
) -> ActiveRepair:
    """The method of ``selection`` with checked options, or a RepairError saying what to do."""
    if not perturbed:
        raise RepairError(
            "--repair needs --perturb: a repair method corrects the poses of a faulted run, "
            "and its diagnostics are measured against the fault. Add a fault spec"
        )
    method = resolve_repair(selection.name)
    if method.modalities and not set(method.modalities) & set(modalities):
        raise RepairError(
            f"repair method {method.name!r} reads {', '.join(method.modalities)} data, but this "
            f"model's frames carry only {', '.join(modalities) or 'nothing'}; choose a model "
            "that reads it, or run without --repair"
        )
    try:
        options = cast(object, method.check_options(dict(selection.options)))
    except RepairError:
        raise
    except Exception as exc:  # a package's own check
        raise RepairError(
            f"repair method {method.name!r} failed to check its options ({exc}); check the "
            "--repair-option values against the method's documentation, fix or reinstall the "
            "package that provides it, or run without --repair"
        ) from exc
    if not isinstance(options, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in cast(dict[object, object], options).items()
    ):
        raise RepairError(
            f"repair method {method.name!r} did not return its options as text, as the "
            "contract asks; fix or reinstall the package that provides it, or run without "
            "--repair"
        )
    return ActiveRepair(method, cast(dict[str, str], options))


# -- diagnostics ---------------------------------------------------------------------------


def pose_error(pose: SE3, true: SE3) -> dict[str, float]:
    """Horizontal distance and signed yaw difference (``pose`` minus ``true``, degrees)."""
    turn = math.degrees(_yaw(pose) - _yaw(true))
    turn = (turn + 180.0) % 360.0 - 180.0
    return {"xy_m": math.hypot(pose.tx - true.tx, pose.ty - true.ty), "yaw_deg": turn}


def repair_document(scene: Scene, ego_agent_id: str, active: ActiveRepair) -> dict[str, object]:
    """``repair.json`` of one scene. The errors are against the true pose of the sample each
    agent's data came from: the parent knows it, the method never sees it."""
    frames: list[dict[str, object]] = []
    for item in active.frames:
        agents: list[dict[str, object]] = []
        for agent_id, received in item.received.items():
            if agent_id == ego_agent_id:
                continue
            true = lookup_pose(scene.agent(agent_id), item.source_times_us[agent_id], max_gap_us=0)
            sent = item.output.poses.get(agent_id, received)
            agents.append(
                {
                    "agent_id": agent_id,
                    "changed": agent_id in item.output.poses,
                    "error_before": pose_error(received, true),
                    "error_after": pose_error(sent, true),
                    "diagnostics": dict(item.output.diagnostics.get(agent_id, {})),
                }
            )
        frames.append({"time_us": item.time_us, "agents": agents})
    return {
        "format": REPAIR_FORMAT,
        "format_version": REPAIR_VERSION,
        "scene_id": scene.scene_id,
        "ego_agent_id": ego_agent_id,
        "repair": active.record(),
        "frames": frames,
    }


def _yaw(pose: SE3) -> float:
    w, x, y, z = pose.qw, pose.qx, pose.qy, pose.qz
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


# -- bev-grid-search ------------------------------------------------------------------------

# name: (default, smallest, largest). min_gain_cells is a whole number.
_BEV_OPTIONS: dict[str, tuple[float, float, float]] = {
    "cell_m": (0.4, 0.05, 5.0),
    "window_m": (2.0, 0.0, 10.0),
    "yaw_window_deg": (3.0, 0.0, 20.0),
    "yaw_step_deg": (0.5, 0.05, 10.0),
    "range_m": (50.0, 1.0, 300.0),
    "min_height_m": (0.3, 0.0, 5.0),
    "margin": (0.1, 0.0, 10.0),
    "min_gain_cells": (20.0, 1.0, 1_000_000.0),
}


@dataclass(frozen=True)
class _Search:
    cell_m: float
    window_m: float
    yaw_window_deg: float
    yaw_step_deg: float
    range_m: float
    min_height_m: float
    margin: float
    min_gain_cells: int

    @staticmethod
    def parse(options: Mapping[str, str]) -> _Search:
        unknown = sorted(set(options) - set(_BEV_OPTIONS))
        if unknown:
            raise RepairError(
                f"repair method {BEV_GRID_SEARCH!r} has no option {unknown[0]!r}; its options "
                f"are {', '.join(_BEV_OPTIONS)}"
            )
        values: dict[str, float] = {}
        for key, (default, low, high) in _BEV_OPTIONS.items():
            text = options.get(key)
            try:
                value = default if text is None else float(text)
            except ValueError:
                value = math.nan
            valid = math.isfinite(value) and low <= value <= high
            if valid and key == "min_gain_cells":
                valid = value == int(value)
            if not valid:
                kind = "a whole number" if key == "min_gain_cells" else "a number"
                raise RepairError(
                    f"{BEV_GRID_SEARCH} option {key}={text!r} must be {kind} from {low:g} to "
                    f"{high:g}"
                )
            values[key] = value
        found = _Search(
            cell_m=values["cell_m"],
            window_m=values["window_m"],
            yaw_window_deg=values["yaw_window_deg"],
            yaw_step_deg=values["yaw_step_deg"],
            range_m=values["range_m"],
            min_height_m=values["min_height_m"],
            margin=values["margin"],
            min_gain_cells=int(values["min_gain_cells"]),
        )
        if found.window_m / found.cell_m > 25 or found.yaw_window_deg / found.yaw_step_deg > 40:
            raise RepairError(
                f"{BEV_GRID_SEARCH} would try more than 25 cells each way or 40 yaw steps each "
                "way; use a larger cell_m or yaw_step_deg, or a smaller window"
            )
        if found.range_m / found.cell_m > 1000:
            raise RepairError(
                f"{BEV_GRID_SEARCH}: range_m over cell_m must be at most 1000; use a larger "
                "cell_m or a smaller range_m"
            )
        return found

    def canonical(self) -> dict[str, str]:
        """Every option in one spelling that reads back as exactly the value searched with."""
        out = {key: repr(float(getattr(self, key))) for key in _BEV_OPTIONS}
        out["min_gain_cells"] = str(self.min_gain_cells)
        return out


class BevGridSearch:
    """Coperceive's own baseline: an exhaustive search over a small window of (dx, dy, dyaw).

    Every LiDAR point of the ego and of one other agent is put into the world with the
    received poses; points farther than ``range_m`` from their sensor and points less than
    ``min_height_m`` above the sweep's ground estimate (the 5th percentile of its heights)
    are left out. The rest mark cells of a ``cell_m`` grid in world x and y. Each candidate
    turns the agent's points about its received position by ``dyaw`` and moves them by whole
    cells; its score is the number of the agent's cells that land on an ego cell. The best
    candidate is accepted only when it beats the zero shift by ``margin`` (relative) and by
    ``min_gain_cells``; otherwise the pose is sent as received. Ties go to the smallest
    turn, then the smallest shift. LiDAR only, x, y and yaw only, the ego is never moved.
    """

    name = BEV_GRID_SEARCH
    version = "1"
    modalities: tuple[str, ...] = ("lidar",)

    def check_options(self, options: Mapping[str, str]) -> dict[str, str]:
        return _Search.parse(options).canonical()

    def repair(self, frame: RepairInput, options: Mapping[str, str]) -> RepairOutput:
        search = _Search.parse(options)
        clouds = _bev_points(frame, search)
        ego = clouds.get(frame.ego_agent_id)
        poses: dict[str, SE3] = {}
        diagnostics: dict[str, Mapping[str, DiagnosticValue]] = {}
        for agent_id in sorted(frame.poses):
            if agent_id == frame.ego_agent_id:
                continue
            points = clouds.get(agent_id)
            if points is None or ego is None:
                whose = "this agent" if points is None else "the ego"
                reason = f"{whose} sent no LiDAR points the search can use"
                diagnostics[agent_id] = {"accepted": False, "reason": reason}
                continue
            pose = frame.poses[agent_id]
            found = _search(ego, points, (pose.tx, pose.ty), search)
            diagnostics[agent_id] = found
            if found["accepted"]:
                poses[agent_id] = _corrected(
                    pose, float(found["dx_m"]), float(found["dy_m"]), float(found["dyaw_deg"])
                )
        return RepairOutput(poses, diagnostics)


def _bev_points(frame: RepairInput, search: _Search) -> dict[str, Points]:
    """World x, y of each agent's kept points (agents with none are left out)."""
    mounts = {(s.agent_id, s.sensor_id): s.body_from_sensor for s in frame.sensors}
    parts: dict[str, list[Points]] = {}
    for (agent_id, sensor_id), data in sorted(frame.points.items()):
        pose, mount = frame.poses.get(agent_id), mounts.get((agent_id, sensor_id))
        if pose is None or mount is None or len(data) % 16:
            continue
        values = array.array("f")
        values.frombytes(data)
        if sys.byteorder == "big":  # the sweep is little-endian on every host
            values.byteswap()
        local = np.asarray(values, dtype=np.float64).reshape(-1, 4)[:, :3]
        local = local[np.hypot(local[:, 0], local[:, 1]) <= search.range_m]
        world_from_sensor = pose.compose(mount)
        shift = np.array([world_from_sensor.tx, world_from_sensor.ty, world_from_sensor.tz])
        parts.setdefault(agent_id, []).append(local @ _rotation(world_from_sensor).T + shift)
    out: dict[str, Points] = {}
    for agent_id, chunks in parts.items():
        world = np.zeros((sum(chunk.shape[0] for chunk in chunks), 3), dtype=np.float64)
        start = 0
        for chunk in chunks:
            world[start : start + chunk.shape[0]] = chunk
            start += chunk.shape[0]
        if world.shape[0] == 0:
            continue
        heights = world[:, 2].copy()
        heights.sort()
        ground = float(heights[int(0.05 * (heights.shape[0] - 1))])  # 5th percentile, lower
        kept = world[world[:, 2] >= ground + search.min_height_m][:, :2]
        if kept.shape[0] > 0:
            out[agent_id] = kept
    return out


def _occupied(x: Cells, y: Cells) -> tuple[Cells, Cells]:
    """The distinct cells of ``(x, y)``, without repeats, in row order."""
    low_x, low_y = int(x.min()), int(y.min())
    grid = np.zeros((int(x.max()) - low_x + 1, int(y.max()) - low_y + 1), dtype=np.bool_)
    grid[x - low_x, y - low_y] = True
    found_x, found_y = grid.nonzero()
    return (found_x + low_x).astype(np.int64), (found_y + low_y).astype(np.int64)


def _search(
    ego: Points, agent: Points, centre: tuple[float, float], search: _Search
) -> dict[str, DiagnosticValue]:
    cell = search.cell_m
    k = int(math.floor(search.window_m / cell + 1e-9))
    n = int(math.floor(search.yaw_window_deg / search.yaw_step_deg + 1e-9))
    ego_x, ego_y = _occupied(
        np.floor(ego[:, 0] / cell).astype(np.int64), np.floor(ego[:, 1] / cell).astype(np.int64)
    )
    low_x, low_y = int(ego_x.min()) - k, int(ego_y.min()) - k
    width, height = int(ego_x.max()) - low_x + k + 1, int(ego_y.max()) - low_y + k + 1
    grid = np.zeros((width, height), dtype=np.bool_)
    grid[ego_x - low_x, ego_y - low_y] = True
    steps = np.arange(-k, k + 1)
    scores = np.zeros((2 * n + 1, 2 * k + 1, 2 * k + 1), dtype=np.int64)
    rel_x, rel_y = agent[:, 0] - centre[0], agent[:, 1] - centre[1]
    agent_cells = 0
    for i in range(2 * n + 1):
        angle = math.radians((i - n) * search.yaw_step_deg)
        c, s = math.cos(angle), math.sin(angle)
        turned_x = np.floor((c * rel_x - s * rel_y + centre[0]) / cell).astype(np.int64)
        turned_y = np.floor((s * rel_x + c * rel_y + centre[1]) / cell).astype(np.int64)
        cells_x, cells_y = _occupied(turned_x, turned_y)
        if i == n:
            agent_cells = int(cells_x.shape[0])
        ys = (cells_y - low_y)[:, None] + steps[None, :]
        y_in = (ys >= 0) & (ys < height)
        ys = np.minimum(np.maximum(ys, 0), height - 1)
        for j, step in enumerate(steps):
            xs = cells_x - low_x + step
            x_in = (xs >= 0) & (xs < width)
            safe = np.minimum(np.maximum(xs, 0), width - 1)
            hits = grid[safe[:, None], ys] & x_in[:, None] & y_in
            scores[i, j, :] = hits.sum(axis=0)
    zero = int(scores[n, k, k])
    best = int(scores.max())
    where = (scores == best).nonzero()
    candidates = list(zip(*(axis.tolist() for axis in where), strict=True))
    turn, sx, sy = min(
        ((int(a), int(b), int(c)) for a, b, c in candidates),
        key=lambda t: (abs(t[0] - n), (t[1] - k) ** 2 + (t[2] - k) ** 2, t[0], t[1], t[2]),
    )
    gain = best - zero
    accepted = gain > 0 and best >= zero * (1.0 + search.margin) and gain >= search.min_gain_cells
    return {
        "accepted": accepted,
        "score_zero": zero,
        "score_best": best,
        "dx_m": (sx - k) * cell,
        "dy_m": (sy - k) * cell,
        "dyaw_deg": (turn - n) * search.yaw_step_deg,
        "agent_cells": agent_cells,
        "ego_cells": int(ego_x.shape[0]),
    }


def _rotation(pose: SE3) -> Points:
    w, x, y, z = pose.qw, pose.qx, pose.qy, pose.qz
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _corrected(pose: SE3, dx: float, dy: float, dyaw: float) -> SE3:
    """Turn by ``dyaw`` about the agent's own position (``Rz(dyaw) @ R``), then shift."""
    turned = pose
    if dyaw != 0.0:
        turned = SE3.from_rpy_deg(0.0, 0.0, dyaw).compose(
            SE3(pose.qw, pose.qx, pose.qy, pose.qz, 0.0, 0.0, 0.0)
        )
    return turned.translation(pose.tx + dx, pose.ty + dy, pose.tz)


_BUILTIN: dict[str, Callable[[], RepairMethod]] = {BEV_GRID_SEARCH: BevGridSearch}


__all__ = [
    "BEV_GRID_SEARCH",
    "GROUP",
    "REPAIR_FILE",
    "REPAIR_FORMAT",
    "REPAIR_VERSION",
    "ActiveRepair",
    "BevGridSearch",
    "FrameRepair",
    "RepairError",
    "RepairInput",
    "RepairMethod",
    "RepairOutput",
    "RepairSelection",
    "activate",
    "clear_cache",
    "listed_repairs",
    "pose_error",
    "repair_document",
    "repair_names",
    "resolve_repair",
]
