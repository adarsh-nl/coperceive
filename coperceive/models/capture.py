# SPDX-License-Identifier: Apache-2.0
"""Feature capture, parent side (``docs/spec/feature-capture.md``).

Two things live here. The reader of the ``coperceive-features`` format: a strict check of a
frame's JSON index and the planes file it names. And the store ``model run
--capture-features`` uses: it takes each frame's two files from the child's work directory,
checks them, and moves them into ``<run>/<scene_id>/features/`` under a per-run byte budget.

The child is the user's own model code, so nothing it reports is used to build a path: the
only names accepted for a frame are the two derived here from the frame's own time, the files
must be regular files in the one folder expected, and only a valid frame is ever copied.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import numpy as np
from numpy.typing import NDArray

from coperceive.adapters.paths import confine
from coperceive.errors import CoperceiveError
from coperceive.evaluation.predictions import QUATERNION_TOLERANCE, check_scene_id

FORMAT = "coperceive-features"
INDEX_FORMAT = "coperceive-feature-index"
FORMAT_VERSION = 2  # the highest frame version read: 1 has no fusion weights
LISTING_VERSION = 1  # of a scene index and of run.json's feature_capture block
FEATURES_DIR = "features"
SCENE_INDEX = "index.json"
INDEX_SUFFIX = ".features.json"
PLANES_SUFFIX = ".features.bin"
DEFAULT_MAX_BYTES = 256 * 1024 * 1024
MAX_INDEX_BYTES = 65536
MAX_SCENE_INDEX_BYTES = 1 << 26
MAX_PLANES = 65  # of version 1: 64 agents and the fused plane
MAX_WEIGHTED_PLANES = 129  # of version 2: one more per agent
WEIGHT_SCALE = 1 / 255  # a weight plane's fixed scale: its range is 0 to 1
MEASURES = ("fused_share", "attention_share", "channel_share")
MAX_PLANE_SIDE = 4096
MAX_PLANE_CELLS = 1 << 20
TEXT_LIMIT = 300
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_POSE_KEYS = frozenset({"qw", "qx", "qy", "qz", "tx", "ty", "tz"})
_FRAME_KEYS = frozenset(
    {"format", "format_version", "scene_id", "time_us", "reduction", "dtype", "planes_file"}
    | {"planes_bytes", "planes_sha256", "model", "grid", "planes"}
)
_GRID_KEYS = frozenset(
    {"frame", "agent_id", "world_from_body", "corner_xy_m", "col_edge_xy_m", "row_edge_xy_m"}
    | {"z_range_m"}
)
_PLANE_KEYS = frozenset({"kind", "agent_id", "rows", "cols", "scale", "non_finite"})


def is_feature_name(name: str) -> bool:
    """Whether an artefact name a child reported claims to be a feature file."""
    return name.endswith((PLANES_SUFFIX, INDEX_SUFFIX))


class FeatureError(CoperceiveError):
    """A feature file does not follow the format, or is not a file the parent may take."""


@dataclass(frozen=True)
class Plane:
    kind: str  # agent | fused | weight
    agent_id: str | None
    rows: int
    cols: int
    scale: float  # value ~ scale * stored byte
    non_finite: int


@dataclass(frozen=True)
class Weights:
    """What a version 2 frame says of its fusion weights: which share its ``weight`` planes
    hold and from which module, or (``measure`` and ``layer`` ``None``) why it has none."""

    measure: str | None
    layer: str | None
    reason: str | None


@dataclass(frozen=True)
class FrameIndex:
    """A checked frame index. ``grid`` and ``model`` are its objects as written."""

    scene_id: str
    time_us: int
    planes: tuple[Plane, ...]
    planes_file: str
    planes_bytes: int
    planes_sha256: str
    grid: Mapping[str, object]
    model: Mapping[str, object]
    weights: Weights | None = None  # None: a version 1 frame


# -- the reader --------------------------------------------------------------------------------


def _obj(value: object, what: str, keys: frozenset[str]) -> dict[str, object]:
    raw = cast(dict[str, object], value) if isinstance(value, dict) else None
    if raw is None or frozenset(raw) != keys:
        raise FeatureError(f"{what} must be an object with exactly the keys {sorted(keys)}")
    return raw


def _int(value: object, what: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise FeatureError(f"{what} must be an integer from {low} to {high}")
    return value


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= TEXT_LIMIT:
        raise FeatureError(f"{what} must be a non-empty string of at most {TEXT_LIMIT}")
    return value


def _number(value: object, what: str) -> float:
    number = math.nan
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:  # a JSON integer too large for a float
            number = math.inf
    if not math.isfinite(number):
        raise FeatureError(f"{what} must be a finite number")
    return number


def _numbers(value: object, what: str, count: int) -> list[float]:
    items = cast(list[object], value) if isinstance(value, list) else []
    if len(items) != count:
        raise FeatureError(f"{what} must be a list of {count} numbers")
    return [_number(item, f"{what}[{i}]") for i, item in enumerate(items)]


def _plane(value: object, what: str, version: int) -> Plane:
    raw = _obj(value, what, _PLANE_KEYS)
    kind, agent_id = raw["kind"], raw["agent_id"]
    if kind == "agent" or (kind == "weight" and version > 1):
        agent_id = _text(agent_id, f"{what}.agent_id")
    elif kind != "fused" or agent_id is not None:
        raise FeatureError(f"{what} must be an agent plane, or a fused plane with a null agent_id")
    rows = _int(raw["rows"], f"{what}.rows", 1, MAX_PLANE_SIDE)
    cols = _int(raw["cols"], f"{what}.cols", 1, MAX_PLANE_SIDE)
    if rows * cols > MAX_PLANE_CELLS:
        raise FeatureError(f"{what} has more than {MAX_PLANE_CELLS} cells")
    scale = _number(raw["scale"], f"{what}.scale")
    if scale < 0:
        raise FeatureError(f"{what}.scale must not be negative")
    non_finite = _int(raw["non_finite"], f"{what}.non_finite", 0, rows * cols)
    if kind == "weight" and (scale != WEIGHT_SCALE or non_finite != 0):
        raise FeatureError(f"{what} must have the scale 1/255 of a weight plane, all cells finite")
    return Plane(str(kind), agent_id, rows, cols, scale, non_finite)


def _weights(value: object) -> Weights:
    raw = _obj(value, "model.weights", frozenset({"measure", "layer", "reason"}))
    measure, layer, reason = raw["measure"], raw["layer"], raw["reason"]
    if measure is None:
        if layer is not None:
            raise FeatureError("model.weights must name no layer when it has no measure")
        return Weights(None, None, _text(reason, "model.weights.reason"))
    if measure not in MEASURES or reason is not None:
        raise FeatureError("model.weights must have a measure this version knows, or a reason")
    return Weights(str(measure), _text(layer, "model.weights.layer"), None)


def _check_planes(planes: tuple[Plane, ...], weights: Weights | None) -> list[str | None]:
    """The agents of ``planes``, whose order must be: one plane per agent, the fused plane,
    then, for a frame with fusion weights, one weight plane per agent in the same order."""
    fused = next((i for i, plane in enumerate(planes) if plane.kind == "fused"), len(planes))
    agents = [plane.agent_id for plane in planes[:fused]]
    kinds = {plane.kind for plane in planes[:fused]}
    if fused == len(planes) or kinds != {"agent"} or len(set(agents)) != len(agents):
        raise FeatureError("planes must be one plane per agent, each agent once, then the fused")
    shares = planes[fused + 1 :]
    shape = (planes[fused].rows, planes[fused].cols)
    wanted = agents if weights is not None and weights.measure is not None else []
    found = [(plane.kind, plane.agent_id, (plane.rows, plane.cols)) for plane in shares]
    if found != [("weight", agent_id, shape) for agent_id in wanted]:
        raise FeatureError(
            "after the fused plane come one weight plane per agent, in the agents' order and of "
            "the fused plane's size, when the frame has fusion weights, and nothing otherwise"
        )
    return agents


def parse_frame_index(data: bytes) -> FrameIndex:
    """Check one frame's JSON index; :class:`FeatureError` names the first thing wrong."""
    if len(data) > MAX_INDEX_BYTES:
        raise FeatureError(f"a frame index is at most {MAX_INDEX_BYTES} bytes")
    try:
        loaded: object = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise FeatureError(f"the frame index is not JSON: {type(exc).__name__}") from None
    doc = _obj(loaded, "the frame index", _FRAME_KEYS)
    version = doc["format_version"]
    if doc["format"] != FORMAT or type(version) is not int or not 1 <= version <= FORMAT_VERSION:
        raise FeatureError(
            f"the frame index is not {FORMAT} version 1 or {FORMAT_VERSION}, which this "
            "coperceive reads"
        )
    if doc["reduction"] != "mean_abs" or doc["dtype"] != "uint8":
        raise FeatureError("the format has only the reduction mean_abs and the type uint8")
    time_us = _int(doc["time_us"], "time_us", 0, 2**63 - 1)
    grid = _obj(doc["grid"], "grid", _GRID_KEYS)
    if grid["frame"] != "body":
        raise FeatureError("grid.frame must be body")
    pose = _obj(grid["world_from_body"], "grid.world_from_body", _POSE_KEYS)
    placed = {key: _number(value, f"grid.world_from_body.{key}") for key, value in pose.items()}
    norm = math.sqrt(sum(placed[key] * placed[key] for key in ("qw", "qx", "qy", "qz")))
    if abs(norm - 1.0) > QUATERNION_TOLERANCE:
        raise FeatureError("grid.world_from_body must hold a unit quaternion")
    _numbers(grid["corner_xy_m"], "grid.corner_xy_m", 2)
    across = _numbers(grid["col_edge_xy_m"], "grid.col_edge_xy_m", 2)
    down = _numbers(grid["row_edge_xy_m"], "grid.row_edge_xy_m", 2)
    area = across[0] * down[1] - across[1] * down[0]
    if not math.isfinite(area) or area == 0.0:
        raise FeatureError("grid.col_edge_xy_m and grid.row_edge_xy_m must span a rectangle")
    z_min, z_max = _numbers(grid["z_range_m"], "grid.z_range_m", 2)
    if z_min > z_max:
        raise FeatureError("grid.z_range_m must be [z_min, z_max] with z_min not above z_max")
    named = ("class", "agent_layer", "fused_layer")
    more = ("weights",) if version > 1 else ()
    model = _obj(doc["model"], "model", frozenset({*named, *more}))
    for key in named:
        _text(model[key], f"model.{key}")
    weights = _weights(model["weights"]) if version > 1 else None
    listed = cast(list[object], doc["planes"]) if isinstance(doc["planes"], list) else []
    most = MAX_PLANES if version == 1 else MAX_WEIGHTED_PLANES
    if not 2 <= len(listed) <= most:
        raise FeatureError(f"planes must list 2 to {most} planes")
    planes = tuple(_plane(item, f"planes[{i}]", version) for i, item in enumerate(listed))
    agents = _check_planes(planes, weights)
    if _text(grid["agent_id"], "grid.agent_id") not in agents:
        raise FeatureError("grid.agent_id must be the agent of one of the planes")
    planes_bytes = _int(doc["planes_bytes"], "planes_bytes", 2, most * MAX_PLANE_CELLS)
    if planes_bytes != sum(plane.rows * plane.cols for plane in planes):
        raise FeatureError("planes_bytes is not the sum of rows x cols over the planes")
    digest = doc["planes_sha256"]
    if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
        raise FeatureError("planes_sha256 must be 64 lowercase hexadecimal characters")
    if doc["planes_file"] != f"{time_us}{PLANES_SUFFIX}":
        raise FeatureError(f"planes_file must be {time_us}{PLANES_SUFFIX}")
    return FrameIndex(
        scene_id=_text(doc["scene_id"], "scene_id"),
        time_us=time_us,
        planes=planes,
        planes_file=f"{time_us}{PLANES_SUFFIX}",
        planes_bytes=planes_bytes,
        planes_sha256=digest,
        grid=grid,
        model=model,
        weights=weights,
    )


