# SPDX-License-Identifier: Apache-2.0
"""The scene index: per-scene and per-sample facts for the scene query language.

One JSON file (``coperceive-scene-index`` version 1, ``docs/spec/scene-index.schema.json``)
beside the scene folders, by default ``ROOT/.coperceive-index/scenes.json``, never inside
a scene folder. It is built from each prepared scene's ``manifest.json``, ``COMPLETE.json``
and pose, box and object tables; points are never opened. A fact the scene does not
record is left out, never guessed.

Cost per scene: one pass over its pose rows and one over its box rows, plus the pairs of
agents at each sample, so time grows with ``poses + boxes``. A scene whose digest is
unchanged is not read again, and nothing is read when the file could not be written.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import statistics
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast

from coperceive.errors import CoperceiveError
from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.se3 import SE3
from coperceive.seen_by import adapter_name, seen_by_for_scene

FORMAT = "coperceive-scene-index"
FORMAT_VERSION = 1
INDEX_DIR = ".coperceive-index"
INDEX_FILE = "scenes.json"
MANIFEST = "manifest.json"
COMPLETE = "COMPLETE.json"
# Part of every scene digest. Raise it when the builder computes a fact differently, so
# that every scene is indexed again.
_BUILDER = "coperceive-scene-index-builder-1"
_TABLES = ("poses.parquet", "annotations.parquet", "objects.parquet")
_OPTIONAL_TEXT = ("dataset", "town", "weather", "time_of_day")
_REBUILD = "Build it again with `coperceive scenes index ROOT --rebuild`."

Stats = Mapping[str, float] | None


class SceneIndexError(CoperceiveError):
    """The index, or the folder it describes, cannot be used. The message says what to do."""


class IndexNotWritable(SceneIndexError):
    """The index file cannot be written. ``reason`` is the system's own words, for a caller
    whose advice is not the command's ``--index``."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class Facts:
    """Counts and distances of one sample, or of a whole scene.

    A statistic with nothing to measure, or that the dataset does not record, is ``None``.
    """

    agents: int
    agent_types: Mapping[str, int]
    boxes: int
    classes: Mapping[str, int]
    range_m: Stats = None  # min, median, max
    agent_distance_m: Stats = None  # min, max
    seen_by: Stats = None  # one, many
    visibility: Stats = None  # min


@dataclass(frozen=True)
class SampleFacts:
    time_us: int
    facts: Facts


@dataclass(frozen=True)
class SceneFacts:
    """One indexed scene. ``path`` is relative to the indexed folder and uses ``/``."""

    path: str
    source_digest: str
    scene_id: str
    duration_s: float
    facts: Facts
    samples: tuple[SampleFacts, ...]
    dataset: str | None = None
    town: str | None = None
    weather: str | None = None
    time_of_day: str | None = None


@dataclass(frozen=True)
class BuildReport:
    """What one ``build_index`` call did. Scene paths are relative to the indexed folder."""

    index_path: Path
    indexed: tuple[str, ...]
    reused: tuple[str, ...]
    removed: tuple[str, ...]
    failed: tuple[tuple[str, str], ...]
    written: bool
    size_bytes: int

    def to_json(self) -> dict[str, object]:
        return {**asdict(self), "index_path": str(self.index_path)}


def default_index_path(root: Path) -> Path:
    return root / INDEX_DIR / INDEX_FILE


