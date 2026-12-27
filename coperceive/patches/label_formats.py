# SPDX-License-Identifier: Apache-2.0
"""Label files in each dataset's own format: what a format can hold, and writing it.

``LABEL_FORMATS`` says it per dataset; ``docs/guides/annotation-patches.md`` shows the same
table (:func:`format_table`), held by a test. An editor (:func:`open_labels`) takes the text of
one original label file and writes it again with some boxes changed, added or removed: the
inverse of what the dataset's adapter reads (``coperceive/adapters``). The fields of a box
that did not change keep their recorded values, and so does everything else in the file.
"""

from __future__ import annotations

import csv
import io
import json
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields
from functools import cache
from typing import Any, cast

import yaml
from yaml.nodes import MappingNode, Node, SequenceNode
from yaml.representer import SafeRepresenter

from coperceive.adapters.readers.numpy_yaml import DatasetYamlLoader, load_dataset_yaml
from coperceive.adapters.rotation import Reflection
from coperceive.adapters.spec import Manifest, builtin_manifest_path, load_manifest
from coperceive.model import Annotation, BoxFrame
from coperceive.patches.format import PatchError
from coperceive.patches.propagate import rpy_deg
from coperceive.se3 import SE3

Vec3 = tuple[float, float, float]
_YAML = cast(Any, yaml)  # its stubs leave the node functions untyped

#: How far a box read back from an export may lie from the patched box: metres for the centre
#: and the size, radians for the rotation. Each conversion (eight corners to a centre, a
#: quaternion to angles and back) loses some of a double's 16 digits; at coordinates of a
#: thousand kilometres that is below 1e-8 m, and 1e-6 is far below what a label is known to.
#: A box tilted by no more than this counts as level.
TOLERANCE = 1e-6


@dataclass(frozen=True)
class LabelFormat:
    """What one dataset's label format holds, as shown in the guide's table."""

    files: str
    whose: str
    track_id: str
    category: str
    tilt: str
    visibility: str
    #: The frame its boxes are given in, and whether the file holds the track ids itself.
    frame: BoxFrame = BoxFrame.WORLD
    holds_ids: bool = True


_PER_AGENT = "each agent's own"
_NO_TILT = "no: a tilted box cannot be held"
_NUMBER = "a whole number, required"
_ONE_CLASS = "none: every box reads as `vehicle`, another class cannot be held"

#: By adapter name. An adapter that is not here has no export.
LABEL_FORMATS: dict[str, LabelFormat] = {
    "opv2v": LabelFormat("`.yaml` per frame", _PER_AGENT, _NUMBER, _ONE_CLASS, "yes", "no"),
    "v2xset": LabelFormat("`.yaml` per frame", _PER_AGENT, _NUMBER, _ONE_CLASS, "yes", "no"),
    "v2v4real": LabelFormat(
        "`.yaml` per frame",
        _PER_AGENT,
        _NUMBER,
        "`obj_type`, which Coperceive does not read: another class cannot be held",
        "yes",
        "no",
        BoxFrame.BODY,
    ),
    "v2x-real": LabelFormat(
        "`.yaml` per frame",
        _PER_AGENT,
        _NUMBER,
        "`obj_type`: the classes the adapter knows, and those already in the scene's files",
        "yes",
        "no",
    ),
    "dair-v2x-c": LabelFormat(
        "`.json` per frame",
        "one shared list, on agent `vehicle`: a box of `infrastructure` cannot be held",
        "none: ids are list positions, so a given id cannot be held, and deleting a box "
        "renumbers those after it",
        "`Car`, `Truck`, `Van`, `Bus`, and those already in the scene's files",
        _NO_TILT,
        "no",
        holds_ids=False,
    ),
    "griffin": LabelFormat(
        "`.txt` per frame",
        _PER_AGENT,
        _NUMBER,
        "any one word",
        "yes, except in a file whose lines have 9 fields",
        "yes: kept as recorded, and an added box has none",
        BoxFrame.BODY,
    ),
    "generic": LabelFormat(
        "one `.csv` per agent",
        "each agent's own; an agent without a `boxes` file cannot hold one",
        "optional",
        "any text",
        _NO_TILT,
        "no",
    ),
}


