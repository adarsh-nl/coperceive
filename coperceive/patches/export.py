# SPDX-License-Identifier: Apache-2.0
"""Export a scene's corrected labels in the dataset's own label format.

:func:`export_labels` reads the raw label files of one scene (read-only), applies the patch
to the prepared scene, and writes every label file of the scene again, by its original
relative name, into a new folder with a small manifest. The raw boxes are first compared
with the prepared scene's, so an edit can only reach the box it was made for. Before the
folder gets its name, the written files are read back with the same adapter and compared
with the patched boxes. What a format cannot hold is refused, or with ``leave_out`` left out
and listed. :func:`check_labels` gives the same result and refusals before anything is
written. ``label_formats`` knows the formats.
"""

from __future__ import annotations

import json
import math
import os
import shutil
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Protocol, cast

import yaml

from coperceive import __version__
from coperceive.adapters.build import LabelFile
from coperceive.adapters.generic import GenericAdapter
from coperceive.adapters.registry import resolve_adapter
from coperceive.adapters.spec import builtin_manifest_path, load_manifest
from coperceive.errors import CoperceiveError
from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.patches.apply import apply_patch_with_keys
from coperceive.patches.files import check_new_folder
from coperceive.patches.format import BoxKey, Patch, PatchError, counted, row_digest
from coperceive.patches.label_formats import (
    LABEL_FORMATS,
    TOLERANCE,
    LabelEditor,
    Slot,
    open_labels,
    unit,
)
from coperceive.patches.propagate import in_world, pose_at
from coperceive.seen_by import adapter_name
from coperceive.store import read_scene

FORMAT = "coperceive-label-export"
FORMAT_VERSION = 1
#: The manifest's name in the export folder.
MANIFEST = "coperceive-label-export.json"
_READ_ERRORS = (CoperceiveError, OSError, ValueError, TypeError, KeyError, yaml.YAMLError)


class _LabelSource(Protocol):
    def labels(
        self,
        raw_root: Path,
        scene_id: str,
        params: Mapping[str, str],
        *,
        overlay: Path | None = None,
    ) -> tuple[LabelFile, ...]: ...


@dataclass(frozen=True)
class FileCounts:
    """What became of the boxes of one label file. ``left_out`` counts the edits, or parts of
    edits, that belong in this file and that its format cannot hold."""

    path: str
    agent_id: str
    kept: int
    changed: int
    added: int
    deleted: int
    left_out: int


@dataclass(frozen=True)
class LeftOut:
    """A part of the patch that the export does not hold. ``what`` is ``box`` (an added box
    is not in the export), ``class``, ``rotation`` or ``track id`` (the box is, without it)."""

    agent_id: str
    time_us: int
    box: str
    what: str
    reason: str

    def __str__(self) -> str:
        return f"agent {self.agent_id} at {self.time_us} us, {self.box}: {self.what}: {self.reason}"


@dataclass(frozen=True)
class LabelExport:
    """The result, which is also the manifest. ``fields_kept`` and ``fields_emptied`` name the
    other fields that a change may have made untrue: kept as recorded, or set to null."""

    dataset: str
    scene_id: str
    params: dict[str, str]
    patch: dict[str, str]
    files: tuple[FileCounts, ...]
    left_out: tuple[LeftOut, ...]
    fields_kept: tuple[str, ...]
    fields_emptied: tuple[str, ...]
    keyframe_marks_not_written: int

    def total(self, count: str) -> int:
        return sum(int(getattr(file, count)) for file in self.files)

    def to_json(self) -> dict[str, object]:
        head = {"format": FORMAT, "format_version": FORMAT_VERSION}
        return {**head, "coperceive_version": __version__, **asdict(self)}


@dataclass
class _File:
    labels: LabelFile
    editor: LabelEditor
    data: bytes
    slots: list[Slot]
    left_out: int = 0

    def counts(self) -> FileCounts:
        old = [slot for slot in self.slots if slot.old is not None]
        deleted = sum(1 for slot in old if slot.new is None)
        changed = sum(1 for slot in old if slot.new is not None and slot.changed)
        return FileCounts(
            path=self.labels.path,
            agent_id=self.labels.agent_id,
            kept=len(old) - deleted - changed,
            changed=changed,
            added=len(self.slots) - len(old),
            deleted=deleted,
            left_out=self.left_out,
        )

    @property
    def edited(self) -> bool:
        return any(slot.old is None or slot.new is None or slot.changed for slot in self.slots)