@dataclass(frozen=True)
class StoredFrame:
    """One frame of a scene index: its time, the two file names and their checksums."""

    time_us: int
    index: str
    index_sha256: str
    planes: str
    planes_sha256: str
    bytes: int


_STORED_KEYS = frozenset({"time_us", "index", "index_sha256", "planes", "planes_sha256", "bytes"})


def parse_scene_index(data: bytes, scene_id: str) -> tuple[StoredFrame, ...]:
    """Check a scene's ``features/index.json`` as :meth:`FeatureStore.finish_scene` writes
    it: the format, the scene, and each frame's two names (derived from its time, never a
    path), in strictly increasing time; :class:`FeatureError` names the first thing wrong."""
    if len(data) > MAX_SCENE_INDEX_BYTES:
        raise FeatureError(f"a scene index is at most {MAX_SCENE_INDEX_BYTES} bytes")
    try:
        loaded: object = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise FeatureError(f"the scene index is not JSON: {type(exc).__name__}") from None
    keys = frozenset({"format", "format_version", "scene_id", "frames"})
    doc = _obj(loaded, "the scene index", keys)
    version = doc["format_version"]
    if doc["format"] != INDEX_FORMAT or type(version) is not int or version != LISTING_VERSION:
        raise FeatureError(f"the scene index is not {INDEX_FORMAT} version {LISTING_VERSION}")
    if doc["scene_id"] != scene_id:
        raise FeatureError("the scene index names another scene")
    listed = cast(list[object], doc["frames"]) if isinstance(doc["frames"], list) else None
    if not listed:
        raise FeatureError("the scene index must list at least one frame")
    frames: list[StoredFrame] = []
    for i, item in enumerate(listed):
        raw = _obj(item, f"frames[{i}]", _STORED_KEYS)
        time_us = _int(raw["time_us"], f"frames[{i}].time_us", 0, 2**63 - 1)
        if frames and time_us <= frames[-1].time_us:
            raise FeatureError("the scene index must list its frames in increasing time")
        names = (f"{time_us}{INDEX_SUFFIX}", f"{time_us}{PLANES_SUFFIX}")
        if (raw["index"], raw["planes"]) != names:
            raise FeatureError(f"frames[{i}] must name {names[0]} and {names[1]}")
        digests = (raw["index_sha256"], raw["planes_sha256"])
        if not all(isinstance(d, str) and _SHA256.fullmatch(d) for d in digests):
            raise FeatureError(f"frames[{i}] must give two SHA-256 digests")
        most = MAX_INDEX_BYTES + MAX_WEIGHTED_PLANES * MAX_PLANE_CELLS
        size = _int(raw["bytes"], f"frames[{i}].bytes", 2, most)
        index_sha, planes_sha = str(digests[0]), str(digests[1])
        frames.append(StoredFrame(time_us, names[0], index_sha, names[1], planes_sha, size))
    return tuple(frames)


