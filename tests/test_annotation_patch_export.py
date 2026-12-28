# SPDX-License-Identifier: Apache-2.0
"""``patches export``: corrected labels in each dataset's own format, read back again."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import pkgutil
import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive import cli
from coperceive.adapters.build import SceneRef
from coperceive.adapters.ingest import ingest
from coperceive.adapters.readers.numpy_yaml import load_dataset_yaml
from coperceive.adapters.registry import list_adapters, resolve_adapter
from coperceive.model import Annotation, BoxFrame, Scene
from coperceive.patches.apply import apply_patch
from coperceive.patches.export import MANIFEST, LabelExport, export_labels
from coperceive.patches.format import (
    PATCHES_DIR,
    Patch,
    PatchError,
    load_patch,
    new_patch,
    row_digest,
)
from coperceive.patches.label_formats import LABEL_FORMATS, TOLERANCE, format_table
from coperceive.patches.propagate import in_world, propagate_to_agent, rpy_deg
from coperceive.se3 import SE3
from coperceive.store import read_scene

from tests.label_releases import NOTE, NOTE_KEY, RELEASES, Release, dair_corners

ROOT = Path(__file__).resolve().parent.parent
SHELLY = " 'q' \"d\" $HOME `x` \u00fc"
TILT = {"opv2v", "v2xset", "v2v4real", "v2x-real", "griffin"}


@dataclass(frozen=True)
class Case:
    release: Release
    scenes: Path
    folder: Path
    scene: Scene

    def sample(self, agent: int, index: int) -> list[Annotation]:
        """The boxes of one agent at its ``index``-th labelled time."""
        name = self.scene.agents[agent].agent_id
        boxes = [box for box in self.scene.annotations if box.agent_id == name]
        times = sorted({box.time_us for box in boxes})
        return [box for box in boxes if box.time_us == times[index]]

    def patch(self, *edits: dict[str, Any]) -> Patch:
        return load_patch(self.document(*edits))

    def document(self, *edits: dict[str, Any]) -> dict[str, object]:
        document = new_patch(self.scene, "review-1")
        log = [{"id": f"e{i}", "entry": "edit", **e} for i, e in enumerate(edits, start=1)]
        return {**document, "log": log}

    def export(self, out: Path, *edits: dict[str, Any], leave_out: bool = False) -> LabelExport:
        return export_labels(
            self.folder,
            self.patch(*edits),
            self.release.root,
            out,
            patch_sha256="0" * 64,
            params=self.given,
            leave_out=leave_out,
        )

    @property
    def given(self) -> dict[str, str]:
        """DAIR-V2X-C scenes do not record their split; the others record what they need."""
        return self.release.params if self.release.adapter == "dair-v2x-c" else {}

    def with_labels(self, out: Path, copy: Path) -> Scene:
        """A copy of the raw dataset with the exported files, read whole by the adapter."""
        shutil.copytree(self.release.root, copy)
        for path in out.rglob("*"):
            if path.is_file() and path.name != MANIFEST:
                target = copy / path.relative_to(out)
                assert target.is_file(), "an export holds only files the dataset has"
                shutil.copyfile(path, target)
        adapter = resolve_adapter(self.release.adapter)
        return adapter.load(copy, self.ref(copy))

    def ref(self, root: Path) -> SceneRef:
        refs = resolve_adapter(self.release.adapter).scenes(root, self.release.params)
        return next(ref for ref in refs if ref.scene_id == self.release.scene_id)


def _case(tmp_path: Path, name: str, change: Callable[[Path], None] | None = None) -> Case:
    """A raw dataset, changed by ``change`` where given, and its prepared scene."""
    root = tmp_path / "raw"
    root.mkdir(parents=True)
    release = RELEASES[name](root)
    if change is not None:
        change(root)
    scenes = tmp_path / "scenes"
    ingest(resolve_adapter(release.adapter), root, scenes, params=release.params, workers=1)
    folder = scenes / release.scene_id
    return Case(release, scenes, folder, read_scene(folder, points=False))


def _on(box: Annotation, op: str, **fields: object) -> dict[str, Any]:
    key = {"agent_id": box.agent_id, "time_us": box.time_us, "box": {"row": row_digest(box)}}
    return {"op": op, **key, **fields}


def _quaternion(rotation: SE3) -> list[float]:
    return [rotation.qw, rotation.qx, rotation.qy, rotation.qz]


def _add(box: Annotation, track_id: str | None, **fields: object) -> dict[str, Any]:
    return {
        "op": "add",
        "agent_id": box.agent_id,
        "time_us": box.time_us,
        "frame": box.frame.value,
        "track_id": track_id,
        "category": box.category,
        "center": list(box.center),
        "rotation": _quaternion(box.box_from_rpy),
        "size_lwh": list(box.size_lwh),
        **fields,
    }


def _world(scene: Scene, box: Annotation) -> Annotation:
    placed = in_world(scene, box)
    assert placed is not None
    return placed


def _corners(box: Annotation) -> list[tuple[float, float, float]]:
    place = box.box_from_rpy.translation(*box.center)
    half = [size / 2.0 for size in box.size_lwh]
    signs = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    return [place.apply((x * half[0], y * half[1], z * half[2])) for x, y, z in signs]


def _grouped(scene: Scene) -> dict[tuple[str, int], list[Annotation]]:
    out: dict[tuple[str, int], list[Annotation]] = {}
    for box in scene.annotations:
        out.setdefault((box.agent_id, box.time_us), []).append(box)
    return out


def _assert_same_boxes(want: Scene, got: Scene, *, ids: bool) -> None:
    """Every corner of every box within the stated tolerance (and its rounding), in the world."""
    left, right = _grouped(want), _grouped(got)
    assert {key: len(boxes) for key, boxes in left.items()} == {
        key: len(boxes) for key, boxes in right.items()
    }
    for key, boxes in left.items():
        for own, other in zip(boxes, right[key], strict=True):
            assert own.category == other.category
            assert own.visibility == other.visibility
            if ids:
                assert own.track_id == other.track_id
            pairs = zip(_corners(_world(want, own)), _corners(_world(got, other)), strict=True)
            assert max(math.dist(a, b) for a, b in pairs) < 2 * TOLERANCE


def _hashes(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def _every_kind_of_edit(case: Case) -> list[dict[str, Any]]:
    """A move, a rotation past half a turn, a resize, both on one box, a delete, an added
    box and one propagated from another agent, at two times."""
    tilts = case.release.adapter in TILT
    first, second = case.sample(0, 0), case.sample(0, 1)
    ids = case.release.adapter != "dair-v2x-c"
    moved = _world(case.scene, first[0])
    x, y, z = moved.center
    turned = SE3.from_rpy_deg(4.0 if tilts else 0.0, -3.0 if tilts else 0.0, 179.99999)
    past = SE3.from_rpy_deg(0.0, 0.0, -179.5)
    new = replace(moved, center=(x + 9.0, y - 6.5, z + 0.25), box_from_rpy=turned)
    edits = [
        _on(first[0], "set_center", frame="world", center=[x + 0.7, y - 0.4, z + 0.1]),
        _on(first[1], "set_rotation", frame=first[1].frame.value, rotation=_quaternion(turned)),
        _on(second[0], "set_size", size_lwh=[3.21, 1.23, 1.11]),
        _on(second[0], "set_rotation", frame=second[0].frame.value, rotation=_quaternion(past)),
        _on(second[1], "delete"),
        _add(new, "9001" if ids else None, category=first[1].category),
    ]
    if ids:
        other = case.scene.agents[1].agent_id
        carried = propagate_to_agent(case.scene, first[2], other).body
        assert carried is not None
        edits.append(_add(carried, "9002"))
    else:  # one shared list on one agent: the same box, carried to the other time
        edits.append(_add(replace(first[2], time_us=second[0].time_us), None))
    return edits


# --- the round trip -------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(RELEASES))
def test_exported_labels_read_back_as_the_patched_boxes(name: str, tmp_path: Path) -> None:
    case = _case(tmp_path, name)
    edits = _every_kind_of_edit(case)
    raw, prepared, out = _hashes(case.release.root), _hashes(case.scenes), tmp_path / "out"

    result = case.export(out, *edits)

    want = apply_patch(case.scene, case.patch(*edits)).scene
    got = case.with_labels(out, tmp_path / "corrected")
    _assert_same_boxes(want, got, ids=case.release.adapter != "dair-v2x-c")
    totals = {what: result.total(what) for what in ("changed", "added", "deleted", "left_out")}
    assert totals == {"changed": 3, "added": 2, "deleted": 1, "left_out": 0}
    assert result.total("kept") == len(case.scene.annotations) - 4
    # Everything else the adapter reads is as before, also from the files that hold both.
    before = resolve_adapter(case.release.adapter).load(
        case.release.root, case.ref(case.release.root)
    )
    assert (got.agents, got.sensors) == (before.agents, before.sensors)
    assert _hashes(case.release.root) == raw and _hashes(case.scenes) == prepared
    # The manifest is the result, names the files relative to the dataset, and no folder.
    written = (out / MANIFEST).read_text(encoding="utf-8")
    assert json.loads(written) == json.loads(json.dumps(result.to_json()))
    assert str(tmp_path) not in written
    files = {file.path for file in result.files}
    assert {path for path in _hashes(out)} == files | {MANIFEST}
    assert files <= set(raw)
    for file in result.files:  # a file without an edit is the original, byte for byte
        if file.changed + file.added + file.deleted == 0:
            assert _hashes(out)[file.path] == raw[file.path]


@pytest.mark.parametrize("name", list(RELEASES))
def test_a_box_accepted_from_a_run_is_exported_like_any_other(name: str, tmp_path: Path) -> None:
    case = _case(tmp_path, name)
    box = case.sample(0, 0)[0]
    x, y, z = box.center
    ids = LABEL_FORMATS[case.release.adapter].holds_ids
    added = _add(replace(box, center=(x + 9.0, y, z)), "9001" if ids else None)
    prediction = {
        "run_id": "det-v1",
        "model": "my detector 1.0",
        "agent_id": box.agent_id,
        "source": "fused",
        "boxes_sha256": "0" * 64,
        "row": 12,
        "score": 0.83,
    }
    plain = case.export(tmp_path / "plain", added)
    accepted = case.export(tmp_path / "accepted", {**added, "prediction": prediction})
    assert plain.total("added") == accepted.total("added") == 1 and accepted.left_out == ()
    assert _hashes(tmp_path / "plain") == _hashes(tmp_path / "accepted")


@pytest.mark.parametrize("name", list(RELEASES))
def test_an_empty_patch_exports_the_recorded_files(name: str, tmp_path: Path) -> None:
    case = _case(tmp_path, name)
    result = case.export(tmp_path / "out")
    exported, raw = _hashes(tmp_path / "out"), _hashes(case.release.root)
    del exported[MANIFEST]
    assert exported == {file.path: raw[file.path] for file in result.files}
    assert result.total("kept") == len(case.scene.annotations)


# --- what stays as recorded -----------------------------------------------------------------


@pytest.mark.parametrize("name", ["opv2v", "v2v4real", "v2x-real"])
def test_yaml_labels_keep_every_value_no_edit_touched(name: str, tmp_path: Path) -> None:
    case = _case(tmp_path, name)
    box, other, third = case.sample(0, 0)
    out = tmp_path / "out"
    result = case.export(
        out,
        _on(box, "set_center", frame=box.frame.value, center=[1.0, 2.0, 3.0]),
        _on(other, "set_size", size_lwh=[4.0, 2.0, 1.0]),
        _on(third, "delete"),
    )
    path = next(file.path for file in result.files if file.changed)
    text = (out / path).read_text(encoding="utf-8")
    old = cast(dict[str, Any], load_dataset_yaml((case.release.root / path).read_text("utf-8")))
    new = cast(dict[str, Any], load_dataset_yaml(text))
    changed, resized = new["vehicles"].pop(7), new["vehicles"].pop(21)
    was, before = old["vehicles"].pop(7), old["vehicles"].pop(21)
    assert old["vehicles"].pop(300) and new == old
    # A moved box keeps its angle and size; a resized one its place.
    assert {**changed, "location": None} == {**was, "location": None}
    assert resized == {**before, "extent": [2.0, 1.0, 0.5]}
    if name == "v2v4real":  # numpy's own tags are still there, not turned into plain numbers
        assert "numpy" in text.split("gps:")[1].split("lidar_pose:")[0]
    kept = {"opv2v": ("speed",), "v2v4real": ("ass_id", "obj_type", "speed")}
    assert result.fields_kept == kept.get(name, ("speed",))


def test_a_left_handed_source_gets_the_reflected_numbers(tmp_path: Path) -> None:
    """Worked by hand: scene y is minus the file's y, so scene yaw and roll are minus the
    file's; the centre is ``location`` plus ``center`` turned by the box."""
    case = _case(tmp_path, "opv2v")
    box = case.sample(0, 0)[1]  # location (16.5, 22, 0.1), center (0, 0, 0.8)
    assert box.center == pytest.approx((16.5, -22.0, 0.9))
    quarter = SE3.from_rpy_deg(0.0, 0.0, 90.0)
    new = replace(box, center=(1.0, 2.0, 3.0), box_from_rpy=SE3.from_rpy_deg(10.0, 0.0, 30.0))
    result = case.export(
        tmp_path / "out",
        _on(box, "set_center", frame="world", center=[17.5, -20.0, 0.9]),
        _on(box, "set_rotation", frame="world", rotation=_quaternion(quarter)),
        _add(new, "5", size_lwh=[4.0, 2.0, 1.0]),
    )
    path = next(file.path for file in result.files if file.changed)
    record = cast(dict[str, Any], load_dataset_yaml((tmp_path / "out" / path).read_text("utf-8")))
    entry, added = record["vehicles"][21], record["vehicles"][5]
    assert entry["location"] == pytest.approx([17.5, 20.0, 0.1])
    assert entry["angle"] == pytest.approx([0.0, -90.0, 0.0])
    assert added["location"] == pytest.approx([1.0, -2.0, 3.0])
    # The manifest of the adapter negates roll and pitch once more (its ``signs``).
    assert added["angle"] == pytest.approx([10.0, -30.0, 0.0])
    assert added["extent"] == [2.0, 1.0, 0.5] and added["center"] == [0.0, 0.0, 0.0]
    assert sorted(added) == ["angle", "center", "extent", "location"]  # no invented speed