@dataclass(frozen=True)
class _Ready:
    """An export before its first write: the result, the files by name, and the check that a
    folder that holds them reads back as the patched boxes."""

    result: LabelExport
    files: dict[str, bytes]
    check: Callable[[Path], None]


def export_labels(
    scene_folder: Path,
    patch: Patch,
    raw_root: Path,
    out: Path,
    *,
    patch_sha256: str,
    params: Mapping[str, str] | None = None,
    leave_out: bool = False,
) -> LabelExport:
    """Write the labels of the prepared scene in ``scene_folder``, with ``patch`` applied, in
    the format of the raw dataset ``raw_root`` into the new folder ``out``.

    ``params`` are the adapter's (``split``, ``subset``), where the scene does not record
    them. ``patch_sha256`` is the digest of the patch file, for the manifest. Raises
    :class:`PatchError` and leaves no folder ``out`` when anything does not fit; with
    ``leave_out`` what the format cannot hold is left out and listed in the result instead.
    """
    ready = _prepare(scene_folder, patch, raw_root, out, patch_sha256, params or {}, leave_out)
    text = json.dumps(ready.result.to_json(), indent=2, ensure_ascii=False) + "\n"
    _publish(out, ready.files, text, ready.check)
    return ready.result


def check_labels(
    scene_folder: Path,
    patch: Patch,
    raw_root: Path,
    out: Path,
    *,
    patch_sha256: str,
    params: Mapping[str, str] | None = None,
) -> LabelExport:
    """The result :func:`export_labels` with ``leave_out`` would have now. Nothing is written;
    what it refuses before its first write is refused here with the same words."""
    return _prepare(scene_folder, patch, raw_root, out, patch_sha256, params or {}, True).result


def label_dataset(scene_folder: Path) -> str:
    """The dataset a prepared scene is from, refused when its label format cannot be written."""
    dataset = adapter_name(scene_folder)
    if dataset not in LABEL_FORMATS:
        origin = "does not record" if dataset is None else f"is from {dataset!r}, not from"
        raise PatchError(
            f"the scene in {scene_folder} {origin} one of the datasets whose label format can "
            f"be written ({', '.join(LABEL_FORMATS)}). `coperceive patches apply` writes a "
            "corrected prepared scene for any dataset."
        )
    return dataset