def format_table() -> str:
    """The table of the guide, as Markdown."""
    head = ("Dataset", "Label files", "Whose boxes", "Track id", "Class", "Tilt", "Visibility")
    rows = [head, ("---",) * len(head)]
    for name, held in LABEL_FORMATS.items():
        cells = (held.files, held.whose, held.track_id, held.category, held.tilt, held.visibility)
        rows.append((f"`{name}`", *cells))
    return "\n".join(f"| {' | '.join(row)} |" for row in rows)


@dataclass
class Slot:
    """One box of a label file: as recorded (None for an added box) and as it shall be (None
    for a deleted one), both in the format's frame. ``at`` is its place among the recorded
    boxes of the file; added boxes come after them."""

    old: Annotation | None
    new: Annotation | None
    at: int = -1

    def moved(self, name: str) -> bool:
        """Whether field ``name`` has to be written: it is new or has another value."""
        old = None if self.old is None else getattr(self.old, name)
        return self.old is None or old != getattr(self.new, name)

    @property
    def changed(self) -> bool:
        return any(self.moved(item.name) for item in fields(Annotation))

    @property
    def reshaped(self) -> bool:
        """Whether its place, size or rotation has to be written, not only its class."""
        return any(self.moved(name) for name in ("center", "size_lwh", "box_from_rpy"))


#: What cannot be held (``class``, ``rotation``, ``track id``, or ``box`` for a whole added
#: box), and why.
Problem = tuple[str, str]


class LabelEditor:
    """One original label file, to be written again with other boxes."""

    def __init__(self) -> None:
        #: Further fields that a change made in :meth:`write` may have made untrue: left as
        #: recorded, or set to null. No name is ever in both.
        self.kept: set[str] = set()
        self.emptied: set[str] = set()

    def problems(self, slot: Slot) -> list[Problem]:
        """What of the box's new state the file cannot hold."""
        raise NotImplementedError

    def write(self, slots: Sequence[Slot]) -> bytes:
        """The file with the boxes of ``slots``, the recorded ones first and in order."""
        raise NotImplementedError


def open_labels(dataset: str, data: bytes, seen: frozenset[str], left_handed: bool) -> LabelEditor:
    """The editor for one label file. ``seen`` are the classes of all the scene's boxes, and
    ``left_handed`` is what a ``generic`` dataset's ``scene.yaml`` says (others are known)."""
    text = data.decode("utf-8")
    if dataset == "dair-v2x-c":
        return _Dair(text, seen)
    if dataset == "generic":
        return _Csv(text, Reflection("y") if left_handed else None)
    spec = _manifest(dataset)
    return _Griffin(text, spec) if dataset == "griffin" else _Yaml(text, spec, seen)


@cache
def _manifest(dataset: str) -> Manifest:
    return load_manifest(builtin_manifest_path(dataset))


def unit(rotation: SE3) -> SE3:
    """The same rotation with a unit quaternion (a patch may be off by 1e-6)."""
    norm = math.hypot(rotation.qw, rotation.qx, rotation.qy, rotation.qz)
    parts = (rotation.qw / norm, rotation.qx / norm, rotation.qy / norm, rotation.qz / norm)
    return SE3(*parts, 0.0, 0.0, 0.0)


def _tilted(rotation: SE3) -> bool:
    x, y, z = rotation.apply((0.0, 0.0, 1.0))
    return math.atan2(math.hypot(x, y), z) > TOLERANCE


def _tilt_problem(slot: Slot, why: str) -> list[Problem]:
    if slot.new is None or not slot.moved("box_from_rpy") or not _tilted(slot.new.box_from_rpy):
        return []
    return [("rotation", f"the box is tilted, and {why}")]


def _class_problem(slot: Slot, known: set[str]) -> list[Problem]:
    if slot.new is None or not slot.moved("category") or slot.new.category in known:
        return []
    listed = ", ".join(sorted(known))
    return [("class", f"class {slot.new.category!r} is not one the format holds ({listed})")]


