# SPDX-License-Identifier: Apache-2.0
"""The one ingest driver every adapter shares.

Scenes run in parallel. A scene is skipped when ``COMPLETE.json`` matches its
sample list and records the digest of the adapter manifest in use; a scene prepared
under another manifest is built again, and the old scene stays until the new one is
complete. A partial directory is removed and rebuilt, unless it already has a matching
marker, in which case it is renamed into place. One scene's failure leaves the scenes
that finished. ``COMPLETE.json`` is not part of schema 1.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol, cast

from coperceive.adapters.build import CheckReport, SceneRef
from coperceive.adapters.prefetch import current_stats
from coperceive.adapters.scene_paths import (
    ScenePathError,
    remove_set_aside,
    replace_scene,
    restore_set_aside,
    safe_scene_id,
    scene_path,
)
from coperceive.adapters.spec import builtin_manifest_names, builtin_manifest_path
from coperceive.errors import CoperceiveError
from coperceive.model import SCHEMA_VERSION, Scene

COMPLETE = "COMPLETE.json"
# The key of COMPLETE.json that records the digest of the adapter manifest used.
MANIFEST_SHA256 = "manifest_sha256"
# Built-in adapters that keep the LiDAR intensity since v0.2.0 and stored 0 before.
INTENSITY_SINCE_0_2_0 = ("opv2v", "v2v4real", "v2xset")


class Adapter(Protocol):
    """What the driver needs from an adapter. ``ManifestAdapter`` is one."""

    name: str

    def scenes(self, raw_root: Path, params: Mapping[str, str]) -> Sequence[SceneRef]: ...

    def load(self, raw_root: Path, ref: SceneRef) -> Scene: ...

    def check(
        self,
        raw_root: Path,
        params: Mapping[str, str],
        *,
        scene_ids: Sequence[str] | None = None,
    ) -> CheckReport: ...


class IngestError(CoperceiveError):
    """One or more scenes failed. Successful scenes stay on disk."""

    def __init__(self, report: IngestReport) -> None:
        self.report = report
        super().__init__("\n".join(report.errors))


@dataclass(frozen=True)
class IngestReport:
    written: tuple[str, ...]
    skipped: tuple[str, ...]
    resumed: tuple[str, ...]
    errors: tuple[str, ...]
    sample_counts: tuple[tuple[str, int], ...]
    variant_counts: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class _Job:
    adapter: Adapter
    raw_root: str
    out: str
    ref: SceneRef
    provenance: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _Result:
    scene_id: str
    status: str
    samples: int
    variants: tuple[tuple[int, int], ...]


def default_workers() -> int:
    count = os.cpu_count() or 1
    return max(1, min(8, count))


def ingest(
    adapter: Adapter,
    raw_root: Path,
    out: Path,
    *,
    params: Mapping[str, str],
    workers: int | None = None,
    scene_ids: Sequence[str] | None = None,
    platform: Mapping[str, Mapping[str, str]] | None = None,
) -> IngestReport:
    """Write one schema 1 directory per scene under ``out``.

    ``platform`` adds per-scene platform values that are not in the data (a town name
    from ``coperceive maps identify``); the table's values win over the manifest's.
    """
    refs = list(adapter.scenes(raw_root, params))
    unsafe: list[str] = []
    for ref in refs:
        try:
            safe_scene_id(ref.scene_id)
        except ScenePathError as exc:
            unsafe.append(f"{ref.scene_id!r}: {exc}")
    if unsafe:
        raise IngestError(IngestReport((), (), (), tuple(unsafe), (), ()))
    if platform:
        refs = [_with_platform(ref, platform.get(ref.scene_id, {})) for ref in refs]
    if scene_ids is not None:
        known = {ref.scene_id for ref in refs}
        missing = [s for s in scene_ids if s not in known]
        if missing:
            raise IngestError(
                IngestReport(
                    (),
                    (),
                    (),
                    tuple(f"{s}: not a scene of {adapter.name}" for s in missing),
                    (),
                    (),
                )
            )
        wanted = set(scene_ids)
        refs = [ref for ref in refs if ref.scene_id in wanted]
    provenance = _provenance(adapter)
    jobs = [_Job(adapter, str(raw_root), str(out), ref, provenance) for ref in refs]
    pool = workers if workers is not None else default_workers()
    if pool < 1:
        raise ValueError("workers must be >= 1")
    results: list[_Result] = []
    errors: list[str] = []
    if pool == 1 or len(jobs) <= 1:
        for job in jobs:
            _collect(job, results, errors)
    else:
        with ProcessPoolExecutor(max_workers=pool) as executor:
            futures = {executor.submit(ingest_one, job): job for job in jobs}
            for future in as_completed(futures):
                _collect_future(futures[future], future, results, errors)
    report = _report(results, errors)
    if errors:
        raise IngestError(report)
    return report


def _with_platform(ref: SceneRef, extra: Mapping[str, str]) -> SceneRef:
    if not extra:
        return ref
    merged = {**dict(ref.platform), **{k: str(v) for k, v in extra.items()}}
    return replace(ref, platform=tuple(sorted(merged.items())))


def read_platform_table(path: Path) -> dict[str, dict[str, str]]:
    """``scene_id -> {key: value}`` from a YAML mapping; keys starting with ``_`` are notes."""
    import yaml

    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: platform table must be a mapping of scene ids")
    out: dict[str, dict[str, str]] = {}
    for scene_id, values in cast(dict[object, object], payload).items():
        if values is None:
            out[str(scene_id)] = {}
            continue
        if not isinstance(values, dict):
            raise ValueError(f"{path}: {scene_id}: expected a mapping of platform values")
        out[str(scene_id)] = {
            str(k): str(v)
            for k, v in cast(dict[object, object], values).items()
            if not str(k).startswith("_") and v is not None
        }
    return out


def ingest_one(job: _Job) -> _Result:
    """Ingest a single scene. Safe to run in a worker process."""
    raw_root = Path(job.raw_root)
    out = Path(job.out)
    final = scene_path(out, job.ref.scene_id)
    partial_root = out / ".partial"
    if partial_root.is_symlink():
        raise ScenePathError(f"unsafe scene path: {partial_root} is a symlink")
    partial = scene_path(partial_root, job.ref.scene_id)
    restore_set_aside(out, job.ref.scene_id)
    expected = _expected(job.ref)
    current = dict(job.provenance).get(MANIFEST_SHA256)
    if _is_complete(final, expected) and not manifest_changed(final, current):
        remove_set_aside(out, job.ref.scene_id)  # a kill while it was removed leaves it
        return _Result(job.ref.scene_id, "skipped", len(job.ref.samples), _stored_variants(final))
    if _is_complete(partial, expected) and not manifest_changed(partial, current):
        replace_scene(partial, out, job.ref.scene_id)
        return _Result(job.ref.scene_id, "resumed", len(job.ref.samples), _stored_variants(final))
    if partial.exists():
        if partial.is_symlink():
            raise ScenePathError(f"unsafe scene path: {partial} is a symlink")
        shutil.rmtree(partial)
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.mkdir()
    from coperceive.store import write_scene  # pyarrow: only when a scene is written

    try:
        stats = current_stats()
        started = time.perf_counter()
        variants = _variants(job.adapter, raw_root, job.ref)
        scene = job.adapter.load(raw_root, job.ref)
        loaded = time.perf_counter()
        write_scene(scene, partial)
        if stats is not None:
            stats.build_s += loaded - started
            stats.write_s += time.perf_counter() - loaded
        marker = dict(expected)
        if variants:
            marker["label_field_counts"] = {str(w): c for w, c in variants}
        marker.update(dict(job.provenance))
        (partial / COMPLETE).write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
        replace_scene(partial, out, job.ref.scene_id)
    except Exception:
        if not partial.is_symlink():
            shutil.rmtree(partial, ignore_errors=True)
        raise
    return _Result(job.ref.scene_id, "wrote", len(job.ref.samples), variants)


def format_report(report: IngestReport) -> str:
    lines = [
        f"wrote={len(report.written)} skipped={len(report.skipped)} resumed={len(report.resumed)}",
    ]
    histogram: dict[int, int] = {}
    for _scene_id, count in report.sample_counts:
        histogram[count] = histogram.get(count, 0) + 1
    for count in sorted(histogram):
        lines.append(f"frames {count}: {histogram[count]} scenes")
    if report.variant_counts:
        rendered = ", ".join(f"{width}:{total}" for width, total in report.variant_counts)
        lines.append(f"label_fields {rendered}")
    for scene_id, count in report.sample_counts:
        lines.append(f"{count}\t{scene_id}")
    for error in report.errors:
        lines.append(f"error\t{error}")
    return "\n".join(lines)


def recorded_manifest_sha256(directory: Path) -> str | None:
    """The ``manifest_sha256`` a prepared scene's ``COMPLETE.json`` records, if any."""
    return _recorded(directory, MANIFEST_SHA256)