def _prepare(
    scene_folder: Path,
    patch: Patch,
    raw_root: Path,
    out: Path,
    patch_sha256: str,
    params: Mapping[str, str],
    leave_out: bool,
) -> _Ready:
    """Everything :func:`export_labels` does before it writes."""
    dataset = label_dataset(scene_folder)
    if not raw_root.is_dir():
        raise PatchError(f"{raw_root} is not a folder. Point --raw at the raw dataset.")
    check_new_folder(scene_folder, raw_root, out)
    scene = read_scene(scene_folder, points=False)
    patched, keys = apply_patch_with_keys(scene, patch)
    known = _params(dataset, scene, params)
    source = cast(_LabelSource, resolve_adapter(dataset))
    try:
        labels = source.labels(raw_root, scene.scene_id, known)
        _same_boxes(scene, labels)
        files = _open(dataset, raw_root, labels, scene)
    except PatchError:
        raise
    except _READ_ERRORS as error:
        raise PatchError(
            f"cannot read the labels of scene {scene.scene_id!r} in {raw_root} "
            f"({type(error).__name__}: {error}). Point --raw at the folder the scene was "
            "prepared from, with the same --param values."
        ) from None
    for folder in _linked_folders(raw_root, labels):
        check_new_folder(scene_folder, folder, out)
    _place(scene, patched.scene.annotations, keys, files)
    problems = _settle(dataset, scene, patched.scene.annotations, keys, files)
    if problems and not leave_out:
        listed = "\n".join(f"  {problem}" for problem in problems)
        raise PatchError(
            f"the {dataset} label format cannot hold "
            f"{counted(len(problems), 'part', 'parts')} of patch {patch.patch_id}:\n{listed}\n"
            "Nothing was written. Change the patch, or export with --leave-out: these are then "
            "left out and listed."
        )
    _no_shared_file(files)
    written: dict[str, bytes] = {}
    for file in files:
        try:
            data = file.editor.write(file.slots) if file.edited else file.data
        except PatchError as error:
            raise PatchError(f"{file.labels.path}: {error}") from None
        except ArithmeticError:
            raise PatchError(
                f"cannot resize a box in {file.labels.path}: its recorded box is flat. Delete "
                "the box in the patch and add a new one."
            ) from None
        written[_relative(file.labels.path)] = data
    result = LabelExport(
        dataset=dataset,
        scene_id=scene.scene_id,
        params=known,
        patch={
            "patch_id": patch.patch_id,
            "sha256": patch_sha256,
            "scene_annotations_sha256": patch.annotations_sha256,
        },
        files=tuple(file.counts() for file in files),
        left_out=tuple(problems),
        fields_kept=tuple(sorted({name for file in files for name in file.editor.kept})),
        fields_emptied=tuple(sorted({name for file in files for name in file.editor.emptied})),
        keyframe_marks_not_written=len(patched.keyframes),
    )

    def check(folder: Path) -> None:
        try:
            back = source.labels(raw_root, scene.scene_id, known, overlay=folder)
        except _READ_ERRORS as error:
            raise PatchError(f"the written labels cannot be read back ({error})") from None
        _read_back(files, back, ids=LABEL_FORMATS[dataset].holds_ids)

    return _Ready(result, written, check)


def label_params(dataset: str, scene: Scene) -> dict[str, str | None]:
    """The names of the adapter's parameters, each with the value the scene's agents record."""
    if dataset in ("generic", "dair-v2x-c"):
        names = () if dataset == "generic" else ("split",)
    else:
        names = tuple(load_manifest(builtin_manifest_path(dataset)).params)
    recorded = dict(scene.agents[0].platform) if scene.agents else {}
    return {name: recorded.get(name) for name in names}


def _params(dataset: str, scene: Scene, given: Mapping[str, str]) -> dict[str, str]:
    """The adapter's parameters: as given, else as the scene's agents record them."""
    names = label_params(dataset, scene)
    unknown = sorted(set(given) - set(names))
    if unknown:
        allowed = f"its parameters: {', '.join(names)}" if names else "it has none"
        raise PatchError(f"{dataset} has no parameter {unknown[0]!r} ({allowed}).")
    found = {name: given.get(name, recorded) for name, recorded in names.items()}
    missing = [name for name, value in found.items() if value is None]
    if missing:
        raise PatchError(
            f"the scene does not record the {dataset} parameter {missing[0]!r}. Give the value "
            f"it was prepared with: --param {missing[0]}=VALUE."
        )
    return {name: value for name, value in found.items() if value is not None}


def _angle(a: Annotation, b: Annotation) -> float:
    turn = a.box_from_rpy.inverse().compose(b.box_from_rpy)
    return 2.0 * math.atan2(math.hypot(turn.qx, turn.qy, turn.qz), abs(turn.qw))


def _difference(want: Annotation, got: Annotation, *, ids: bool) -> str | None:
    """The first thing in which ``got`` is not ``want``, or None."""
    names = {"agent_id": "agent", "time_us": "time", "category": "class", "frame": "frame"}
    names["visibility"] = "visibility"
    for name, what in {**names, **({"track_id": "track id"} if ids else {})}.items():
        if getattr(want, name) != getattr(got, name):
            return what
    for name, what in (("center", "centre"), ("size_lwh", "size")):
        if math.dist(getattr(want, name), getattr(got, name)) > TOLERANCE:
            return what
    return "rotation" if _angle(want, got) > TOLERANCE else None


