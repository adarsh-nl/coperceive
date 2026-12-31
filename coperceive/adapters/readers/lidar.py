# SPDX-License-Identifier: Apache-2.0
"""Lidar readers. Each returns ``(count, bytes)``: little-endian float32
``x, y, z, intensity`` per point, which is the schema 1 blob layout.

ASCII values are parsed to float64 exactly as Python ``float`` does and then
cast once to float32, so the bytes agree with ``struct.pack('<f', float(text))``.
"""

from __future__ import annotations

import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from coperceive.adapters.prefetch import read_bytes
from coperceive.adapters.readers.registry import COLOUR_CHANNELS
from coperceive.errors import CoperceiveError

_PLY_TYPES: dict[str, str] = {
    "char": "i1",
    "int8": "i1",
    "uchar": "u1",
    "uint8": "u1",
    "short": "i2",
    "int16": "i2",
    "ushort": "u2",
    "uint16": "u2",
    "int": "i4",
    "int32": "i4",
    "uint": "u4",
    "uint32": "u4",
    "float": "f4",
    "float32": "f4",
    "double": "f8",
    "float64": "f8",
}

_PCD_TYPES: dict[tuple[str, int], str] = {
    ("F", 4): "f4",
    ("F", 8): "f8",
    ("I", 1): "i1",
    ("I", 2): "i2",
    ("I", 4): "i4",
    ("U", 1): "u1",
    ("U", 2): "u2",
    ("U", 4): "u4",
}


class LidarError(CoperceiveError):
    """A point file is malformed or lacks a named property."""


def read_ply(
    path: Path,
    *,
    fields: Mapping[str, str],
    intensity_fill: float | None = None,
) -> tuple[int, bytes]:
    """ASCII or binary little-endian PLY with named vertex properties."""
    data = read_bytes(path)
    marker = b"end_header\n"
    end = data.find(marker)
    if end < 0:
        raise LidarError(f"{path}: no end_header")
    header = data[:end].decode("ascii", errors="replace").splitlines()
    body = data[end + len(marker) :]
    fmt = ""
    count = 0
    names: list[str] = []
    types: list[str] = []
    in_vertex = False
    for line in header:
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "format":
            fmt = parts[1]
        elif parts[0] == "element":
            in_vertex = parts[1] == "vertex"
            if in_vertex:
                count = int(parts[2])
        elif parts[0] == "property" and in_vertex:
            if parts[1] == "list":
                raise LidarError(f"{path}: list properties are not supported")
            types.append(parts[1])
            names.append(parts[2])
    if fmt == "ascii":
        columns = _ascii_columns(body.decode("utf-8"), count, names)
    elif fmt == "binary_little_endian":
        dtype = np.dtype(
            [(name, "<" + _ply_type(kind, path)) for name, kind in zip(names, types, strict=True)]
        )
        rows = np.frombuffer(body, dtype=dtype, count=count)  # pyright: ignore[reportUnknownMemberType]
        columns = {name: rows[name].astype(np.float64) for name in names}
    else:
        raise LidarError(f"{path}: PLY format {fmt!r} is not supported")
    return _pack(columns, fields, intensity_fill, count, path, what="property")