def _id_problem(slot: Slot) -> list[Problem]:
    """For an added box in a format whose ids are whole numbers, which its reader takes
    through a float: one of 17 digits or more may read back as another number."""
    if slot.new is None or slot.old is not None:
        return []
    track = slot.new.track_id
    if track is None:
        return [("box", "the format needs a track id, and the box has none")]
    try:
        whole = str(int(track)) == track == str(int(float(track)))
    except (ValueError, OverflowError):
        whole = False
    return [] if whole else [("box", f"track id {track!r} is not a whole number the format keeps")]


def _mismatch(what: str) -> PatchError:
    return PatchError(
        f"its boxes cannot be matched with {what}: the file has a layout this export does not "
        "know, for example a repeated or merged key. Nothing was written. `coperceive patches "
        "apply` writes a corrected prepared scene instead."
    )


# -- OPV2V, V2XSet, V2V4Real, V2X-Real: a `vehicles` mapping in the frame's YAML record ------


class _Yaml(LabelEditor):
    """Works on the YAML nodes, not on the parsed values: whatever is not a changed box keeps
    its tag and its text, also the numpy values some releases hold. All four sources are
    left-handed (``y`` is reflected), with ``angle`` as roll, yaw, pitch in degrees, half
    sizes in ``extent``, and the centre at ``location`` plus ``center`` turned by the box."""

    def __init__(self, text: str, spec: Manifest, seen: frozenset[str]) -> None:
        super().__init__()
        self._text = text
        boxes = spec.streams.boxes
        assert boxes is not None and boxes.rotation.euler is not None
        self._signs = boxes.rotation.euler.signs
        self._raw_class: dict[str, str] | None = None
        self._classes = set(seen)
        if boxes.class_map:
            # Several recorded names may read as one class: take the one spelled like it.
            names: dict[str, list[str]] = {}
            for name, category in boxes.class_map.items():
                names.setdefault(category, []).append(name)
            self._raw_class = {
                category: next((n for n in found if n.lower() == category), found[0])
                for category, found in names.items()
            }
            self._classes |= set(self._raw_class)

    def problems(self, slot: Slot) -> list[Problem]:
        known = self._classes if self._raw_class is not None else {"vehicle"}
        return [*_class_problem(slot, known), *_id_problem(slot)]

    def write(self, slots: Sequence[Slot]) -> bytes:
        record = cast(dict[str, dict[object, dict[str, Any]]], load_dataset_yaml(self._text))
        root = cast(MappingNode, _YAML.compose(self._text, Loader=DatasetYamlLoader))
        places = [i for i, (key, _node) in enumerate(root.value) if key.value == "vehicles"]
        if not places:  # it comes from a merge key
            raise _mismatch("the entries of `vehicles`")
        at = places[-1]
        vehicles = cast(MappingNode, root.value[at][1])
        entries = list(record["vehicles"].values())
        old = [slot for slot in slots if slot.old is not None]
        merged = any(key.tag.endswith(":merge") for key, _node in vehicles.value)
        if merged or not len(vehicles.value) == len(entries) == len(old):
            raise _mismatch("the entries of `vehicles`")
        pairs: list[tuple[Node, Node]] = []
        for (key, node), entry, slot in zip(vehicles.value, entries, old, strict=True):
            if slot.new is not None:
                pairs.append((key, self._entry(node, entry["center"], slot)))
        for slot in slots:
            if slot.old is None and slot.new is not None and slot.new.track_id is not None:
                empty = MappingNode("tag:yaml.org,2002:map", [], flow_style=False)
                node = self._entry(empty, [0.0, 0.0, 0.0], slot)
                pairs.append((_node(int(slot.new.track_id)), node))
        flow = vehicles.flow_style if vehicles.value else False
        root.value[at] = (root.value[at][0], MappingNode(vehicles.tag, pairs, flow_style=flow))
        dumper = getattr(yaml, "CSafeDumper", yaml.SafeDumper)
        return str(_YAML.serialize(root, Dumper=dumper, allow_unicode=True)).encode("utf-8")

    def _entry(self, node: MappingNode, offset: Sequence[float], slot: Slot) -> MappingNode:
        new = slot.new
        if new is None or not slot.changed:
            return node
        mirror = Reflection("y")
        rotation = mirror.se3(new.box_from_rpy)
        values: dict[str, object] = {}
        if slot.moved("box_from_rpy"):
            roll, pitch, yaw = rpy_deg(rotation)
            about_x, about_y, about_z = self._signs
            values["angle"] = [roll * about_x, yaw * about_z, pitch * about_y]
        if slot.old is None:
            values["center"] = [0.0, 0.0, 0.0]
        if slot.moved("size_lwh"):
            values["extent"] = [size / 2.0 for size in new.size_lwh]
        if slot.moved("center") or slot.moved("box_from_rpy"):
            turned = rotation.apply((float(offset[0]), float(offset[1]), float(offset[2])))
            centre = mirror.point(new.center)
            values["location"] = [c - t for c, t in zip(centre, turned, strict=True)]
        if slot.moved("category") and self._raw_class is not None:
            values["obj_type"] = self._raw_class.get(new.category, new.category)
        pairs = [
            (key, _node(values.pop(key.value)) if key.value in values else value)
            for key, value in node.value
        ]
        pairs += [(_node(name), _node(value)) for name, value in values.items()]
        if slot.old is not None and slot.reshaped:
            own = {"angle", "center", "extent", "location"}
            own |= set() if self._raw_class is None else {"obj_type"}
            self.kept |= {str(key.value) for key, _value in pairs} - own
        # A new node: a YAML alias may use the recorded one for another box too.
        return MappingNode(node.tag, pairs, flow_style=node.flow_style)