def _same_boxes(scene: Scene, labels: Sequence[LabelFile]) -> None:
    """Refuse raw labels that are not the ones the scene was prepared from."""
    raw = [box for file in labels for box in file.boxes]
    reason = None
    if len(raw) != len(scene.annotations):
        there = counted(len(raw), "box", "boxes")
        reason = f"the raw files hold {there}, the scene {len(scene.annotations)}"
    for number, (own, other) in enumerate(zip(scene.annotations, raw, strict=False), start=1):
        what = _difference(own, other, ids=True)
        if reason is None and what is not None:
            reason = f"box {number} of the scene has another {what} in the raw files"
    if reason is not None:
        raise PatchError(
            f"the raw labels are not the ones scene {scene.scene_id!r} was prepared from: "
            f"{reason}. Point --raw at the folder the scene was prepared from, or prepare the "
            "scene again and start a new patch."
        )


def _open(dataset: str, raw_root: Path, labels: Sequence[LabelFile], scene: Scene) -> list[_File]:
    seen = frozenset(box.category for box in scene.annotations)
    left = False
    if dataset == "generic":
        left = GenericAdapter().validate(raw_root)["handedness"] == "left"
    boxes = iter(scene.annotations)
    files: list[_File] = []
    for file in labels:
        data = (raw_root / _relative(file.path)).read_bytes()
        slots = [Slot(next(boxes), None, at) for at in range(len(file.boxes))]
        files.append(_File(file, open_labels(dataset, data, seen, left), data, slots))
    return files


def _relative(name: str) -> str:
    """A label file's name, refused when it would lead out of the export folder."""
    if PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts:
        raise PatchError(f"the label file name {name!r} leads out of the dataset's folder.")
    return name


def _linked_folders(raw_root: Path, labels: Sequence[LabelFile]) -> list[Path]:
    """The links inside ``raw_root`` on the way to its label files: they lead to raw data too."""
    ways = {way for file in labels for way in (raw_root / file.path).parents}
    return sorted(way for way in ways if raw_root in way.parents and way.is_symlink())


def _place(
    scene: Scene, patched: Sequence[Annotation], keys: Sequence[BoxKey], files: Sequence[_File]
) -> None:
    """Give each recorded box its new state. The patched boxes keep the scene's order, and an
    edit never names one of several identical rows, so one walk finds every box."""
    slots = [slot for file in files for slot in file.slots]
    rows = iter(zip(slots, scene.annotations, strict=True))
    for box, key in zip(patched, keys, strict=True):
        if key.row is None:
            continue
        slot, own = next(rows)
        while row_digest(own) != key.row:
            slot, own = next(rows)
        if box.box_from_rpy != own.box_from_rpy:
            box = replace(box, box_from_rpy=unit(box.box_from_rpy))
        slot.new = box


def _settle(
    dataset: str,
    scene: Scene,
    patched: Sequence[Annotation],
    keys: Sequence[BoxKey],
    files: Sequence[_File],
) -> list[LeftOut]:
    """Add the new boxes to their files, take out what a file cannot hold, and list that."""
    out: list[LeftOut] = []
    by_place = {(file.labels.agent_id, time): file for file in files for time in file.labels.times}
    for file in files:
        for slot in file.slots:
            if slot.new is None or not slot.changed or slot.old is None:
                continue
            new, old = slot.new, slot.old
            for what, reason in file.editor.problems(slot):
                if what == "class":
                    new = replace(new, category=old.category)
                else:
                    new = replace(new, box_from_rpy=old.box_from_rpy)
                file.left_out += 1
                out.append(_left(old, f"box with row {row_digest(old)}", what, reason))
            slot.new = new
    for box, key in zip(patched, keys, strict=True):
        if key.added_by is None:
            continue
        name = f"box added by edit {key.added_by}"
        file = by_place.get((box.agent_id, box.time_us))
        if file is None:
            reason = "the dataset has no label file for this agent at this time"
            out.append(_left(box, name, "box", reason))
            continue
        placed = _in_frame(scene, box, LABEL_FORMATS[dataset].frame)
        if placed is None:
            file.left_out += 1
            reason = "the agent has no pose at this time to place the box in its file's frame"
            out.append(_left(box, name, "box", reason))
            continue
        slot = Slot(None, placed)
        problems = file.editor.problems(slot)
        file.left_out += 1 if problems else 0
        whole = any(what != "track id" for what, _reason in problems)
        if problems:
            what = "box" if whole else "track id"
            out.append(_left(box, name, what, "; ".join(reason for _what, reason in problems)))
            slot.new = replace(placed, track_id=None)
        if not whole:
            file.slots.append(slot)
    return out