def test_dair_labels_keep_their_corners_order_and_empty_what_became_untrue(tmp_path: Path) -> None:
    case = _case(tmp_path, "dair-v2x-c")
    first, second = case.sample(0, 0)[:2]
    x, y, z = first.center
    length, width, height = second.size_lwh
    result = case.export(
        tmp_path / "out",
        _on(first, "set_center", frame="world", center=[x + 1.0, y - 2.0, z + 0.5]),
        _on(second, "set_size", size_lwh=[length * 2.0, width, height]),
    )
    path = next(file.path for file in result.files if file.changed)
    assert path.startswith("DAIR-V2X-C_Complemented_Anno/")  # the file the adapter reads
    old = json.loads((case.release.root / path).read_text("utf-8"))
    new = json.loads((tmp_path / "out" / path).read_text("utf-8"))
    assert new[2:] == old[2:]
    for was, now in zip(old[0]["world_8_points"], new[0]["world_8_points"], strict=True):
        assert now == pytest.approx([was[0] + 1.0, was[1] - 2.0, was[2] + 0.5], abs=1e-8)
    corners, recorded = new[1]["world_8_points"], old[1]["world_8_points"]
    assert math.dist(corners[0], corners[1]) == pytest.approx(2.0 * length)
    assert math.dist(corners[0], corners[3]) == pytest.approx(width)
    assert [sum(c[i] for c in corners) for i in range(3)] == pytest.approx(
        [sum(c[i] for c in recorded) for i in range(3)]
    )
    for label in new[:2]:
        assert label["system_error_offset"] == {"delta_x": 0.125, "delta_y": -0.5}
        for stale in ("occluded_state", "2d_box", "3d_location", "rotation"):
            assert stale in label and label[stale] is None
    assert result.fields_kept == ("system_error_offset",)
    assert result.fields_emptied == ("2d_box", "3d_location", "occluded_state", "rotation")


