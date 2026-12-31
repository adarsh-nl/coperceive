# SPDX-License-Identifier: Apache-2.0
"""The training curve file and a training run's checkpoints (docs/spec/training-curve.md).

A training process writes its own log. ``CurveFollower`` reads that log with the line
patterns of the plugin's ``train`` block and appends one JSON object per point to
``curves.jsonl`` beside it: a small text file that can be tailed by byte offset while the
job runs. The follower keeps no state file: after a restart it reads the log again from
the start and writes only points later than the last one in the curve file, so a resumed
run never repeats a point. Nothing here imports the plugin or its dependencies.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from coperceive.errors import CoperceiveError
from coperceive.models.spec import TrainCurve, checkpoint_pattern

CURVE_FORMAT = "coperceive-training-curve"
CURVE_VERSION = 1
CURVE_FILE = "curves.jsonl"
# A log line (text between two line ends or carriage returns) longer than this is skipped.
MAX_LINE_BYTES = 8192
# The follower stops appending at this size and says so in one last `truncated` line.
MAX_CURVE_BYTES = 32 * 1024 * 1024
# The reader's own limits: it never holds more than this of a file, or this many points.
MAX_READ_BYTES = 64 * 1024 * 1024
MAX_POINTS = 1_000_000
MAX_TERMS = 16
# The largest epoch, step or number of steps a reader takes: the parser reads at most nine
# digits, and a manifest whose epochs count from 0 adds one.
_MAX_COUNT = 1_000_000_000
_CHUNK = 1 << 20
_LINE_END = re.compile(rb"[\r\n]")
_NAME_PART = re.compile(r"[^a-z0-9]+")


class CurveError(CoperceiveError):
    """The curve file cannot be read as one. ``fact`` is what is wrong, without the advice
    the message ends with, so that a caller can give advice of its own."""

    def __init__(self, fact: str, advice: str) -> None:
        super().__init__(f"{fact} {advice}")
        self.fact = fact


@dataclass(frozen=True)
class CurvePoint:
    kind: str  # train | validation
    epoch: int  # counted from 1: a checkpoint of epoch N is written after epoch N
    iteration: int | None  # within the epoch, from 1; None for a validation point
    of: int | None  # iterations per epoch, when the log states it
    elapsed_s: float
    values: Mapping[str, float | None]  # None: the log printed a value that is not finite


@dataclass(frozen=True)
class Curve:
    header: Mapping[str, object]
    points: tuple[CurvePoint, ...]
    skipped: int  # lines that are not points of this version (a reader ignores them)
    truncated: bool  # the follower stopped at its size limit, or a reader limit cut the file


@dataclass(frozen=True)
class Checkpoint:
    epoch: int
    name: str
    size_bytes: int
    modified_utc: str


ParsedLine = tuple[str, int, int | None, int | None, dict[str, float | None]]


class LineParser:
    """One log line to its points, with the patterns of a manifest's ``train.writes.curve``."""

    def __init__(self, spec: TrainCurve) -> None:
        self._spec = spec
        self._train = re.compile(spec.train_line)
        self._term = re.compile(spec.term)
        self._validation = (
            None if spec.validation_line is None else re.compile(spec.validation_line)
        )

    def parse(self, line: str) -> ParsedLine | None:
        """The first point of ``points(line)``, or None for a line that holds none."""
        found = self.points(line)
        return found[0] if found else None

    def points(self, line: str) -> list[ParsedLine]:
        """Every point the line holds, in the order of its text: ``(kind, epoch, iteration,
        of, values)`` each.

        A line can hold more than one: a progress bar that ends without a line end has the
        next sentence of the log written straight after its last text. Each match of the step
        or the validation expression is read once. A match that overlaps one before it is not
        read (where both start at the same place, the step is read), and a step's terms are
        searched only up to the next match, so no text counts for two points.
        """
        found = [(match.start(), 0, match) for match in self._train.finditer(line)]
        if self._validation is not None:
            found += [(match.start(), 1, match) for match in self._validation.finditer(line)]
        found.sort(key=lambda item: (item[0], item[1]))
        kept: list[tuple[int, re.Match[str]]] = []
        for start, kind, match in found:
            if not kept or start >= kept[-1][1].end():
                kept.append((kind, match))
        parsed: list[ParsedLine] = []
        for index, (kind, match) in enumerate(kept):
            if kind == 0:
                stop = kept[index + 1][1].start() if index + 1 < len(kept) else len(line)
                point = self._train_point(line, match, stop)
            else:
                point = self._validation_point(match)
            if point is not None:
                parsed.append(point)
        return parsed

    def _train_point(self, line: str, match: re.Match[str], stop: int) -> ParsedLine | None:
        values: dict[str, float | None] = {}
        for term in self._term.finditer(line, match.end(), stop):
            name = _NAME_PART.sub("_", term.group("name").strip().lower()).strip("_")
            if name and len(name) <= 48 and name not in values and len(values) < MAX_TERMS:
                values[name] = _number(term.group("value"))
        groups = match.groupdict()
        epoch, iteration = _count(groups["epoch"]), _count(groups["iteration"])
        if epoch is None or iteration is None or not values:
            return None
        of = _count(groups["of"]) if groups.get("of") else None
        return "train", epoch - self._spec.epoch_base + 1, iteration, of, values

    def _validation_point(self, match: re.Match[str]) -> ParsedLine | None:
        epoch = _count(match.group("epoch"))
        if epoch is None:
            return None
        values = {self._spec.validation_metric: _number(match.group("value"))}
        return "validation", epoch - self._spec.epoch_base + 1, None, None, values