def _node(value: object) -> Node:
    node = cast(Node, cast(Any, SafeRepresenter()).represent_data(value))
    if isinstance(node, SequenceNode):
        node.flow_style = False
    return node


# -- DAIR-V2X-C: a JSON list of labels with eight world corners ------------------------------

#: The classes of the release (docs/geometry/conventions.md, DAIR-15).
_DAIR_CLASSES = frozenset({"Car", "Truck", "Van", "Bus"})
#: Fields of a cooperative label that describe the box where it was. The release calls the 3D
#: ones not usable (DAIR-9), Coperceive reads none of them, and an old value beside new
#: corners would be wrong.
_DAIR_STALE = (
    "2d_box",
    "3d_dimensions",
    "3d_location",
    "alpha",
    "occluded_state",
    "rotation",
    "truncated_state",
)
#: The corners in the adapter's order, as signs along the box's length, width and height.
_RING = tuple((x, y, z) for z in (-1, 1) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)))


def _edge_ends() -> tuple[int, int, int]:
    """The corners at the other end of corner 0's edges: along the length, width and height."""
    x, y, z = _RING[0]
    return _RING.index((-x, y, z)), _RING.index((x, -y, z)), _RING.index((x, y, -z))


class _Dair(LabelEditor):
    def __init__(self, text: str, seen: frozenset[str]) -> None:
        super().__init__()
        self._labels = cast(list[dict[str, Any]], json.loads(text))
        self._classes = set(_DAIR_CLASSES | seen)

    def problems(self, slot: Slot) -> list[Problem]:
        out = _class_problem(slot, self._classes)
        out += _tilt_problem(slot, "the format's boxes are read with a heading only")
        if slot.new is not None and slot.old is None and slot.new.track_id is not None:
            out.append(("track id", "the format has no track id: ids are positions in the list"))
        return out

    def write(self, slots: Sequence[Slot]) -> bytes:
        old = [slot for slot in slots if slot.old is not None]
        if len(old) != len(self._labels):
            raise _mismatch("its list of labels")
        out: list[dict[str, Any]] = []
        for label, slot in zip(self._labels, old, strict=True):
            if slot.new is not None:
                out.append(self._changed(label, slot, slot.new) if slot.changed else label)
        for slot in slots:
            if slot.old is None and slot.new is not None:
                out.append({"type": slot.new.category, "world_8_points": _corners(slot.new)})
        return json.dumps(out, ensure_ascii=False).encode("utf-8")

    def _changed(self, label: dict[str, Any], slot: Slot, new: Annotation) -> dict[str, Any]:
        out = dict(label)
        if slot.moved("category"):
            out["type"] = new.category
        if slot.reshaped:
            assert slot.old is not None
            out["world_8_points"] = _moved_corners(label["world_8_points"], slot, slot.old, new)
            stale = {name for name in _DAIR_STALE if name in out}
            out.update(dict.fromkeys(stale))
            self.emptied |= stale
            self.kept |= set(out) - {"type", "world_8_points"} - stale
        return out