def read_pcd(
    path: Path,
    *,
    fields: Mapping[str, str],
    intensity_fill: float | None = None,
    intensity_channel: tuple[str, str] | None = None,
) -> tuple[int, bytes]:
    """PCD 0.7 with ``DATA ascii`` or ``DATA binary``.

    ``intensity_channel`` is a packed colour field and one of its channels, for example
    ``("rgb", "red")``: the intensity is that channel divided by 255."""
    data = read_bytes(path)
    names: list[str] = []
    sizes: list[int] = []
    kinds: list[str] = []
    counts: list[int] = []
    points = 0
    mode = ""
    offset = 0
    while offset < len(data):
        newline = data.find(b"\n", offset)
        if newline < 0:
            raise LidarError(f"{path}: no DATA line")
        line = data[offset:newline].decode("ascii", errors="replace")
        offset = newline + 1
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        key = parts[0]
        if key == "FIELDS":
            names = parts[1:]
        elif key == "SIZE":
            sizes = [int(v) for v in parts[1:]]
        elif key == "TYPE":
            kinds = parts[1:]
        elif key == "COUNT":
            counts = [int(v) for v in parts[1:]]
        elif key == "POINTS":
            points = int(parts[1])
        elif key == "DATA":
            mode = parts[1]
            break
    if mode == "binary_compressed":
        raise LidarError(f"{path}: DATA binary_compressed is not supported")
    if not counts:
        counts = [1] * len(names)
    if any(c != 1 for c in counts):
        raise LidarError(f"{path}: COUNT other than 1 is not supported")
    colour, channel = intensity_channel or ("", "")
    colour_type = _colour_type(colour, names, kinds, sizes, path) if colour else ""
    intensity: float | npt.NDArray[np.float64] | None = intensity_fill
    if mode == "ascii":
        columns = _ascii_columns(data[offset:].decode("utf-8"), points, names)
        if colour:
            intensity = _channel(_stored(columns[colour], colour_type, colour, path), channel)
    elif mode == "binary":
        dtype = np.dtype(
            [
                (name, "<" + _pcd_type(kind, size, path))
                for name, kind, size in zip(names, kinds, sizes, strict=True)
            ]
        )
        rows = np.frombuffer(data, dtype=dtype, count=points, offset=offset)  # pyright: ignore[reportUnknownMemberType]
        # The colour keeps the bytes of the file: as a number, an opaque rgba can be a NaN,
        # and a detour through float64 changes its bits.
        columns = {name: rows[name].astype(np.float64) for name in names if name != colour}
        if colour:
            intensity = _channel(np.ascontiguousarray(rows[colour]), channel)
    else:
        raise LidarError(f"{path}: DATA {mode!r} is not supported")
    return _pack(columns, fields, intensity, points, path, what="field")


def read_bin_f32(
    path: Path,
    *,
    stride: int,
    offsets: Mapping[str, int],
    intensity_fill: float | None = None,
) -> tuple[int, bytes]:
    """Headerless little-endian float32 records of ``stride`` values."""
    if stride < 3:
        raise LidarError("stride must be at least 3")
    data = read_bytes(path)
    record = stride * 4
    if len(data) % record != 0:
        raise LidarError(f"{path}: {len(data)} bytes is not a multiple of {record}")
    count = len(data) // record
    flat = np.frombuffer(data, dtype=np.float32)  # pyright: ignore[reportUnknownMemberType]
    grid = flat.reshape(count, stride)  # pyright: ignore[reportUnknownMemberType]
    for name, index in offsets.items():
        if index < 0 or index >= stride:
            raise LidarError(f"{path}: offset {index} for {name!r} is outside the stride")
    columns = {name: grid[:, index].astype(np.float64) for name, index in offsets.items()}
    fields = {name: name for name in offsets}
    return _pack(columns, fields, intensity_fill, count, path, what="offset")


def _ascii_columns(text: str, count: int, names: list[str]) -> dict[str, npt.NDArray[np.float64]]:
    width = len(names)
    needed = count * width
    try:
        # numpy's C parser rounds each value as Python ``float`` does (same
        # bytes), at about half the cost; the sweep parse was most of prepare.
        # Text it cannot read to the end is an error in numpy 2.3+ but only a
        # DeprecationWarning (with the values so far) before: make both errors,
        # so a bad token fails through ``float`` on every numpy.
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            parsed = np.fromstring(text, dtype=np.float64, sep=" ")  # pyright: ignore[reportUnknownMemberType, reportCallIssue]
    except (ValueError, DeprecationWarning):
        parsed = np.asarray([float(part) for part in text.split()], dtype=np.float64)
    if len(parsed) < needed:
        raise LidarError(f"expected {needed} values, found {len(parsed)}")
    grid = parsed[:needed].reshape(count, width)  # pyright: ignore[reportUnknownMemberType]
    return {name: grid[:, index] for index, name in enumerate(names)}