def _count(text: str) -> int | None:
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 9 else None


def _number(text: str) -> float | None:
    try:
        value = float(text.rstrip(".,;:"))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class CurveFollower:
    """Append the points a growing log holds to the curve file; call ``poll`` repeatedly.

    Only text ended by a line end or a carriage return is parsed, so a log cut in the
    middle of a line gives no point for that line. A line may hold several points
    (``LineParser.points``), taken in the order of its text. A log that shrank or was
    replaced is read again from its start. A train point is written only when its (epoch,
    iteration) is later than the last one written, a validation point only for a later
    epoch.
    """

    def __init__(
        self,
        log_path: Path,
        curve_path: Path,
        spec: TrainCurve,
        *,
        header: Mapping[str, str],
        max_bytes: int = MAX_CURVE_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._log = log_path
        self._curve = curve_path
        self._parser = LineParser(spec)
        self._max_bytes = max_bytes
        self._clock = clock
        self._started = clock()
        self._offset = 0
        self._identity: tuple[int, int] | None = None
        self._carry = b""
        self._skipping = False
        self._last_train = (0, 0)
        self._last_validation = 0
        self._base = 0.0
        self._full = False
        self._points = 0
        self.continues = False  # whether the curve file held points before
        if curve_path.is_file() and curve_path.stat().st_size > 0:
            existing = read_curve(curve_path)
            for key in ("plugin", "model"):
                if key in header and existing.header.get(key) != header[key]:
                    raise CurveError(
                        f"{curve_path} was started for {key} {existing.header.get(key)!r}, "
                        f"not {header[key]!r}.",
                        "A curve file holds the points of one model: use another run id.",
                    )
            self._full = existing.truncated
            self.continues = bool(existing.points)
            for point in existing.points:
                self._base = max(self._base, point.elapsed_s)
                if point.kind == "train":
                    self._last_train = max(self._last_train, (point.epoch, point.iteration or 0))
                else:
                    self._last_validation = max(self._last_validation, point.epoch)
            self._size = curve_path.stat().st_size
            if not _ends_in_line_end(curve_path):
                # A follower stopped in the middle of its write (a kill at a time limit) left
                # half a line. End it, so that it stays one skipped line and the next point
                # starts a line of its own instead of joining it.
                with curve_path.open("ab") as out:
                    out.write(b"\n")
                self._size += 1
        else:
            first = {"format": CURVE_FORMAT, "format_version": CURVE_VERSION, "kind": "header"}
            text = _dump({**first, **header, "created_utc": _utc(time.time())})
            curve_path.write_text(text, encoding="utf-8")
            self._size = len(text.encode("utf-8"))

    def poll(self) -> int:
        """Read what the log gained since the last call; return the points appended."""
        try:
            status = self._log.stat()
        except OSError:
            return 0
        identity = (status.st_dev, status.st_ino)
        if status.st_size < self._offset or (self._identity not in (None, identity)):
            self._offset, self._carry, self._skipping = 0, b"", False
        self._identity = identity
        lines: list[str] = []
        before = self._points
        with self._log.open("rb") as handle:
            handle.seek(self._offset)
            while chunk := handle.read(_CHUNK):
                self._offset += len(chunk)
                for segment in self._segments(chunk):
                    for parsed in self._parser.points(segment.decode("utf-8", "replace")):
                        line = self._point_line(parsed)
                        if line is not None:
                            lines.append(line)
        if lines:
            with self._curve.open("a", encoding="utf-8") as out:
                out.write("".join(lines))
        return self._points - before

    def _segments(self, chunk: bytes) -> list[bytes]:
        parts = _LINE_END.split(self._carry + chunk)
        tail = parts.pop()
        if self._skipping:
            if parts:
                parts.pop(0)  # the end of the over-long line
                self._skipping = False
            else:
                tail = b""
        if len(tail) > MAX_LINE_BYTES:
            tail, self._skipping = b"", True
        self._carry = tail
        return [part for part in parts if 0 < len(part) <= MAX_LINE_BYTES]

    def _point_line(self, parsed: ParsedLine) -> str | None:
        if self._full:
            return None
        kind, epoch, iteration, of, values = parsed
        # The format counts epochs and steps from 1 (a reader skips anything lower): a log
        # line below that gives no point, rather than one that no reader would see.
        if epoch < 1 or (iteration is not None and iteration < 1):
            return None
        if kind == "train":
            assert iteration is not None
            if (epoch, iteration) <= self._last_train:
                return None
            self._last_train = (epoch, iteration)
        else:
            if epoch <= self._last_validation:
                return None
            self._last_validation = epoch
        elapsed = round(self._base + self._clock() - self._started, 3)
        point: dict[str, object] = {"kind": kind, "epoch": epoch}
        if iteration is not None:
            point["iteration"] = iteration
        if of is not None:
            point["of"] = of
        line = _dump({**point, "elapsed_s": elapsed, "values": values})
        if self._size + len(line) > self._max_bytes:
            self._full = True
            line = _dump({"kind": "truncated", "elapsed_s": elapsed})
        else:
            self._points += 1
        self._size += len(line)
        return line


def _ends_in_line_end(path: Path) -> bool:
    with path.open("rb") as handle:
        handle.seek(-1, os.SEEK_END)
        return handle.read(1) == b"\n"


def _dump(payload: Mapping[str, object]) -> str:
    return json.dumps(payload, separators=(",", ":"), allow_nan=False) + "\n"


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_curve(
    path: Path, *, max_bytes: int = MAX_READ_BYTES, max_points: int = MAX_POINTS
) -> Curve:
    """The header and points of a curve file, within the two limits.

    A last line without a line end (one being written) is left out. A line that is not a
    point of this version is counted in ``skipped``, never an error, so a later version
    may add kinds. A file without the header line, or of a newer version, is refused.
    """
    try:
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        raise CurveError(
            f"Cannot read the curve file {path}: {exc}.", "Check that the file can be read."
        ) from None
    truncated = len(data) > max_bytes
    lines = data[:max_bytes].split(b"\n")
    lines.pop()
    header = _json_object(lines[0]) if lines else None
    if header is None or header.get("format") != CURVE_FORMAT or header.get("kind") != "header":
        raise CurveError(
            f"{path} is not a training curve file: its first line is not a {CURVE_FORMAT} header.",
            "Point at the curves.jsonl of a training run.",
        )
    version = header.get("format_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != CURVE_VERSION:
        raise CurveError(
            f"{path} has format_version {version!r}; this coperceive reads version "
            f"{CURVE_VERSION}.",
            "Read it with the coperceive that wrote it, or a newer one.",
        )
    points: list[CurvePoint] = []
    skipped = 0
    for raw in lines[1:]:
        payload = _json_object(raw)
        point = None if payload is None else _point(payload)
        if point is not None and len(points) < max_points:
            points.append(point)
        elif point is not None or (payload or {}).get("kind") == "truncated":
            truncated = True
        else:
            skipped += 1
    return Curve(header=header, points=tuple(points), skipped=skipped, truncated=truncated)


def _json_object(raw: bytes) -> dict[str, object] | None:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    return cast(dict[str, object], payload) if isinstance(payload, dict) else None


def _whole(value: object, minimum: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if minimum <= value <= _MAX_COUNT else None


def _point(payload: Mapping[str, object]) -> CurvePoint | None:
    kind = payload.get("kind")
    epoch = _whole(payload.get("epoch"), 1)
    elapsed = payload.get("elapsed_s")
    raw_values = payload.get("values")
    if kind not in ("train", "validation") or epoch is None or not isinstance(raw_values, dict):
        return None
    if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)) or elapsed < 0:
        return None
    values: dict[str, float | None] = {}
    try:  # an integer too large for a float is not a number of this format
        seconds = float(elapsed)
        for name, value in cast(dict[object, object], raw_values).items():
            if not isinstance(name, str) or isinstance(value, bool):
                return None
            if value is not None and not isinstance(value, (int, float)):
                return None
            values[name] = None if value is None or not math.isfinite(value) else float(value)
    except OverflowError:
        return None
    if not math.isfinite(seconds):
        return None
    iteration = _whole(payload.get("iteration"), 1)
    if (kind == "train") != (iteration is not None):
        return None
    return CurvePoint(
        kind=str(kind),
        epoch=epoch,
        iteration=iteration,
        of=_whole(payload.get("of"), 1),
        elapsed_s=seconds,
        values=values,
    )


def list_checkpoints(run_dir: Path, template: str, *, limit: int = 10_000) -> list[Checkpoint]:
    """The checkpoint files directly inside ``run_dir``, by epoch: plain files only (a link
    is not followed), at most ``limit`` of the folder's entries are looked at."""
    pattern = checkpoint_pattern(template)
    found: list[Checkpoint] = []
    try:
        with os.scandir(run_dir) as entries:
            for index, entry in enumerate(entries):
                if index >= limit:
                    break
                match = pattern.fullmatch(entry.name)
                if match is None or not entry.is_file(follow_symlinks=False):
                    continue
                status = entry.stat(follow_symlinks=False)
                found.append(
                    Checkpoint(
                        epoch=int(match.group(1)),
                        name=entry.name,
                        size_bytes=status.st_size,
                        modified_utc=_utc(status.st_mtime),
                    )
                )
    except OSError as exc:
        raise CurveError(
            f"Cannot list the run folder {run_dir}: {exc}.",
            "Check --out and --run-id, and that the folder can be read.",
        ) from None
    return sorted(found, key=lambda item: (item.epoch, item.name))


def best_checkpoint(
    checkpoints: Sequence[Checkpoint], points: Sequence[CurvePoint], metric: str, better: str
) -> tuple[Checkpoint | None, str]:
    """The checkpoint whose epoch has the best validation ``metric``, and the reason.

    Only a checkpoint with a finite validation value for its own epoch is a candidate.
    ``better`` is ``lower`` or ``higher``; of equal values the earliest epoch wins. With no
    candidate the answer is None and the reason says what is missing.
    """
    values: dict[int, float] = {}
    for point in points:
        value = point.values.get(metric) if point.kind == "validation" else None
        if value is not None and point.epoch not in values:
            values[point.epoch] = value
    candidates = [item for item in checkpoints if item.epoch in values]
    if not candidates:
        if not checkpoints:
            return None, "the run folder holds no checkpoint yet"
        return None, (
            f"no checkpoint has a validation value named {metric!r} for its epoch in the "
            "curve file, so none can be called best"
        )
    sign = -1.0 if better == "higher" else 1.0
    chosen = min(candidates, key=lambda item: (sign * values[item.epoch], item.epoch))
    ties = sum(1 for item in candidates if values[item.epoch] == values[chosen.epoch]) - 1
    value = values[chosen.epoch]
    reason = f"validation {metric} {value:g} at epoch {chosen.epoch}, {better} is better"
    if ties:
        reason += f"; {ties} later checkpoint(s) have the same value, the earliest wins"
    return chosen, reason


__all__ = [
    "CURVE_FILE",
    "CURVE_FORMAT",
    "CURVE_VERSION",
    "MAX_CURVE_BYTES",
    "MAX_LINE_BYTES",
    "MAX_TERMS",
    "Checkpoint",
    "Curve",
    "CurveError",
    "CurveFollower",
    "CurvePoint",
    "LineParser",
    "best_checkpoint",
    "list_checkpoints",
    "read_curve",
]