def scene_folders(root: Path) -> list[tuple[str, Path]]:
    """``(relative path, folder)`` of every scene under ``root``, in path order.

    A scene is ``root`` itself or a folder directly in it with ``manifest.json`` (what the
    viewer lists), or a folder one level below with ``manifest.json`` and ``COMPLETE.json``
    (the library's ``<dataset>/<scene>`` layout; a shared map folder has no such marker).
    Hidden names and ``.partial`` imports are skipped, as the viewer and library skip them,
    and so is a folder below ``root`` that this user may not list (the library's rule).
    """
    try:
        if not root.is_dir():
            raise SceneIndexError(
                f"{root} is not a folder. Pass the folder that holds your scene folders."
            )
        if (root / MANIFEST).is_file():
            return [(".", root)]
        children = _subfolders(root)
    except OSError as exc:
        raise SceneIndexError(
            f"The folder {root} cannot be read ({exc}). Check that you may list it, or "
            "pass another folder."
        ) from exc
    found: list[tuple[str, Path]] = []
    for child in children:
        if _has(child, MANIFEST):
            found.append((child.name, child))
            continue
        try:
            nested = _subfolders(child)
        except OSError:
            continue
        for inner in nested:
            if _has(inner, MANIFEST, COMPLETE):
                found.append((f"{child.name}/{inner.name}", inner))
    return sorted(found)


def source_digest(folder: Path) -> str:
    """Digest of what a scene's index entry was computed from.

    SHA-256 over the builder revision, the bytes of ``manifest.json`` and
    ``COMPLETE.json``, and the size and modification time of the three tables. A file
    that is missing or cannot be read counts as absent, so this never raises.
    """
    digest = hashlib.sha256(_BUILDER.encode())
    for name in (MANIFEST, COMPLETE):
        digest.update(f"\0{name}\0".encode())
        try:
            digest.update((folder / name).read_bytes())
        except OSError:
            digest.update(b"absent")
    for name in _TABLES:
        try:
            stat = (folder / name).stat()
            state = f"{stat.st_size}:{stat.st_mtime_ns}"
        except OSError:
            state = "absent"
        digest.update(f"\0{name}\0{state}".encode())
    return digest.hexdigest()


def build_index(
    root: Path,
    index_path: Path | None = None,
    *,
    rebuild: bool = False,
    budget_s: float | None = None,
) -> BuildReport:
    """Build or update the index of ``root``. Unchanged scenes are kept as they are.

    A scene that cannot be read is reported in ``failed`` and left out; the others are
    still written. The file is replaced in one step, and not touched when nothing changed.
    Before any scene is read the file is proved writable, so that is never found out late.

    With ``budget_s`` the call is one step of a build: once that many seconds have passed
    and at least one scene has been indexed, the scenes not read yet are left as the index
    has them (a changed scene keeps its earlier entry, a new one stays out) and the file is
    written. ``check_index`` still lists them, and the next call reads them.

    The budget limits the reading of scenes only, and only after the first scene has been
    indexed, so that every step makes progress. Listing the folders and comparing every
    scene with the index come on top in each call. A scene that cannot be read is never in
    the index, so every call tries it again, and the ones that sort before the first
    readable scene are tried whatever the time.
    """
    folders = scene_folders(root)
    if not folders:
        raise SceneIndexError(
            f"No scene folders in {root}. A scene folder contains manifest.json; pass the "
            "folder that holds the scene folders (they may also sit one folder below it)."
        )
    target = default_index_path(root) if index_path is None else index_path
    listed = {folder.resolve() for _path, folder in folders}
    for parent in target.resolve().parents:
        # Above the scenes, manifest.json alone is not a scene (web projects have a file of
        # that name too). A folder this build itself lists as a scene always counts.
        if parent in listed or (
            _has(parent, MANIFEST) and any(_has(parent, name) for name in (COMPLETE, *_TABLES))
        ):
            raise SceneIndexError(
                f"The index file {target} would be inside the scene folder {parent}. Pass "
                "the folder that holds your scene folders, or --index with a path outside "
                "every scene folder."
            )
    old: dict[str, SceneFacts] = {}
    if not rebuild and _has(target.parent, target.name):
        try:
            old = {scene.path: scene for scene in load_index(target)}
        except SceneIndexError:
            old = {}  # unreadable, or another format version: index every scene again
    scenes: list[SceneFacts] = []
    indexed: list[str] = []
    reused: list[str] = []
    failed: list[tuple[str, str]] = []
    to_read: list[tuple[str, Path, str]] = []
    for path, folder in folders:
        digest = source_digest(folder)
        known = old.get(path)
        if known is not None and known.source_digest == digest:
            scenes.append(known)
            reused.append(path)
        else:
            to_read.append((path, folder, digest))
    removed = sorted(set(old) - {path for path, _folder in folders})
    if to_read or removed:
        _replace(target, None)
    deadline = None if budget_s is None else time.monotonic() + budget_s
    for path, folder, digest in to_read:
        if deadline is not None and indexed and time.monotonic() >= deadline:
            if path in old:
                scenes.append(old[path])
            continue
        try:
            scenes.append(index_scene(folder, path, digest))
            indexed.append(path)
        except Exception as exc:  # one unreadable scene must not stop the others
            failed.append((path, f"{type(exc).__name__}: {exc}"))
    data = dump_index(scenes).encode("utf-8")
    return BuildReport(
        index_path=target,
        indexed=tuple(indexed),
        reused=tuple(reused),
        removed=tuple(removed),
        failed=tuple(failed),
        written=_write_if_changed(target, data),
        size_bytes=len(data),
    )