def _corners(box: Annotation) -> list[list[float]]:
    length, width, height = box.size_lwh
    placed = box.box_from_rpy.translation(*box.center)
    return [
        list(placed.apply((x * length / 2.0, y * width / 2.0, z * height / 2.0)))
        for x, y, z in _RING
    ]


def _moved_corners(
    raw: list[list[float]], slot: Slot, old: Annotation, new: Annotation
) -> list[list[float]]:
    """The recorded corners stretched along their own edges, turned about the vertical and
    moved with the box: their order stays, and so does what the adapter does not keep (a
    small tilt, corners that are not quite a box)."""
    corners = [(float(c[0]), float(c[1]), float(c[2])) for c in raw]
    centre = tuple(math.fsum(c[i] for c in corners) / 8.0 for i in range(3))
    arms = [_minus(c, (centre[0], centre[1], centre[2])) for c in corners]
    if slot.moved("size_lwh"):
        edges = [_minus(arms[i], arms[0]) for i in _edge_ends()]
        normals = [_cross(edges[i - 2], edges[i - 1]) for i in range(3)]
        factors = [b / a - 1.0 for a, b in zip(old.size_lwh, new.size_lwh, strict=True)]
        stretched: list[Vec3] = []
        for arm in arms:
            x, y, z = arm
            for edge, normal, factor in zip(edges, normals, factors, strict=True):
                along = factor * _dot(arm, normal) / _dot(edge, normal)
                x, y, z = x + along * edge[0], y + along * edge[1], z + along * edge[2]
            stretched.append((x, y, z))
        arms = stretched
    turn = SE3.identity()
    if slot.moved("box_from_rpy"):
        by = rpy_deg(new.box_from_rpy)[2] - rpy_deg(old.box_from_rpy)[2]
        turn = SE3.from_rpy_deg(0.0, 0.0, by)
    placed = turn.translation(*(new.center if slot.moved("center") else centre))
    return [[*placed.apply(arm), *c[3:]] for arm, c in zip(arms, raw, strict=True)]