def test_a_class_change_alone_leaves_the_geometry_fields(tmp_path: Path) -> None:
    case = _case(tmp_path, "dair-v2x-c")
    out = tmp_path / "out"
    result = case.export(out, _on(case.sample(0, 0)[0], "set_class", category="Van"))
    path = next(file.path for file in result.files if file.changed)
    old = json.loads((case.release.root / path).read_text("utf-8"))
    assert json.loads((out / path).read_text("utf-8")) == [{**old[0], "type": "Van"}, *old[1:]]
    assert (result.fields_kept, result.fields_emptied) == ((), ())


@pytest.mark.parametrize("moved_first", [True, False])
@pytest.mark.parametrize("sample", [0, 1])
def test_kept_and_emptied_fields_do_not_depend_on_the_other_boxes(
    moved_first: bool, sample: int, tmp_path: Path
) -> None:
    """One label gets a class, another one a place: in one file or two, in either order."""
    case = _case(tmp_path, "dair-v2x-c")
    pair = [case.sample(0, 0)[0], case.sample(0, sample)[1]]
    moved, named = pair if moved_first else reversed(pair)
    x, y, z = moved.center
    result = case.export(
        tmp_path / "out",
        _on(named, "set_class", category="Truck"),
        _on(moved, "set_center", frame="world", center=[x + 1.0, y, z]),
    )
    assert result.total("changed") == 2
    assert result.fields_kept == ("system_error_offset",)
    assert result.fields_emptied == ("2d_box", "3d_location", "occluded_state", "rotation")