def _colour_type(
    name: str, names: list[str], kinds: list[str], sizes: list[int], path: Path
) -> str:
    """The numpy type of the packed colour field ``name``: four bytes, by the header."""
    if name not in names:
        raise LidarError(
            f"{path}: no field {name!r} to take the intensity from; the file has "
            f"{' '.join(names)}. Use the dataset's original point files, or a copy of the "
            "adapter manifest whose lidar intensity is a fill with a reason"
        )
    index = names.index(name)
    kind = kinds[index] if index < len(kinds) else "?"
    size = sizes[index] if index < len(sizes) else 0
    if size != 4 or kind not in ("F", "I", "U"):
        raise LidarError(
            f"{path}: field {name!r} has TYPE {kind} and SIZE {size}; a packed colour has "
            "TYPE F, U or I and SIZE 4. If the file holds the intensity in a field of its "
            "own, name that field in the manifest's lidar fields"
        )
    return _pcd_type(kind, size, path)


def _stored(column: npt.NDArray[np.float64], kind: str, name: str, path: Path) -> npt.NDArray[Any]:
    """The values of an ASCII column as the header's type stores them in four bytes."""
    with np.errstate(over="ignore", invalid="ignore"):
        stored = column.astype(np.dtype(f"<{kind}"))
    exact: npt.NDArray[np.bool_] = (
        np.isfinite(stored) if kind == "f4" else stored.astype(np.float64) == column
    )
    if not exact.all():
        raise LidarError(
            f"{path}: field {name!r} holds a value that is not a packed colour of its TYPE "
            "in the header. Use the dataset's original point files"
        )
    return stored


def _channel(stored: npt.NDArray[Any], channel: str) -> npt.NDArray[np.float64]:
    """One channel, 0 to 1, of colours packed as ``0xAARRGGBB`` in four bytes each."""
    bits = stored.view(np.uint32)
    shift = 8 * (2 - COLOUR_CHANNELS.index(channel))
    return ((bits >> shift) & 255).astype(np.float64) / 255.0


def _pack(
    by_name: Mapping[str, npt.NDArray[np.float64]],
    fields: Mapping[str, str],
    intensity_fill: float | npt.NDArray[np.float64] | None,
    count: int,
    path: Path,
    *,
    what: str,
) -> tuple[int, bytes]:
    out = np.empty((count, 4), dtype=np.float64)
    for column, key in enumerate(("x", "y", "z")):
        if key not in fields:
            raise LidarError(f"{path}: no source {what} named for {key!r}")
        out[:, column] = _column(by_name, fields[key], path, what)
    if "intensity" in fields:
        out[:, 3] = _column(by_name, fields["intensity"], path, what)
    elif intensity_fill is not None:
        out[:, 3] = intensity_fill
    else:
        raise LidarError(f"{path}: no intensity {what} and no fill value")
    return count, out.astype("<f4").tobytes()


def _column(
    by_name: Mapping[str, npt.NDArray[np.float64]], name: str, path: Path, what: str
) -> npt.NDArray[np.float64]:
    if name not in by_name:
        raise LidarError(f"{path}: no {what} {name!r}")
    return by_name[name]


def _ply_type(kind: str, path: Path) -> str:
    try:
        return _PLY_TYPES[kind]
    except KeyError:
        raise LidarError(f"{path}: PLY type {kind!r} is not supported") from None


def _pcd_type(kind: str, size: int, path: Path) -> str:
    try:
        return _PCD_TYPES[(kind, size)]
    except KeyError:
        raise LidarError(f"{path}: PCD type {kind}{size} is not supported") from None
