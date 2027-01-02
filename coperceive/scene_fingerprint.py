# SPDX-License-Identifier: Apache-2.0
"""What a prepared scene holds, as two SHA-256 digests (``docs/spec/predictions.md``,
§The recorded scene).

Stored boxes, cached results and scores belong to one preparation of a scene. The digests are
computed from the content at the time of use, so they change when the scene is prepared again
with other values and stay the same for a copy of it in another folder.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from coperceive.store import (
    ANNOTATION_SCHEMA,
    IMAGE_SCHEMA,
    OBJECT_SCHEMA,
    POINT_INDEX_SCHEMA,
    POSE_SCHEMA,
)

CHUNK_BYTES = 1 << 20
Fingerprint = Callable[[Path], dict[str, str]]  # scene folder -> what scene_fingerprint gives


def scene_fingerprint(scene_dir: Path) -> dict[str, str]:
    """``labels`` is the digest of the annotations and the shared objects, ``sensors`` that of
    everything else a model is given: the manifest, the poses, the image list and the sweeps.
    An image file is named by the scene and is not read, so a change inside one is not seen."""
    return {"sensors": _sha256(_sensors(scene_dir)), "labels": _sha256(_labels(scene_dir))}


def fingerprint_once() -> Fingerprint:
    """:func:`scene_fingerprint`, which reads all sweeps of a scene, for a command that asks for
    the same scene more than once. A scene whose files were replaced since is read again."""
    known: dict[tuple[object, ...], dict[str, str]] = {}

    def fingerprint(scene_dir: Path) -> dict[str, str]:
        # lstat: the link to a raw camera folder may lead nowhere on this machine.
        files = [(path.name, path.lstat()) for path in sorted(scene_dir.iterdir())]
        states = [(name, at.st_ino, at.st_size, at.st_mtime_ns) for name, at in files]
        key = (scene_dir, *states)
        if key not in known:
            known[key] = scene_fingerprint(scene_dir)
        return known[key]

    return fingerprint


def _sha256(parts: Iterable[bytes]) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
    return digest.hexdigest()


def _labels(scene_dir: Path) -> Iterator[bytes]:
    yield from _rows(scene_dir / "annotations.parquet", ANNOTATION_SCHEMA)
    yield from _rows(scene_dir / "objects.parquet", OBJECT_SCHEMA)


def _sensors(scene_dir: Path) -> Iterator[bytes]:
    manifest: object = json.loads((scene_dir / "manifest.json").read_text(encoding="utf-8"))
    yield _line(manifest)
    yield from _rows(scene_dir / "poses.parquet", POSE_SCHEMA)
    yield from _rows(scene_dir / "images.parquet", IMAGE_SCHEMA)
    index = scene_dir / "point_index.parquet"
    # A scene without the index has no sweep (read_scene), as one with an empty index.
    sweeps = list(_rows(index, POINT_INDEX_SCHEMA)) if index.is_file() else [_line([index.name, 0])]
    yield from sweeps
    points = scene_dir / "points.bin"
    if not points.is_file():
        # A Slurm job for a model without LiDAR leaves the file out. Without a sweep that is no
        # difference; with one, the missing file is a state of its own.
        yield _line([points.name, None if len(sweeps) > 1 else 0])
        return
    yield _line([points.name, points.stat().st_size])
    with points.open("rb") as handle:
        while chunk := handle.read(CHUNK_BYTES):
            yield chunk


def _rows(path: Path, schema: pa.Schema) -> Iterator[bytes]:
    """The table's name and row count, then one line per row in file order. The values and not
    the file's bytes: another pyarrow writes other bytes for the same rows."""
    rows = pq.read_table(path, columns=list(schema.names)).to_pylist()
    yield _line([path.name, len(rows)])
    for row in rows:
        values = [row[name] for name in schema.names]
        yield _line([value.hex() if isinstance(value, float) else value for value in values])


def _line(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


__all__ = ["Fingerprint", "fingerprint_once", "scene_fingerprint"]