@pytest.mark.parametrize(
    ("name", "kept"), [("v2x-real", ()), ("griffin", ()), ("generic", ("note",))]
)
def test_a_class_change_names_only_columns_of_unknown_meaning(
    name: str, kept: tuple[str, ...], tmp_path: Path
) -> None:
    case = _case(tmp_path, name)
    result = case.export(tmp_path / "out", _on(case.sample(0, 0)[0], "set_class", category="truck"))
    assert result.total("changed") == 1 and result.fields_kept == kept


@pytest.mark.parametrize("name", ["opv2v", "v2v4real", "dair-v2x-c"])
def test_an_unread_field_with_an_odd_name_survives_an_edit_beside_it(
    name: str, tmp_path: Path
) -> None:
    case = _case(tmp_path, name)
    out = tmp_path / "out"
    edit = _on(case.sample(0, 0)[0], "set_size", size_lwh=[3.0, 2.0, 1.0])
    result = case.export(out, edit)
    path = next(file.path for file in result.files if file.changed)
    read = json.loads if name == "dair-v2x-c" else load_dataset_yaml
    old, new = (
        cast(Any, read((root / path).read_text("utf-8"))) for root in (case.release.root, out)
    )
    if name != "dair-v2x-c":
        assert old[NOTE_KEY] == new[NOTE_KEY] == NOTE
        old, new = list(old["vehicles"].values()), list(new["vehicles"].values())
    assert old[0] != new[0] and new[1:] == old[1:]
    assert new[2][NOTE_KEY] == NOTE and NOTE_KEY not in result.fields_kept


def test_griffin_lines_change_only_in_the_edited_fields(tmp_path: Path) -> None:
    case = _case(tmp_path, "griffin")
    car, walker, truck = case.sample(0, 0)
    result = case.export(
        tmp_path / "out",
        _on(car, "set_center", frame="body", center=[1.5, -2.0, 0.25]),
        _on(truck, "set_class", category="bus"),
        _add(replace(walker, center=(7.0, 8.0, 1.0), visibility=None), "44"),
    )
    path = next(file.path for file in result.files if file.changed)
    assert (tmp_path / "out" / path).read_text("utf-8").splitlines()[:3] == [
        "car 1.5 -2.0 0.25 4 2 1.5 0.5 -1.0 179.75 7 0.80",
        "pedestrian 4.25 6 0.9 0.6 0.6 1.8 0 0 -90 12 1.0",
        "bus -20.125 1.5 1.6 9.0 2.6 3.2 1 2 3 31",
    ]
    added = (tmp_path / "out" / path).read_text("utf-8").splitlines()[3].split()
    assert added[:7] == ["pedestrian", "7.0", "8.0", "1.0", "0.6", "0.6", "1.8"]
    assert len(added) == 11 and added[-1] == "44"  # no visibility is made up
    assert [float(angle) for angle in added[7:10]] == pytest.approx([0.0, 0.0, -90.0])
    assert result.fields_kept == ("visibility",)


@pytest.mark.parametrize("name", ["generic", "generic, left-handed"])
def test_csv_rows_keep_other_columns_and_a_left_handed_file_its_side(
    name: str, tmp_path: Path
) -> None:
    case = _case(tmp_path, name)
    side = -1.0 if "left" in name else 1.0
    box, _other, cone = case.sample(0, 0)
    assert box.center == (10.5, -1.75 * side, 0.8)
    turned = _quaternion(SE3.from_rpy_deg(0.0, 0.0, 30.0))
    result = case.export(
        tmp_path / "out",
        _on(box, "set_center", frame="world", center=[1.0, 2.0, 3.0]),
        _on(box, "set_rotation", frame="world", rotation=turned),
        _add(cone, None, category='a "b", c'),
    )
    path = next(file.path for file in result.files if file.changed)

    def rows(root: Path) -> list[dict[str, str]]:
        text = (root / path).read_text("utf-8")
        return list(csv.DictReader(io.StringIO(text)))

    old, new = rows(case.release.root), rows(tmp_path / "out")
    assert new[1:6] == old[1:6] and len(new) == 7
    assert float(new[0]["yaw_deg"]) == pytest.approx(30.0 * side)
    assert [float(new[0][axis]) for axis in "xyz"] == [1.0, 2.0 * side, 3.0]
    same = ("timestamp_us", "note", "track_id", "category", "length", "width", "height")
    assert {key: new[0][key] for key in same} == {key: old[0][key] for key in same}
    assert (new[6]["category"], new[6]["track_id"], new[6]["note"]) == ('a "b", c', "", "")
    assert result.fields_kept == ("note",)