def _left(box: Annotation, name: str, what: str, reason: str) -> LeftOut:
    return LeftOut(box.agent_id, box.time_us, name, what, reason)


def _in_frame(scene: Scene, box: Annotation, frame: BoxFrame) -> Annotation | None:
    """An added box in the frame of its label file. None when a pose it needs is missing."""
    if box.frame is not frame:
        world = in_world(scene, box)
        if world is None:
            return None
        box = world
        if frame is BoxFrame.BODY:
            agent = next(agent for agent in scene.agents if agent.agent_id == box.agent_id)
            pose = pose_at(agent, box.time_us)
            if pose is None:
                return None
            body = pose.world_from_body.inverse()
            turned = body.compose(unit(box.box_from_rpy)).translation(0.0, 0.0, 0.0)
            box = replace(box, center=body.apply(box.center), box_from_rpy=turned, frame=frame)
    return replace(box, box_from_rpy=unit(box.box_from_rpy))


def _no_shared_file(files: Sequence[_File]) -> None:
    """Two agents of a generic scene may name one box file; an edit would then reach both."""
    names = Counter(file.labels.path for file in files)
    for file in files:
        if file.edited and names[file.labels.path] > 1:
            raise PatchError(
                f"{file.labels.path} holds the boxes of more than one agent, so a change for "
                f"agent {file.labels.agent_id} would change the others' boxes too. Give each "
                "agent its own box file in scene.yaml, and prepare the scene again."
            )


def _read_back(files: Sequence[_File], back: Sequence[LabelFile], *, ids: bool) -> None:
    """Refuse an export that the adapter does not read as the patched boxes."""
    if [file.labels.path for file in files] != [file.path for file in back]:
        raise PatchError("the written label files are not read back as the scene's files")
    for file, read in zip(files, back, strict=True):
        want = [slot.new for slot in file.slots if slot.new is not None]
        if len(want) != len(read.boxes):
            raise PatchError(f"{read.path} reads back {len(read.boxes)} boxes, not {len(want)}")
        for number, (box, got) in enumerate(zip(want, read.boxes, strict=True), start=1):
            what = _difference(box, got, ids=ids)
            if what is not None:
                raise PatchError(f"box {number} of {read.path} reads back with another {what}")


def _publish(
    out: Path, files: Mapping[str, bytes], manifest: str, check: Callable[[Path], None]
) -> None:
    """Write the files into a folder beside ``out``, check them, and only then give the
    folder its name, so that a folder ``out`` is always whole."""
    partial = out.with_name(f".{out.name}.partial")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise PatchError(
            f"cannot create {out.parent} ({error}). Choose a folder that can be written to."
        ) from None
    try:
        partial.mkdir()
    except FileExistsError:
        raise PatchError(
            f"{partial} exists: another export to {out} is running, or one stopped part way "
            "and left it. If none is running, delete that folder and try again."
        ) from None
    except OSError as error:
        raise PatchError(
            f"cannot create {partial} ({error}). Choose a folder that can be written to."
        ) from None
    try:
        for name, data in files.items():
            path = partial / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        try:
            check(partial)
        except PatchError as error:
            raise PatchError(
                f"{error}. The export was discarded and nothing else was changed. This is a "
                "fault of the export, not of the patch: please report it."
            ) from None
        with (partial / MANIFEST).open("x", encoding="utf-8") as handle:
            handle.write(manifest)
        if os.path.lexists(out):
            raise PatchError(f"{out} was created by something else meanwhile. Choose another name.")
        partial.rename(out)
    except OSError as error:
        shutil.rmtree(partial, ignore_errors=True)  # the folder this call created
        raise PatchError(f"cannot write the labels to {out} ({error}). Nothing was kept.") from None
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