def check_index(
    root: Path,
    scenes: Sequence[SceneFacts],
    folders: Sequence[tuple[str, Path]] | None = None,
) -> dict[str, list[str]]:
    """Scene paths that changed since they were indexed, are gone, or are new. A scene that
    could not be indexed is not in the index, so it is listed as new. ``folders`` is the
    result of ``scene_folders(root)`` when the caller has it already."""
    known = {scene.path: scene.source_digest for scene in scenes}
    listed = scene_folders(root) if folders is None else folders
    current = {path: source_digest(folder) for path, folder in listed}
    return {
        "changed": sorted(p for p in known if p in current and current[p] != known[p]),
        "new": sorted(set(current) - set(known)),
        "removed": sorted(set(known) - set(current)),
    }


def index_scene(folder: Path, path: str, digest: str) -> SceneFacts:
    """Read one prepared scene, without its points, and compute its facts."""
    from coperceive.store import read_scene  # pyarrow: only when a scene is indexed

    scene = read_scene(folder, points=False)
    adapter = adapter_name(folder)
    recorded = bool(seen_by_for_scene(scene, adapter)["available"])
    types = {agent.agent_id: agent.agent_type.value for agent in scene.agents}
    poses = {
        agent.agent_id: {pose.time_us: pose.world_from_body for pose in agent.poses}
        for agent in scene.agents
    }
    by_time: dict[int, list[Annotation]] = {}
    for ann in scene.annotations:
        by_time.setdefault(ann.time_us, []).append(ann)
    times = sorted({time_us for table in poses.values() for time_us in table})
    samples: list[SampleFacts] = []
    all_boxes: list[Annotation] = []
    all_ranges: list[float] = []
    all_gaps: list[float] = []
    observers: dict[str, int] = {}
    for time_us in times:
        # An agent is at a sample when it has a pose at exactly this time: the rule the viewer
        # draws by, and the answer of query_agents(..., TimeMode.EXACT, tolerance_us=0).
        present = [agent_id for agent_id, table in poses.items() if time_us in table]
        spots = [poses[agent_id][time_us] for agent_id in present]
        gaps = [
            math.hypot(a.tx - b.tx, a.ty - b.ty)
            for i, a in enumerate(spots)
            for b in spots[i + 1 :]
        ]
        boxes = by_time.get(time_us, [])
        ranges = _ranges(boxes, poses)
        seen = _observers(boxes) if recorded else None
        if seen is not None:
            for track_id, count in seen.items():
                observers[track_id] = max(observers.get(track_id, 0), count)
        all_boxes.extend(boxes)
        all_ranges.extend(ranges)
        all_gaps.extend(gaps)
        kinds = [types[agent_id] for agent_id in present]
        samples.append(SampleFacts(time_us, _facts(kinds, boxes, ranges, gaps, seen)))
    map_name = _agreed(scene, "map_name")
    whole = observers if recorded else None
    return SceneFacts(
        path=path,
        source_digest=digest,
        scene_id=scene.scene_id,
        duration_s=(times[-1] - times[0]) / 1e6 if times else 0.0,
        # Every scene-level fact is over the samples: a box at a time where no agent has a
        # pose is in no sample, so it is not counted here either.
        facts=_facts(types.values(), all_boxes, all_ranges, all_gaps, whole),
        samples=tuple(samples),
        dataset=adapter,
        town=None if map_name is None else map_name.rsplit("/", 1)[-1] or None,
        weather=_agreed(scene, "weather"),
        time_of_day=_agreed(scene, "time_of_day"),
    )