def read_planes(index: FrameIndex, data: bytes) -> tuple[NDArray[np.uint8], ...]:
    """The planes of ``index`` from its planes file, each ``(rows, cols)``, in index order."""
    if len(data) != index.planes_bytes:
        raise FeatureError(f"the planes file has {len(data)} bytes, not {index.planes_bytes}")
    if hashlib.sha256(data).hexdigest() != index.planes_sha256:
        raise FeatureError("the planes file does not match planes_sha256")
    out: list[NDArray[np.uint8]] = []
    offset = 0
    for plane in index.planes:
        cells = plane.rows * plane.cols
        flat = np.asarray(memoryview(data)[offset : offset + cells], dtype=np.uint8)
        out.append(flat.reshape(plane.rows, plane.cols))
        offset += cells
    return tuple(out)


# -- files the parent takes from a child -------------------------------------------------------


def read_regular(directory: Path, name: str, limit: int) -> bytes:
    """The bytes of the regular file ``name`` directly inside ``directory``, at most ``limit``.

    ``directory`` must be a resolved path: a link (the file, or any folder on the way to it)
    and anything that is not a regular file is refused before it is opened, so a child
    cannot make the parent read elsewhere or wait on a pipe, and the viewer's routes serve
    nothing from outside the run folder.
    """
    try:
        direct = directory.resolve() == directory
    except RuntimeError:  # a link that leads back to itself (Python before 3.13)
        direct = False
    if not direct:
        raise FeatureError("the scene's feature folder is reached through a link")
    path = directory / name
    mode = os.lstat(path).st_mode
    if stat.S_ISLNK(mode):
        raise FeatureError(f"{name} is a link")
    if not stat.S_ISREG(mode):
        raise FeatureError(f"{name} is not a regular file")
    # Should the name be swapped after the check: no link is followed and no pipe waited on.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags | getattr(os, "O_BINARY", 0))
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            raise FeatureError(f"{name} is not a regular file")
        if status.st_size > limit:
            raise FeatureError(f"{name} has {status.st_size} bytes, over its limit of {limit}")
        data = b""
        while len(data) <= limit:
            chunk = os.read(descriptor, limit + 1 - len(data))
            if not chunk:
                break
            data += chunk
        return data
    finally:
        os.close(descriptor)