# --- what a format cannot hold --------------------------------------------------------------


def _tilted(box: Annotation) -> dict[str, Any]:
    rotation = _quaternion(SE3.from_rpy_deg(5.0, 0.0, 10.0))
    return _on(box, "set_rotation", frame=box.frame.value, rotation=rotation)


CANNOT = [
    ("opv2v", "class", "class", "class 'truck' is not one the format holds (vehicle)"),
    ("v2v4real", "class", "class", "class 'truck' is not one the format holds (vehicle)"),
    ("v2x-real", "Car", "class", "class 'Car' is not one the format holds (Tram, bicycle"),
    ("dair-v2x-c", "class", "class", "class 'truck' is not one the format holds (Bus, Car"),
    ("griffin", "two words", "class", "class 'two words' is not one word"),
    ("opv2v", "no id", "box", "the format needs a track id, and the box has none"),
    ("v2v4real", "id 007", "box", "track id '007' is not a whole number"),
    ("griffin", "id car-1", "box", "track id 'car-1' is not a whole number"),
    ("opv2v", "long id", "box", "track id '9007199254740993' is not a whole number the format"),
    ("dair-v2x-c", "id 5", "track id", "the format has no track id: ids are positions"),
    ("dair-v2x-c", "tilt", "rotation", "the format's boxes are read with a heading only"),
    ("generic", "tilt", "rotation", "the box is tilted, and the format gives a heading only"),
    ("griffin", "short line", "rotation", "the line has 9 fields, without roll and pitch"),
    ("dair-v2x-c", "other agent", "box", "no label file for this agent at this time"),
]


@pytest.mark.parametrize(("name", "edit", "what", "reason"), CANNOT)
def test_what_a_format_cannot_hold_is_refused_or_left_out_and_listed(
    name: str, edit: str, what: str, reason: str, tmp_path: Path
) -> None:
    case = _case(tmp_path, name)
    first = case.sample(0, 0)
    added = replace(first[0], visibility=None, center=(first[0].center[0] + 20.0, 3.0, 1.0))
    edits: dict[str, dict[str, Any]] = {
        "class": _on(first[0], "set_class", category="truck"),
        "Car": _on(first[0], "set_class", category="Car"),
        "two words": _on(first[0], "set_class", category="two words"),
        "no id": _add(added, None),
        "id 007": _add(added, "007"),
        "id car-1": _add(added, "car-1"),
        "long id": _add(added, "9007199254740993"),  # a double holds only its neighbours
        "id 5": _add(added, "5"),
        "tilt": _tilted(first[0]),
        "short line": {},
        "other agent": _add(replace(added, agent_id="infrastructure"), None),
    }
    chosen = _tilted(case.sample(1, 1)[0]) if edit == "short line" else edits[edit]
    if edit == "other agent":
        chosen["time_us"] = case.scene.agent("infrastructure").poses[0].time_us
    moved = first[1].center
    good = _on(first[1], "set_center", frame=first[1].frame.value, center=[*moved[:2], 9.0])
    out = tmp_path / "out"

    with pytest.raises(PatchError) as caught:
        case.export(out, chosen, good)
    message = str(caught.value)
    assert f"the {case.release.adapter} label format cannot hold 1 part of patch" in message
    assert reason in message and "Nothing was written" in message and "--leave-out" in message
    assert sorted(path.name for path in tmp_path.iterdir()) == ["raw", "scenes"]

    result = case.export(out, chosen, good, leave_out=True)
    (left,) = result.left_out
    assert (left.agent_id, left.time_us) == (chosen["agent_id"], chosen["time_us"])
    assert left.what == what and reason in left.reason
    assert json.loads((out / MANIFEST).read_text("utf-8"))["left_out"][0]["what"] == what
    # The rest of the patch is there, and the box that lost a part is otherwise as it was.
    got = _grouped(case.with_labels(out, tmp_path / "corrected"))
    here = got[(first[0].agent_id, first[0].time_us)]
    assert here[1].center[2] == pytest.approx(9.0)
    assert len(here) == len(first) + (what == "track id")
    assert (here[0].category, here[0].box_from_rpy) == (first[0].category, first[0].box_from_rpy)


def test_a_time_or_an_agent_without_a_label_file_is_not_invented(tmp_path: Path) -> None:
    case = _case(tmp_path, "opv2v")
    box = case.sample(0, 0)[0]
    late = _add(replace(box, time_us=case.scene.agents[0].poses[-1].time_us + 1), "900")
    with pytest.raises(PatchError, match="no label file for this agent at this time"):
        case.export(tmp_path / "out", late)
    result = case.export(tmp_path / "out", late, leave_out=True)
    assert [item.what for item in result.left_out] == ["box"]
    assert result.total("added") == 0 and result.total("left_out") == 0  # it has no file


@pytest.mark.parametrize(
    ("text", "absent"),
    [("", "timestamp_us, x, y, z, length, width, height"), ("timestamp_us,x,y,z\n", "length")],
)
def test_a_box_file_without_boxes_or_columns_is_exported_as_it_is(
    text: str, absent: str, tmp_path: Path
) -> None:
    def change(root: Path) -> None:
        (root / "agents/mast/boxes.csv").write_text(text, encoding="utf-8")

    case = _case(tmp_path, "generic", change)
    box = case.sample(0, 0)[0]
    added = _add(replace(box, agent_id="mast"), "9")
    with pytest.raises(PatchError, match=f"the header of the file has no {absent}"):
        case.export(tmp_path / "out", added)
    result = case.export(tmp_path / "out", _on(box, "delete"), added, leave_out=True)
    assert (tmp_path / "out/agents/mast/boxes.csv").read_text("utf-8") == text
    assert (result.total("deleted"), result.total("added"), result.total("left_out")) == (1, 0, 1)