def dump_index(scenes: Sequence[SceneFacts]) -> str:
    """The index document as text: sorted keys and scenes, so equal facts give equal bytes."""
    ordered = sorted(scenes, key=lambda scene: scene.path)
    document = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "scenes": [_without_none(asdict(scene)) for scene in ordered],
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"


def load_index(path: Path) -> tuple[SceneFacts, ...]:
    """Read and check an index file."""
    try:
        document: object = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SceneIndexError(
            f"There is no scene index at {path}. Build it with `coperceive scenes index ROOT`."
        ) from None
    except (OSError, ValueError, RecursionError) as exc:  # nested too deeply to be an index
        raise SceneIndexError(
            f"The scene index {path} could not be read ({exc}). {_REBUILD}"
        ) from exc
    return parse_index(document)


def parse_index(document: object) -> tuple[SceneFacts, ...]:
    """The scenes of a loaded index document. Anything malformed is a SceneIndexError."""
    raw: Any = document
    try:
        if raw["format"] != FORMAT:
            raise ValueError(f"format is not {FORMAT!r}")
        if _typed(raw["format_version"], int) != FORMAT_VERSION:
            found = raw["format_version"]
            raise ValueError(f"format version {found}; this build reads {FORMAT_VERSION}")
        scenes = tuple(_scene_from(item) for item in raw["scenes"])
        if len({scene.path for scene in scenes}) != len(scenes):
            raise ValueError("two scenes have the same path")
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
        raise SceneIndexError(
            f"The scene index is not valid ({type(exc).__name__}: {exc}). {_REBUILD}"
        ) from exc
    return scenes


def _hidden(name: str) -> bool:
    return name.startswith(".") or name.endswith(".partial")


def _has(folder: Path, *names: str) -> bool:
    """True when ``folder`` holds every named file. A folder nobody may look into holds none."""
    try:
        return all((folder / name).is_file() for name in names)
    except OSError:
        return False


def _subfolders(folder: Path) -> list[Path]:
    return [child for child in folder.iterdir() if not _hidden(child.name) and child.is_dir()]


def _replace(target: Path, data: bytes | None) -> None:
    """Put ``data`` in ``target`` in one step. With None, only prove that this would work."""
    scratch = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        if target.is_dir():
            raise IsADirectoryError("it is a folder, not a file")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            scratch.write_bytes(data or b"")
            if data is not None:
                os.replace(scratch, target)
        finally:
            scratch.unlink(missing_ok=True)
    except OSError as exc:
        raise IndexNotWritable(
            f"The index file {target} cannot be written ({exc}). Pass --index PATH with "
            "a file in a folder you can write to.",
            str(exc),
        ) from exc


def _write_if_changed(target: Path, data: bytes) -> bool:
    try:
        if target.read_bytes() == data:
            return False
    except OSError:
        pass
    _replace(target, data)
    return True


def _agreed(scene: Scene, key: str) -> str | None:
    """A platform value that every agent stating it agrees on, else None."""
    values = {value for agent in scene.agents for name, value in agent.platform if name == key}
    values.discard("")
    return next(iter(values)) if len(values) == 1 else None