def _minus(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


# -- Griffin: one line of fields per box; generic: one CSV row per box -----------------------


class _Griffin(LabelEditor):
    def __init__(self, text: str, spec: Manifest) -> None:
        super().__init__()
        boxes = spec.streams.boxes
        assert boxes is not None
        self._columns = boxes.variants
        self._end = "\r\n" if "\r\n" in text else "\n"
        lines = [line for line in text.splitlines() if line.strip()]
        self._lines = [(line, line.split()) for line in lines]
        # An added box is written without a visibility, and as a short line only in a file
        # that has no other kind.
        self._width = 9 if {len(row) for _line, row in self._lines} == {9} else 11

    def problems(self, slot: Slot) -> list[Problem]:
        out = _id_problem(slot)
        name = None if slot.new is None or not slot.moved("category") else slot.new.category
        if name is not None and name.split() != [name]:
            out.append(("class", f"class {name!r} is not one word"))
        width = self._width if slot.old is None else len(self._lines[slot.at][1])
        if width == 9:
            out += _tilt_problem(slot, "the line has 9 fields, without roll and pitch")
        return out

    def write(self, slots: Sequence[Slot]) -> bytes:
        old = [slot for slot in slots if slot.old is not None]
        if len(old) != len(self._lines):
            raise _mismatch("its lines")
        lines: list[str] = []
        for (line, row), slot in zip(self._lines, old, strict=True):
            if slot.new is not None:
                lines.append(self._line(slot, slot.new, row) if slot.changed else line)
                self.kept |= {"visibility"} if slot.reshaped and len(row) == 12 else set()
        for slot in slots:
            if slot.old is None and slot.new is not None:
                lines.append(self._line(slot, slot.new, [""] * self._width))
        return "".join(line + self._end for line in lines).encode("utf-8")

    def _line(self, slot: Slot, new: Annotation, row: list[str]) -> str:
        angles = zip(("roll", "pitch", "yaw"), rpy_deg(new.box_from_rpy), strict=True)
        cells = _cells(slot, new, zip(("cx", "cy", "cz"), new.center, strict=True), angles)
        columns = self._columns[len(row)]
        return " ".join(cells.get(name, was) for name, was in zip(columns, row, strict=True))


class _Csv(LabelEditor):
    def __init__(self, text: str, mirror: Reflection | None) -> None:
        super().__init__()
        self._mirror = mirror
        self._end = "\r\n" if "\r\n" in text else "\n"
        rows = list(csv.reader(io.StringIO(text, newline="")))
        self._header = rows[0] if rows else []  # an empty file reads as no boxes
        self._rows = [row for row in rows[1:] if row]
        # A name given twice: the reader takes the last column of that name.
        self._columns = {name: i for i, name in enumerate(self._header)}

    def problems(self, slot: Slot) -> list[Problem]:
        new = slot.new
        if new is None:
            return []
        absent = [name for name in _CSV_NEEDED if name not in self._columns]
        if absent:  # only in a file without boxes: the reader needs these for each
            return [("box", f"the header of the file has no {', '.join(absent)}")]
        out = _tilt_problem(slot, "the format gives a heading only")
        turned = slot.moved("box_from_rpy") and abs(self._yaw(new)) > math.degrees(TOLERANCE)
        named = slot.moved("category") and new.category != "unknown"
        for column, what, needed in (
            ("yaw_deg", "rotation", turned),
            ("category", "class", named),
            ("track_id", "track id", slot.old is None and new.track_id is not None),
        ):
            if needed and column not in self._columns:
                out.append((what, f"the file has no {column} column"))
        return out

    def _yaw(self, box: Annotation) -> float:
        rotation = box.box_from_rpy
        return rpy_deg(rotation if self._mirror is None else self._mirror.se3(rotation))[2]

    def write(self, slots: Sequence[Slot]) -> bytes:
        old = [slot for slot in slots if slot.old is not None]
        if len(old) != len(self._rows):
            raise _mismatch("its rows")
        out = [self._header]
        for row, slot in zip(self._rows, old, strict=True):
            if slot.new is not None:
                out.append(self._row(slot, slot.new, row) if slot.changed else row)
        for slot in slots:
            if slot.old is None and slot.new is not None:
                out.append(self._row(slot, slot.new, []))
        text = io.StringIO(newline="")
        csv.writer(text, lineterminator=self._end).writerows(out)
        return text.getvalue().encode("utf-8")

    def _row(self, slot: Slot, new: Annotation, row: list[str]) -> list[str]:
        out = row + [""] * (len(self._header) - len(row))
        centre = new.center if self._mirror is None else self._mirror.point(new.center)
        place = zip(("x", "y", "z"), centre, strict=True)
        cells = _cells(slot, new, place, [("yaw_deg", self._yaw(new))])
        if slot.old is None:
            cells["timestamp_us"] = str(new.time_us)
        else:
            self.kept |= set(self._columns) - _CSV_COLUMNS
        for name, value in cells.items():
            if name in self._columns:
                out[self._columns[name]] = value
        return out


_CSV_NEEDED = ("timestamp_us", "x", "y", "z", "length", "width", "height")
_CSV_COLUMNS = frozenset({*_CSV_NEEDED, "track_id", "category", "yaw_deg"})


def _cells(
    slot: Slot,
    new: Annotation,
    place: Iterable[tuple[str, float]],
    turn: Iterable[tuple[str, float]],
) -> dict[str, str]:
    """The cells of a line or row that have to be written, by column name."""
    numbers: dict[str, float] = {}
    if slot.moved("center"):
        numbers.update(place)
    if slot.moved("size_lwh"):
        numbers.update(zip(("length", "width", "height"), new.size_lwh, strict=True))
    if slot.moved("box_from_rpy"):
        numbers.update(turn)
    cells = {name: repr(value) for name, value in numbers.items()}
    if slot.moved("category"):
        cells["category"] = new.category
    if slot.old is None and new.track_id is not None:
        cells["track_id"] = new.track_id
    return cells