def test_v2x_real_classes_go_back_to_the_recorded_names(tmp_path: Path) -> None:
    case = _case(tmp_path, "v2x-real")
    police, truck, tram = case.sample(0, 0)
    assert [box.category for box in (police, truck, tram)] == ["car", "truck", "Tram"]
    result = case.export(
        tmp_path / "out",
        _on(police, "set_size", size_lwh=[1.0, 1.0, 1.0]),
        _on(truck, "set_class", category="car"),
        _on(tram, "set_class", category="cyclist"),
        _add(replace(tram, visibility=None), "77"),
    )
    path = next(file.path for file in result.files if file.changed)
    record = cast(dict[str, Any], load_dataset_yaml((tmp_path / "out" / path).read_text("utf-8")))
    names = {key: entry["obj_type"] for key, entry in record["vehicles"].items()}
    # PoliceCar also reads as car and was not asked to change, so it keeps its name.
    assert names == {7: "PoliceCar", 21: "Car", 300: "BicycleRider", 77: "Tram"}


# --- refusals -------------------------------------------------------------------------------


@pytest.mark.parametrize("layout", ["repeated id", "merged ids", "merged root"])
def test_a_yaml_file_with_repeated_or_merged_keys_takes_no_edit(
    layout: str, tmp_path: Path
) -> None:
    def change(root: Path) -> None:
        path = min((root / "validate").glob("*/641/*.yaml"))
        record = cast(dict[str, Any], load_dataset_yaml(path.read_text("utf-8")))
        entries = {
            key: yaml.safe_dump(entry, default_flow_style=True, width=10_000).strip()
            for key, entry in record.pop("vehicles").items()
        }
        lines = [f"{key}: {entry}" for key, entry in entries.items()]
        block = "\n  ".join(lines)
        text = {
            "repeated id": f"vehicles:\n  {block}\n  {lines[0]}\n",
            "merged ids": f"more: &more\n  {block}\nvehicles:\n  <<: *more\n",
            "merged root": f"<<:\n  vehicles: {{{', '.join(lines)}}}\n",
        }[layout]
        path.write_text(yaml.safe_dump(record) + text, encoding="utf-8")

    case = _case(tmp_path, "opv2v", change)
    assert [box.track_id for box in case.sample(0, 0)] == ["7", "21", "300"]
    with pytest.raises(PatchError) as caught:
        case.export(tmp_path / "out", _on(case.sample(0, 0)[1], "delete"))
    message = str(caught.value)
    assert "/641/" in message and ".yaml: its boxes cannot be matched with" in message
    assert "repeated or merged key. Nothing was written" in message
    assert sorted(path.name for path in tmp_path.iterdir()) == ["raw", "scenes"]
    # Only an edit in that file is refused: without one the file is copied as it is.
    result = case.export(tmp_path / "out", _on(case.sample(0, 1)[1], "delete"))
    assert result.total("deleted") == 1


def test_a_flat_box_can_be_moved_but_not_resized(tmp_path: Path) -> None:
    folder = "DAIR-V2X-C_Complemented_Anno/new_labels/cooperative_label/label_world"

    def change(root: Path) -> None:
        path = root / folder / "000101.json"
        labels = json.loads(path.read_text("utf-8"))
        place = (440_030.0, 4_419_990.0, 21.0)
        labels[1]["world_8_points"] = dair_corners(place, (4.0, 0.0, 1.5), (0, 10, 0))
        path.write_text(json.dumps(labels), encoding="utf-8")

    case = _case(tmp_path, "dair-v2x-c", change)
    flat = case.sample(0, 0)[1]
    assert flat.size_lwh[1] == 0.0
    with pytest.raises(PatchError, match="resize a box in .*000101.json: its recorded box is flat"):
        case.export(tmp_path / "out", _on(flat, "set_size", size_lwh=[4.0, 1.8, 1.5]))
    assert not (tmp_path / "out").exists()
    x, y, z = flat.center
    move = _on(flat, "set_center", frame="world", center=[x + 1.0, y, z])
    assert case.export(tmp_path / "out", move).total("changed") == 1