def _ranges(boxes: Sequence[Annotation], poses: Mapping[str, Mapping[int, SE3]]) -> list[float]:
    """Horizontal distance from each box to the agent that recorded it. A box whose agent
    has no pose at the box's time has none."""
    found: list[float] = []
    for ann in boxes:
        pose = poses[ann.agent_id].get(ann.time_us)
        if pose is not None:
            x, y, _z = ann.center if ann.frame is BoxFrame.WORLD else pose.apply(ann.center)
            found.append(math.hypot(x - pose.tx, y - pose.ty))
    return found


def _observers(boxes: Sequence[Annotation]) -> dict[str, int]:
    """Track id to the number of agents whose own list has it, among ``boxes``."""
    agents: dict[str, set[str]] = {}
    for ann in boxes:
        if ann.track_id is not None:
            agents.setdefault(ann.track_id, set()).add(ann.agent_id)
    return {track_id: len(found) for track_id, found in agents.items()}


def _spread(values: Sequence[float], *, median: bool) -> Stats:
    if not values:
        return None
    out = {"min": round(min(values), 3), "max": round(max(values), 3)}
    if median:
        out["median"] = round(statistics.median(values), 3)
    return out


def _facts(
    agent_types: Iterable[str],
    boxes: Sequence[Annotation],
    ranges: Sequence[float],
    gaps: Sequence[float],
    seen: Mapping[str, int] | None,
) -> Facts:
    kinds = dict(Counter(agent_types))
    visible = [ann.visibility for ann in boxes if ann.visibility is not None]
    seen_by: Stats = None
    if seen is not None:
        many = sum(1 for count in seen.values() if count > 1)
        seen_by = {"one": len(seen) - many, "many": many}
    return Facts(
        agents=sum(kinds.values()),
        agent_types=kinds,
        boxes=len(boxes),
        classes=dict(Counter(ann.category for ann in boxes)),
        range_m=_spread(ranges, median=True),
        agent_distance_m=_spread(gaps, median=False),
        seen_by=seen_by,
        visibility={"min": min(visible)} if visible else None,
    )


def _without_none(value: object) -> object:
    """``value`` with every ``None`` entry of every nested dict left out."""
    if isinstance(value, dict):
        table = cast(dict[str, object], value)
        return {key: _without_none(item) for key, item in table.items() if item is not None}
    if isinstance(value, (list, tuple)):
        return [_without_none(item) for item in cast(Sequence[object], value)]
    return value


def _typed(value: object, *kinds: type[object]) -> Any:
    if type(value) not in kinds:
        raise TypeError(f"expected {kinds[0].__name__}, found {value!r}")
    # json reads NaN and Infinity, and an integer too large for a float raises OverflowError.
    if isinstance(value, (int, float)) and not math.isfinite(float(value)):
        raise ValueError(f"{value!r} is not a finite number")
    return value


def _facts_from(raw: Any) -> Facts:
    def stats(key: str) -> Stats:
        if key not in raw:
            return None
        return {_typed(part, str): _typed(value, int, float) for part, value in raw[key].items()}

    def counts(key: str) -> dict[str, int]:
        return {_typed(name, str): _typed(count, int) for name, count in raw[key].items()}

    return Facts(
        agents=_typed(raw["agents"], int),
        agent_types=counts("agent_types"),
        boxes=_typed(raw["boxes"], int),
        classes=counts("classes"),
        range_m=stats("range_m"),
        agent_distance_m=stats("agent_distance_m"),
        seen_by=stats("seen_by"),
        visibility=stats("visibility"),
    )


def _scene_from(raw: Any) -> SceneFacts:
    return SceneFacts(
        path=_typed(raw["path"], str),
        source_digest=_typed(raw["source_digest"], str),
        scene_id=_typed(raw["scene_id"], str),
        duration_s=_typed(raw["duration_s"], int, float),
        facts=_facts_from(raw["facts"]),
        samples=tuple(
            SampleFacts(_typed(row["time_us"], int), _facts_from(row["facts"]))
            for row in raw["samples"]
        ),
        **{key: _typed(raw[key], str) for key in _OPTIONAL_TEXT if key in raw},
    )