def _write_new(directory: Path, name: str, data: bytes) -> None:
    """Create ``name`` in ``directory`` whole: a new temporary file, then a rename."""
    temporary = directory / f"{name}.part"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(temporary, flags, 0o644), "wb") as handle:
        handle.write(data)
    os.replace(temporary, directory / name)


def discard_scene(run_dir: Path, scene_id: str) -> None:
    """Remove a scene's stored features: the scene is about to be run again.

    Nothing is removed through a link. A features folder that is a link loses the link
    only; a scene folder that is a link is left as it is, with all it leads to, which may be
    a folder outside the run folder or another scene's (capture never stores into it).
    """
    scene_dir = run_dir / scene_id
    if scene_dir.is_symlink():
        return
    target = scene_dir / FEATURES_DIR
    if target.is_symlink():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# What may go wrong while a child's files are checked and taken. Each ends capture with a
# reason and never the run: the files and every number in them are the child's.
_REFUSED = (CoperceiveError, OSError, RuntimeError, ValueError, ArithmeticError)


class FeatureStore:
    """The feature files of one run, and what ``run.json`` says about them.

    It starts from the scenes an earlier invocation stored (``stored``, the run's
    ``feature_capture`` block), so the byte budget and the listing cover the whole run
    folder, whichever scenes this invocation selects.
    """

    def __init__(
        self,
        run_dir: Path,
        work_dir: Path,
        model: str,
        *,
        requested: bool,
        max_bytes: int,
        stored: Mapping[str, object] | None,
    ) -> None:
        self.run_dir = run_dir
        self._source = work_dir.resolve() / "artifacts" / model / FEATURES_DIR
        self.requested = requested
        self.max_bytes = max_bytes
        # This invocation's own capture: complete until something ends it.
        self.status = "complete"
        self.reason: str | None = None
        self.budget_reached = False
        # Per frame this invocation kept, why it has no fusion weights ("" when it has them);
        # the open scene's are apart until the scene is kept.
        self._weight_reasons: list[str] = []
        self._open_reasons: list[str] = []
        self._asking = requested
        self._scenes: dict[str, dict[str, object]] = {}
        self._open: tuple[str, list[dict[str, object]]] | None = None
        earlier = stored or {}
        limit = earlier.get("max_bytes")
        if not requested and type(limit) is int:  # only keeping what is stored
            self.max_bytes = limit
        listed = earlier.get("scenes")
        scenes = cast(dict[str, object], listed) if isinstance(listed, dict) else {}
        for scene_id, entry in scenes.items():
            kept = self._still_stored(scene_id, entry)
            if kept is not None:
                self._scenes[scene_id] = kept

    # -- what is stored --------------------------------------------------------------------

    def _still_stored(self, scene_id: str, entry: object) -> dict[str, object] | None:
        """A stored scene entry when it still describes the run folder: the scene is there,
        and the scene index the entry names is the file that was recorded."""
        kept = cast(dict[str, object], entry) if isinstance(entry, dict) else {}
        frames, size = kept.get("frames"), kept.get("bytes")
        if type(frames) is not int or type(size) is not int or min(frames, size) < 0:
            return None
        if kept.get("status") not in ("complete", "partial", "unavailable"):
            return None
        try:
            scene_dir = confine(self.run_dir, check_scene_id(scene_id))
            if frames == 0:
                return kept if size == 0 and scene_dir.is_dir() else None
            data = read_regular(scene_dir / FEATURES_DIR, SCENE_INDEX, MAX_SCENE_INDEX_BYTES)
            digest = _sha256(data)
        except _REFUSED:
            return None
        return kept if digest == kept.get("index_sha256") else None

    def forget(self, scene_id: str) -> None:
        """The scene is about to be written again: its stored features and its entry go."""
        self._scenes.pop(scene_id, None)
        discard_scene(self.run_dir, scene_id)

    def _total(self, key: str) -> int:
        return sum(cast(int, entry[key]) for entry in self._scenes.values())

    @property
    def remaining(self) -> int:
        pending = sum(cast(int, frame["bytes"]) for frame in self._open[1]) if self._open else 0
        return self.max_bytes - self._total("bytes") - pending

    def _summary(self) -> tuple[str, str | None]:
        """The run's status and reason: every listed scene in order, then this invocation's
        own state (capture may have ended in a scene that is open or that failed)."""
        states = [(entry["status"], entry.get("reason")) for entry in self._scenes.values()]
        captured = any(status == "complete" for status, _ in states)
        states.append((self.status, self.reason))
        stopped = [state for state in states if state[0] != "complete"]
        if not stopped:
            return "complete", None
        nowhere = not captured and all(status == "unavailable" for status, _ in stopped)
        reason = stopped[0][1]  # the first reason stays
        status = "unavailable" if nowhere else "partial"
        return status, reason if isinstance(reason, str) else None

    def provenance(self) -> dict[str, object] | None:
        """``provenance.feature_capture``; ``None`` when there is nothing to say."""
        if not self.requested and not self._scenes:
            return None
        status, reason = self._summary()
        return {
            "format": FORMAT,
            "format_version": LISTING_VERSION,
            "status": status,
            "reason": reason,
            "max_bytes": self.max_bytes,
            "bytes": self._total("bytes"),
            "frames": self._total("frames"),
            "scenes": {scene_id: dict(entry) for scene_id, entry in self._scenes.items()},
        }

    # -- one scene -------------------------------------------------------------------------

    def request(self) -> dict[str, object] | None:
        """``configure.capture`` for the next scene, or ``None`` once capture has ended.

        ``format_version`` is the highest this reader takes: a plugin that knows it may add
        fusion weights, and one that does not writes version 1."""
        if not self._asking:
            return None
        free = max(0, self.remaining)
        return {"features": {"max_bytes": free, "format_version": FORMAT_VERSION}}

    def begin_scene(self, scene_id: str) -> None:
        """A scene of a run that asked for capture starts (also after capture has ended: the
        scene is then listed without features, with the reason)."""
        if self.requested:
            self._open = (scene_id, [])
            self._open_reasons = []

    def _end(self, status: str, reason: str) -> None:
        self._asking = False
        if self.status == "complete":
            self.status, self.reason = status, reason

    def child_state(self, value: Mapping[str, object] | None, *, configured: bool) -> None:
        """Take the child's ``capture`` answer from ``configured`` or from a ``result``."""
        if not self._asking:
            return
        features = value.get("features") if value is not None else None
        if not isinstance(features, dict):
            if configured:
                self._end("unavailable", "the plugin does not support feature capture")
            return
        answer = cast(dict[str, object], features)
        state, reason = answer.get("state"), answer.get("reason")
        text = " ".join(reason.split())[:TEXT_LIMIT] if isinstance(reason, str) else ""
        if state == "unavailable":
            self._end("unavailable", text or "the plugin gave no reason")
        elif state == "budget":
            self.budget_reached = True
            self._end("partial", f"byte budget reached: {text}")
        elif state != "on":
            self._end("partial", f"capture stopped: {text or 'the plugin gave no reason'}")

    def accept(self, time_us: int, artifacts: Sequence[str]) -> None:
        """Move this frame's two files into the run folder, or end capture with the reason."""
        wanted = [f"{time_us}{PLANES_SUFFIX}", f"{time_us}{INDEX_SUFFIX}"]
        named = [name for name in artifacts if is_feature_name(name)]
        if not self._asking or self._open is None or not named:
            return
        scene_id, frames = self._open
        if sorted(named) != sorted(wanted):
            # The names are the child's: counted, never quoted (the reason goes into run.json).
            self._end(
                "partial",
                f"capture stopped: the plugin reported {len(named)} feature file name(s) that "
                "are not the two of this frame",
            )
            return
        try:
            source = self._source / scene_id
            index_bytes = read_regular(source, wanted[1], MAX_INDEX_BYTES)
            index = parse_frame_index(index_bytes)
            if index.scene_id != scene_id or index.time_us != time_us:
                raise FeatureError("the frame index names another scene or time")
            planes_bytes = read_regular(source, wanted[0], index.planes_bytes)
            read_planes(index, planes_bytes)
            needed = len(index_bytes) + len(planes_bytes)
            if needed > self.remaining:
                self.budget_reached = True
                self._end("partial", f"byte budget reached: a frame of {needed} bytes did not fit")
                return
            if (self.run_dir / scene_id).is_symlink():
                raise FeatureError("the scene's folder in the run folder is a link")
            target = confine(self.run_dir, f"{scene_id}/{FEATURES_DIR}")
            target.mkdir(parents=True, exist_ok=True)
            _write_new(target, wanted[0], planes_bytes)
            _write_new(target, wanted[1], index_bytes)
        except _REFUSED as exc:
            # A format error says what is wrong in the parent's own words; any other error
            # is named, not quoted, so no path or child text reaches run.json.
            why = str(exc) if isinstance(exc, FeatureError) else type(exc).__name__
            self._end("partial", f"capture stopped: a frame's files were refused ({why})")
            return
        if index.weights is not None:
            self._open_reasons.append(index.weights.reason or "")
        frames.append(
            {
                "time_us": time_us,
                "index": wanted[1],
                "index_sha256": _sha256(index_bytes),
                "planes": wanted[0],
                "planes_sha256": index.planes_sha256,
                "bytes": needed,
            }
        )

    def finish_scene(self) -> None:
        """The scene is complete: write its index and list it, with or without features."""
        if self._open is None:
            return
        scene_id, frames = self._open
        entry: dict[str, object] = {"index": None, "index_bytes": 0, "index_sha256": None}
        if frames:
            body = {
                "format": INDEX_FORMAT,
                "format_version": LISTING_VERSION,
                "scene_id": scene_id,
                "frames": frames,
            }
            data = (json.dumps(body, indent=1) + "\n").encode("utf-8")
            try:
                _write_new(self.run_dir / scene_id / FEATURES_DIR, SCENE_INDEX, data)
            except OSError as exc:
                why = type(exc).__name__
                self._end("partial", f"capture stopped: the scene index was not written ({why})")
                frames = []
            else:
                name = f"{scene_id}/{FEATURES_DIR}/{SCENE_INDEX}"
                entry = {"index": name, "index_bytes": len(data), "index_sha256": _sha256(data)}
        if frames:
            self._clear_source(scene_id)
            self._open = None
            self._weight_reasons += self._open_reasons
        else:
            self.abandon_scene()
        entry["frames"] = len(frames)
        entry["bytes"] = sum(cast(int, frame["bytes"]) for frame in frames)
        # Complete when capture ran through the whole scene, else why it has not all frames.
        entry["status"] = "complete" if self._asking else self.status
        entry["reason"] = None if self._asking else self.reason
        self._scenes[scene_id] = entry

    def abandon_scene(self) -> None:
        """The open scene keeps no features (it did not complete, or none was stored): what
        was moved for it goes, and its bytes are free again."""
        if self._open is not None:
            scene_id, self._open = self._open[0], None
            self._clear_source(scene_id)
            try:
                discard_scene(self.run_dir, scene_id)
                (self.run_dir / scene_id).rmdir()  # only when nothing else is in it
            except OSError:
                pass

    def describe_weights(self) -> str | None:
        """One line for the command's output when frames this invocation kept have no fusion
        weights: that there are none, or for how many frames they are missing."""
        reasons = [reason for reason in self._weight_reasons if reason]
        if not reasons:
            return None
        # The child's words, for one printed line: no line break, no control character.
        why = "".join(c for c in " ".join(reasons[0].split()) if c.isprintable())
        if len(reasons) == len(self._weight_reasons):
            return f"fusion weights not available: {why}"
        counted = f"{len(reasons)} of {len(self._weight_reasons)} frames"
        return f"fusion weights missing for {counted}; reason at the first of them: {why}"

    def _clear_source(self, scene_id: str) -> None:
        """Remove what the child left for this scene, and the folders that are now empty, so
        the result cache copies no feature file. A link the child put there is removed, never
        followed."""
        source = self._source / scene_id
        try:
            if source.is_symlink():
                source.unlink()
            else:
                shutil.rmtree(source, ignore_errors=True)
            for directory in (self._source, self._source.parent, self._source.parent.parent):
                directory.rmdir()
        except OSError:
            pass  # a folder that still has content stays


def describe(
    block: Mapping[str, object], *, budget_reached: bool = False, only_skipped: bool = False
) -> str:
    """One line for the command's output about a run's ``feature_capture`` block.
    ``only_skipped``: every selected scene already had its boxes, so none ran."""
    status, reason = block.get("status"), block.get("reason")
    if status == "unavailable":
        return f"feature capture not available for this model: {reason}"
    if not block.get("scenes"):
        none = "feature capture: no scene was captured, because"
        if only_skipped:
            return f"{none} every selected scene already had its boxes; run them again with --force"
        return f"{none} no scene ran to its end" + (f" ({reason})" if reason else "")
    kept = f"{block.get('frames')} frames, {block.get('bytes')} bytes"
    if status == "complete":
        return f"feature capture complete: {kept}"
    advice = ""
    if budget_reached:  # the scenes that ran are complete now: only --force runs them again
        advice = " To keep more, raise --capture-max-bytes and run the scenes again with --force."
    return f"feature capture partial: {kept} kept; {reason}.{advice}"