def test_raw_labels_other_than_the_scenes_are_refused(tmp_path: Path) -> None:
    case = _case(tmp_path, "griffin")
    path = case.release.root / "vehicle-side/label/000040.txt"
    text = path.read_text("utf-8")
    path.write_text(text.replace("10.50", "10.51"), encoding="utf-8")
    with pytest.raises(PatchError, match="box 1 of the scene has another centre in the raw files"):
        case.export(tmp_path / "out")
    path.write_text(text.replace(" 31", " 32"), encoding="utf-8")
    with pytest.raises(PatchError, match="box 3 of the scene has another track id"):
        case.export(tmp_path / "out")
    path.write_text(text.replace(" 0.80", " 0.70"), encoding="utf-8")
    with pytest.raises(PatchError, match="box 1 of the scene has another visibility in the raw"):
        case.export(tmp_path / "out")
    path.write_text(text + "car 1 1 1 1 1 1 1 1\n", encoding="utf-8")
    with pytest.raises(PatchError, match="hold 11 boxes, the scene 10"):
        case.export(tmp_path / "out")
    shutil.rmtree(case.release.root / "vehicle-side")
    with pytest.raises(PatchError, match="cannot read the labels of scene 'scene-a' in"):
        case.export(tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_missing_or_unknown_parameter_is_named(tmp_path: Path) -> None:
    case = _case(tmp_path, "dair-v2x-c")

    def run(params: dict[str, str]) -> None:
        raw, out = case.release.root, tmp_path / "out"
        export_labels(case.folder, case.patch(), raw, out, patch_sha256="0" * 64, params=params)

    with pytest.raises(PatchError, match="does not record the dair-v2x-c parameter 'split'"):
        run({})
    with pytest.raises(PatchError, match="has no parameter 'subset' \\(its parameters: split"):
        run({"subset": "x"})
    with pytest.raises(PatchError, match="param 'split' must be one of train, val"):
        run({"split": "x"})


def test_a_scene_of_another_adapter_has_no_export(tmp_path: Path) -> None:
    case = _case(tmp_path, "generic")
    marker = case.folder / "COMPLETE.json"
    content = json.loads(marker.read_text("utf-8"))
    marker.write_text(json.dumps({**content, "adapter": "mine"}), encoding="utf-8")
    with pytest.raises(PatchError, match="is from 'mine', not from one of the datasets whose"):
        case.export(tmp_path / "out")


def test_one_box_file_for_two_agents_takes_no_edit(tmp_path: Path) -> None:
    root = tmp_path / "raw"
    root.mkdir()
    release = RELEASES["generic"](root)
    scene = (root / "scene.yaml").read_text("utf-8")
    shared = scene.replace("agents/mast/boxes.csv", "agents/ego/boxes.csv")
    (root / "scene.yaml").write_text(shared, encoding="utf-8")
    scenes = tmp_path / "scenes"
    ingest(resolve_adapter("generic"), root, scenes, params={}, workers=1)
    folder = scenes / release.scene_id
    case = Case(release, scenes, folder, read_scene(folder, points=False))
    with pytest.raises(PatchError, match="boxes.csv holds the boxes of more than one agent"):
        case.export(tmp_path / "out", _on(case.sample(0, 0)[0], "delete"))
    assert case.export(tmp_path / "out").total("kept") == len(case.scene.annotations)


def test_the_folder_is_new_and_outside_the_data(tmp_path: Path) -> None:
    case = _case(tmp_path, "generic")
    raw = case.release.root
    (tmp_path / "to-raw").symlink_to(raw, target_is_directory=True)
    (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
    (tmp_path / "taken").mkdir()
    inside = "inside it or reached through it. Exported labels are never written into"
    for out, expected in [
        (raw, inside),
        (raw / "new", inside),
        (tmp_path / "to-raw" / "new", inside),
        (tmp_path / "taken" / ".." / "raw" / "new", inside),
        (case.folder / "new", inside),
        (case.scenes / PATCHES_DIR / "new", inside),
        (tmp_path / "taken", "exists. Labels are exported only into a folder that does not"),
        (tmp_path / "dangling", "exists. Labels are exported only into a folder that does not"),
    ]:
        before = _hashes(tmp_path)
        with pytest.raises(PatchError) as caught:
            case.export(out)
        assert expected in str(caught.value)
        assert _hashes(tmp_path) == before
    assert not (tmp_path / "nowhere").exists()


def test_a_linked_part_of_the_raw_dataset_is_raw_data_too(tmp_path: Path) -> None:
    case = _case(tmp_path, "dair-v2x-c")
    part, real = case.release.root / "cooperative-vehicle-infrastructure", tmp_path / "elsewhere"
    part.rename(real)
    part.symlink_to(real, target_is_directory=True)
    before = _hashes(real)
    with pytest.raises(PatchError, match="Exported labels are never written into the raw dataset"):
        case.export(real / "new")
    assert _hashes(real) == before and not (real / "new").exists()
    assert case.export(tmp_path / "out").total("changed") == 0


def test_a_parent_that_is_no_folder_is_named(tmp_path: Path) -> None:
    case = _case(tmp_path, "generic")
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
    for parent in (tmp_path / "notes.txt", tmp_path / "dangling", tmp_path / "notes.txt" / "sub"):
        with pytest.raises(PatchError) as caught:
            case.export(parent / "labels")
        message = str(caught.value)
        assert message.startswith(f"cannot create {parent} (")
        assert "can be written to" in message and ".partial" not in message
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert not (tmp_path / "nowhere").exists()


def test_a_label_name_that_leads_out_is_refused(tmp_path: Path) -> None:
    case = _case(tmp_path, "dair-v2x-c")
    info = case.release.root / "cooperative-vehicle-infrastructure/cooperative/data_info.json"
    text = info.read_text("utf-8")
    name = "cooperative/../cooperative/label_world/000102.json"
    info.write_text(text.replace("cooperative/label_world/000102.json", name), encoding="utf-8")
    with pytest.raises(PatchError, match="leads out of the dataset's folder"):
        case.export(tmp_path / "out")


# --- a whole folder or none -----------------------------------------------------------------


def test_a_failed_write_or_check_leaves_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(tmp_path, "griffin")
    move = _on(case.sample(0, 0)[0], "set_center", frame="body", center=[1.0, 2.0, 3.0])
    names = {"raw", "scenes"}

    def full(self: Path, data: bytes) -> int:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "write_bytes", full)
        with pytest.raises(PatchError, match="No space left on device.*Nothing was kept"):
            case.export(tmp_path / "out", move)
    assert {path.name for path in tmp_path.iterdir()} == names

    # An export that does not read back as the patched boxes is never given its name.
    def askew(rotation: SE3) -> tuple[float, float, float]:
        roll, pitch, yaw = rpy_deg(rotation)
        return roll, pitch, yaw + 1e-3

    with monkeypatch.context() as patched:
        patched.setattr("coperceive.patches.label_formats.rpy_deg", askew)
        turned = _quaternion(SE3.from_rpy_deg(0.0, 0.0, 30.0))
        turn = _on(case.sample(0, 0)[0], "set_rotation", frame="body", rotation=turned)
        with pytest.raises(PatchError, match="reads back with another rotation.*please report"):
            case.export(tmp_path / "out", turn)
    assert {path.name for path in tmp_path.iterdir()} == names

    def dimmed(*_args: object) -> dict[str, str]:
        return {"visibility": "0.1"}

    with monkeypatch.context() as patched:
        patched.setattr("coperceive.patches.label_formats._cells", dimmed)
        with pytest.raises(PatchError, match="reads back with another visibility.*please report"):
            case.export(tmp_path / "out", move)
    assert {path.name for path in tmp_path.iterdir()} == names

    left = tmp_path / ".out.partial"
    left.mkdir()
    with pytest.raises(PatchError, match="another export to .* is running, or one stopped part"):
        case.export(tmp_path / "out", move)
    assert left.is_dir() and not (tmp_path / "out").exists()
    left.rmdir()
    assert case.export(tmp_path / "out", move).total("changed") == 1


def test_the_rounding_of_a_patch_rotation_is_taken_out(tmp_path: Path) -> None:
    case = _case(tmp_path, "opv2v")
    box = case.sample(0, 0)[0]
    rotation = [value * (1.0 + 9e-7) for value in _quaternion(SE3.from_rpy_deg(3.0, 4.0, 50.0))]
    edit = _on(box, "set_rotation", frame="world", rotation=rotation)
    assert case.export(tmp_path / "out", edit).total("changed") == 1


# --- the command ----------------------------------------------------------------------------


def _run(capsys: pytest.CaptureFixture[str], *argv: object) -> tuple[int, str, str]:
    code = 0
    try:
        cli.main(["patches", "export", *(str(item) for item in argv)])
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_command_says_what_was_written_and_what_was_not(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = tmp_path / f"-base{SHELLY}"
    case = _case(base, "dair-v2x-c")
    first = case.sample(0, 0)
    path, out = base / "patch.json", base / f"out{SHELLY}"
    document = case.document(
        _on(first[0], "set_center", frame="world", center=[*first[0].center[:2], 30.0]),
        _on(first[1], "keyframe"),
        _add(first[2], "77", center=[440_000.0, 4_420_000.0, 20.0]),
    )
    path.write_text(json.dumps(document), encoding="utf-8")
    common = [path, "--scenes", case.scenes, f"--raw={case.release.root}", f"--out={out}"]

    code, text, err = _run(capsys, *common)
    assert (code, text) == (1, "") and "--param split=VALUE" in err
    code, text, err = _run(capsys, *common, "--param", "split")
    assert (code, text) == (1, "") and "--param expects NAME=VALUE, got 'split'" in err
    code, text, err = _run(capsys, *common, "--param", "split=val")
    assert (code, text) == (1, "") and "ids are positions in the list" in err
    assert not out.exists()

    code, text, err = _run(capsys, *common, "--param", "split=val", "--leave-out")
    assert (code, err) == (0, "")
    lines = text.splitlines()
    assert lines[0] == (
        f"wrote the labels of scene 12 in the dair-v2x-c format to {out}: 2 files (1 changed), "
        "6 boxes as recorded, 1 changed, 1 added, 0 deleted; the raw dataset is unchanged"
    )
    assert lines[1].endswith("may not hold any more: system_error_offset")
    assert lines[2].endswith("set to null: 2d_box, 3d_location, occluded_state, rotation")
    assert lines[3:5] == [
        "this format has no track ids: a box's id is its position in the file",
        "1 keyframe mark not written: no label format holds them",
    ]
    assert lines[5] == "left out, 1:" and "box added by edit e3: track id: the format" in lines[6]

    shutil.rmtree(out)
    code, text, err = _run(capsys, *common, "--param", "split=val", "--leave-out", "--json")
    assert (code, err) == (0, "")
    answer = json.loads(text)
    assert answer.pop("out") == str(out)
    assert answer == json.loads((out / MANIFEST).read_text("utf-8"))
    assert answer["patch"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert answer["keyframe_marks_not_written"] == 1


# --- the documentation ----------------------------------------------------------------------


def test_the_guide_says_what_every_dataset_can_hold() -> None:
    builtin = {info.name for info in list_adapters() if info.source == "builtin"}
    # dair-v2x-c is resolved by name and not listed by ``adapters list``.
    assert set(LABEL_FORMATS) == builtin | {"dair-v2x-c"}
    guide = (ROOT / "docs/guides/annotation-patches.md").read_text(encoding="utf-8")
    assert format_table() in guide
    assert set(LABEL_FORMATS) == {name.split(",")[0] for name in RELEASES}
    for name, held in LABEL_FORMATS.items():
        spec = getattr(resolve_adapter(name), "spec", None)
        if spec is not None:
            world = spec.streams.boxes.frame == "world"
            assert (held.frame is BoxFrame.WORLD) == world


def test_the_partial_folder_is_beside_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(tmp_path, "generic")
    seen: list[list[str]] = []
    name = "coperceive.patches.export._read_back"
    real = cast(Callable[..., None], pkgutil.resolve_name(name))

    def spy(*args: Any, **kwargs: Any) -> None:
        seen.append(sorted(os.listdir(tmp_path)))
        real(*args, **kwargs)

    monkeypatch.setattr(name, spy)
    case.export(tmp_path / "deep" / "out")
    case.export(tmp_path / "out")
    assert seen == [["deep", "raw", "scenes"], [".out.partial", "deep", "raw", "scenes"]]