def _recorded(directory: Path, key: str) -> str | None:
    """The text a prepared scene's ``COMPLETE.json`` records under ``key``, if any."""
    try:
        payload = json.loads((directory / COMPLETE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    value = cast(dict[str, object], payload).get(key)
    return value if isinstance(value, str) else None


def outdated_scenes(directories: Iterable[Path]) -> dict[str, list[str]]:
    """The scenes prepared with another manifest than the built-in adapter they name has
    now, by adapter. A scene of another adapter, or one that records no digest, is left out."""
    current = {
        name: hashlib.sha256(builtin_manifest_path(name).read_bytes()).hexdigest()
        for name in builtin_manifest_names()
    }
    out: dict[str, list[str]] = {}
    for directory in directories:
        name = _recorded(directory, "adapter")
        if name is not None and name in current and manifest_changed(directory, current[name]):
            out.setdefault(name, []).append(directory.name)
    return out


def outdated_warnings(directories: Iterable[Path]) -> list[str]:
    """What to tell someone who runs a model on scenes of :func:`outdated_scenes`."""
    out: list[str] = []
    for name, scenes in sorted(outdated_scenes(directories).items()):
        listed = ", ".join(scenes[:3]) + (f" and {len(scenes) - 3} more" if scenes[3:] else "")
        why = (
            "Scenes prepared before v0.2.0 have LiDAR intensity 0 for every point, which LiDAR "
            "models read, so their results are not comparable with results on scenes prepared now"
            if name in INTENSITY_SINCE_0_2_0
            else "They may differ from scenes prepared now"
        )
        out.append(
            "scenes of this run were prepared with other conversion rules than this version's "
            f"{name} adapter has: {listed}. {why}. To bring them up to date, prepare them again "
            f"from the raw files (coperceive adapters ingest {name}) and use a new --run-id"
        )
    return out


def manifest_changed(directory: Path, current: str | None) -> bool:
    """True when the scene was prepared under another adapter manifest than ``current``.

    ``current`` is the digest of the adapter's manifest now (``manifest_sha256``). An
    adapter without a manifest file (``None``) never makes a scene stale. Every release
    since v0.1.0 records the digest, so a scene prepared by v0.1.1 compares its own. A
    marker from before provenance records none and is kept, as it always was: there is
    nothing to compare it with.
    """
    if current is None:
        return False
    recorded = recorded_manifest_sha256(directory)
    return recorded is not None and recorded != current


def manifest_sha256(adapter: Adapter) -> str | None:
    source = getattr(getattr(adapter, "spec", None), "source", None)
    if not isinstance(source, str):
        return None
    path = Path(source)
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def coperceive_version() -> str:
    """Coperceive's version (``coperceive/_version.py``)."""
    from coperceive._version import version

    return version()


def _provenance(adapter: Adapter) -> tuple[tuple[str, str], ...]:
    rows = [("adapter", adapter.name), ("coperceive_version", coperceive_version())]
    digest = manifest_sha256(adapter)
    if digest is not None:
        rows.append((MANIFEST_SHA256, digest))
    return tuple(rows)


def _variants(adapter: Adapter, raw_root: Path, ref: SceneRef) -> tuple[tuple[int, int], ...]:
    """Label-width counts for the marker, when the adapter reports them."""
    counter = getattr(adapter, "variant_counts", None)
    if counter is None:
        return ()
    counts: object = counter(raw_root, ref)
    if not isinstance(counts, tuple):
        return ()
    return counts  # type: ignore[return-value]


def _collect(job: _Job, results: list[_Result], errors: list[str]) -> None:
    try:
        results.append(ingest_one(job))
    except Exception as exc:
        errors.append(f"{job.ref.scene_id}: {type(exc).__name__}: {exc}")


def _collect_future(
    job: _Job,
    future: Future[_Result],
    results: list[_Result],
    errors: list[str],
) -> None:
    try:
        results.append(future.result())
    except Exception as exc:
        errors.append(f"{job.ref.scene_id}: {type(exc).__name__}: {exc}")


def _report(results: list[_Result], errors: list[str]) -> IngestReport:
    results.sort(key=lambda item: item.scene_id)
    widths: dict[int, int] = {}
    for result in results:
        for width, count in result.variants:
            widths[width] = widths.get(width, 0) + count
    return IngestReport(
        written=tuple(item.scene_id for item in results if item.status == "wrote"),
        skipped=tuple(item.scene_id for item in results if item.status == "skipped"),
        resumed=tuple(item.scene_id for item in results if item.status == "resumed"),
        errors=tuple(errors),
        sample_counts=tuple((item.scene_id, item.samples) for item in results),
        variant_counts=tuple(sorted(widths.items())),
    )


def _expected(ref: SceneRef) -> dict[str, object]:
    frames = ref.frames
    key = "frames" if len(frames) == len(ref.samples) else "samples"
    return {
        "scene_id": ref.scene_id,
        "schema_version": SCHEMA_VERSION,
        key: list(frames) if key == "frames" else [str(s) for s in ref.samples],
    }


def _is_complete(directory: Path, expected: dict[str, object]) -> bool:
    path = directory / COMPLETE
    if not path.is_file():
        return False
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(got, dict):
        return False
    return all(got.get(key) == value for key, value in expected.items())  # type: ignore[union-attr]


def _stored_variants(directory: Path) -> tuple[tuple[int, int], ...]:
    try:
        payload = json.loads((directory / COMPLETE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    if not isinstance(payload, dict):
        return ()
    raw = cast(dict[str, object], payload).get("label_field_counts", {})
    if not isinstance(raw, dict):
        return ()
    rows: list[tuple[int, int]] = []
    for key, value in cast(dict[str, object], raw).items():
        rows.append((int(str(key)), int(str(value))))
    return tuple(sorted(rows))
