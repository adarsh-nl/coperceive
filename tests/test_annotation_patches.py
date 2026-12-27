# SPDX-License-Identifier: Apache-2.0
"""Annotation patches on synthetic scenes: the document and its checker, the undo and
redo log, applying a patch, the propagation geometry and the command line."""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import math
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive import cli
from coperceive.diagnostics import shared_objects
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    BoxFrame,
    Clock,
    Scene,
    SharedObject,
    StampedPose,
)
from coperceive.patches.apply import Keyframe, PatchedScene, apply_patch
from coperceive.patches.format import (
    FORMAT,
    OPS,
    PATCHES_DIR,
    PatchError,
    annotations_fingerprint,
    check_patch,
    load_patch,
    new_patch,
    read_document,
    row_digest,
)
from coperceive.patches.propagate import (
    in_world,
    interpolate_track,
    interpolate_world,
    pose_at,
    propagate_to_agent,
    rpy_deg,
)
from coperceive.se3 import SE3
from coperceive.store import read_scene, write_scene
from coperceive.validate import yaw_deg
from coperceive.viewdata import scene_directories

from tests.cooperative import cooperative_scene

ROOT = Path(__file__).parents[1]
SCHEMA = json.loads((ROOT / "docs/spec/annotation-patch.schema.json").read_text(encoding="utf-8"))
SIZE = (4.0, 2.0, 1.5)
LEVEL = SE3.identity()
HALF_TURN = SE3(0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)  # yaw exactly 180 degrees
QUARTER = [math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)]  # yaw 90 degrees, as a patch value
COS30 = 0.8660254037844387

# Agent a is rolled by 30 degrees and yawed by 90: R_A = Rz(90) @ Rx(30). The numbers
# below are worked by hand from that order. With the order swapped, Rx(30) @ Rz(90),
# the same body point (2, 1, 0.5) would land at (9, 21.482..., 2.433...).
POSE_A = SE3.from_rpy_deg(30.0, 0.0, 90.0).translation(10.0, 20.0, 1.0)
# Agent b: R_B = Rz(180) @ Rx(90), which sends (x, y, z) to (-x, z, y).
POSE_B = SE3.from_rpy_deg(90.0, 0.0, 180.0).translation(9.0, 22.0, 2.0)
C_A = (2.0, 1.0, 0.5)  # in a's body frame
C_W = (10.0 - (COS30 - 0.25), 22.0, 1.0 + 0.5 + 0.5 * COS30)  # (9.38397..., 22, 1.93301...)
C_B = (-(C_W[0] - 9.0), C_W[2] - 2.0, 0.0)  # in b's body frame: (-0.38397..., -0.06698..., 0)


def _scene(agents: tuple[Agent, ...], boxes: tuple[Annotation, ...]) -> Scene:
    clock = Clock("us", "synthetic")
    return Scene(SCHEMA_VERSION, "tilted", "ENU", clock, agents, (), boxes, shared_objects(boxes))


def _tilted(*boxes: Annotation, b_times: tuple[int, ...] = (0,)) -> Scene:
    a = Agent("a", AgentType.VEHICLE, (StampedPose(0, POSE_A),))
    b = Agent("b", AgentType.UAV, tuple(StampedPose(time_us, POSE_B) for time_us in b_times))
    return _scene((a, b), boxes)


def _box(
    agent_id: str,
    time_us: int,
    track_id: str | None,
    center: tuple[float, float, float],
    *,
    frame: BoxFrame = BoxFrame.BODY,
    rotation: SE3 = LEVEL,
    size: tuple[float, float, float] = SIZE,
) -> Annotation:
    return Annotation(agent_id, time_us, track_id, "car", center, size, rotation, 0.5, frame)


def _edit(entry_id: str, op: str, agent_id: str, time_us: int, **fields: object) -> dict[str, Any]:
    entry = {"id": entry_id, "entry": "edit", "op": op, "agent_id": agent_id, "time_us": time_us}
    return {**entry, **fields}


def _undo(entry_id: str) -> dict[str, Any]:
    return {"id": entry_id, "entry": "undo"}


def _redo(entry_id: str) -> dict[str, Any]:
    return {"id": entry_id, "entry": "redo"}


def _document(scene: Scene, *log: dict[str, Any]) -> dict[str, Any]:
    document = cast(dict[str, Any], new_patch(scene, "review-1"))
    document["log"] = list(log)
    return document


def _apply(scene: Scene, *log: dict[str, Any]) -> PatchedScene:
    return apply_patch(scene, load_patch(_document(scene, *log)))


def _refusal(scene: Scene, *log: dict[str, Any]) -> str:
    with pytest.raises(PatchError) as caught:
        _apply(scene, *log)
    return str(caught.value)


def _one(scene: Scene, agent_id: str, time_us: int, track_id: str | None) -> Annotation:
    key = (agent_id, time_us, track_id)
    found = [box for box in scene.annotations if (box.agent_id, box.time_us, box.track_id) == key]
    assert len(found) == 1
    return found[0]


def _hashes(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def _schema_accepts(document: object) -> bool:
    validator = cast(Any, importlib.import_module("jsonschema")).Draft202012Validator(SCHEMA)
    return bool(validator.is_valid(document))


def _yaw_is(rotation: SE3, expected_deg: float) -> bool:
    difference = (rpy_deg(rotation)[2] - expected_deg) % 360.0
    return min(difference, 360.0 - difference) < 1e-9


# --- the document: fingerprint, keys, checker and schema ---------------------------


def test_a_row_digest_is_the_sha256_of_the_documented_row() -> None:
    box = Annotation("a", 0, "7", "car", (2.0, 1.0, 0.5), SIZE, LEVEL, None, BoxFrame.BODY)
    values = (
        '"0x1.0000000000000p+1","0x1.0000000000000p+0","0x1.0000000000000p-1",'  # centre
        '"0x1.0000000000000p+2","0x1.0000000000000p+1","0x1.8000000000000p+0",'  # size
        '"0x1.0000000000000p+0","0x0.0p+0","0x0.0p+0","0x0.0p+0",'  # the identity rotation
    )
    row = '["a",0,"7","car",' + values + 'null,"body"]'
    assert row_digest(box) == hashlib.sha256(row.encode("utf-8")).hexdigest()
    guide = (ROOT / "docs/guides/annotation-patches.md").read_text(encoding="utf-8")
    assert f"```text\n{row}\n```" in guide  # the worked row of the guide is this text
    seen = replace(box, track_id=None, visibility=0.5, frame=BoxFrame.WORLD)
    row = '["a",0,null,"car",' + values + '"0x1.0000000000000p-1","world"]'
    assert row_digest(seen) == hashlib.sha256(row.encode("utf-8")).hexdigest()


def test_the_fingerprint_covers_every_value_and_ignores_row_order() -> None:
    scene = cooperative_scene()
    digests = sorted(row_digest(box) for box in scene.annotations)
    expected = hashlib.sha256("\n".join(digests).encode("ascii")).hexdigest()
    assert annotations_fingerprint(scene.annotations) == expected
    assert annotations_fingerprint(reversed(scene.annotations)) == expected
    first = scene.annotations[0]
    nudged = replace(first, center=(first.center[0] + 1e-9, first.center[1], first.center[2]))
    assert annotations_fingerprint((nudged, *scene.annotations[1:])) != expected
    assert annotations_fingerprint(scene.annotations[1:]) != expected


def test_a_new_patch_names_its_scene_and_is_valid() -> None:
    scene = cooperative_scene()
    document = new_patch(scene, "review-1")
    assert document == {
        "format": FORMAT,
        "format_version": 1,
        "patch_id": "review-1",
        "scene": {
            "scene_id": "coop-fixture",
            "annotation_count": 9,
            "annotations_sha256": annotations_fingerprint(scene.annotations),
        },
        "log": [],
    }
    assert check_patch(document) == [] and _schema_accepts(document)
    patch = load_patch(document)
    assert (patch.patch_id, patch.scene_id, patch.edits, patch.history) == (
        "review-1",
        "coop-fixture",
        (),
        (),
    )


def _every_entry() -> list[dict[str, Any]]:
    key = {"track_id": "42"}
    return [
        _edit("e1", "set_center", "vehicle", 100_000, box=key, frame="body", center=[8, 1.5, 0.5]),
        _edit("e2", "set_rotation", "vehicle", 100_000, box=key, frame="world", rotation=QUARTER),
        _edit("e3", "set_size", "vehicle", 100_000, box=key, size_lwh=[4.2, 1.9, 1.6]),
        _edit("e4", "set_class", "vehicle", 100_000, box=key, category="truck", note="a lorry"),
        _edit(
            "e5",
            "add",
            "uav",
            100_000,
            frame="body",
            track_id=None,
            category="cone",
            center=[1.0, 2.0, -24.0],
            rotation=[1.0, 0.0, 0.0, 0.0],
            size_lwh=[0.3, 0.3, 0.7],
            prediction={
                "run_id": "det-v1",
                "model": None,
                "agent_id": "vehicle",
                "source": "fused",
                "boxes_sha256": "0" * 64,
                "row": 12,
                "score": 0.83,
            },
        ),
        _edit("e6", "keyframe", "vehicle", 200_000, box=key),
        _edit("e7", "delete", "uav", 100_000, box={"added_by": "e5"}),
        _undo("e8"),
        _redo("e9"),
        _edit("e10", "keyframe", "vehicle", 100_000, box=key, group="e10"),
        _edit("e11", "clear_keyframe", "vehicle", 100_000, box=key, group="e10"),
    ]


def test_every_operation_passes_the_checker_and_the_schema() -> None:
    scene = cooperative_scene()
    document = _document(scene, *_every_entry())
    assert {entry["op"] for entry in document["log"] if "op" in entry} == set(OPS)
    assert check_patch(document) == []
    assert _schema_accepts(document)
    in_effect = [*(f"e{n}" for n in range(1, 8)), "e10", "e11"]
    assert [edit.id for edit in load_patch(document).edits] == in_effect


def _set(path: tuple[object, ...], value: object) -> Callable[[dict[str, Any]], None]:
    def change(document: dict[str, Any]) -> None:
        target: Any = document
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value

    return change


def _drop(*path: object) -> Callable[[dict[str, Any]], None]:
    def change(document: dict[str, Any]) -> None:
        target: Any = document
        for step in path[:-1]:
            target = target[step]
        del target[path[-1]]

    return change


MALFORMED: dict[str, Callable[[dict[str, Any]], None]] = {
    "no scene": _drop("scene"),
    "unknown top-level key": _set(("author",), "someone"),
    "another format": _set(("format",), "coperceive-failures"),
    "a later version": _set(("format_version",), 2),
    "a patch id with a space": _set(("patch_id",), "review 1"),
    "a negative box count": _set(("scene", "annotation_count"), -1),
    "a short fingerprint": _set(("scene", "annotations_sha256"), "abc123"),
    "an unknown scene key": _set(("scene", "path"), "scenes"),
    "a log that is not a list": _set(("log",), {}),
    "an unknown entry kind": _set(("log", 0, "entry"), "rewind"),
    "an unknown operation": _set(("log", 0, "op"), "move"),
    "set_center without a frame": _drop("log", 0, "frame"),
    "set_center with a size": _set(("log", 0, "size_lwh"), [1.0, 1.0, 1.0]),
    "an unknown frame": _set(("log", 0, "frame"), "ego"),
    "a centre of two numbers": _set(("log", 0, "center"), [1.0, 2.0]),
    "a centre holding text": _set(("log", 0, "center"), [1.0, "2", 3.0]),
    "a size of zero": _set(("log", 2, "size_lwh"), [4.0, 0.0, 1.5]),
    "a rotation of three numbers": _set(("log", 1, "rotation"), [1.0, 0.0, 0.0]),
    "an empty box key": _set(("log", 0, "box"), {}),
    "a box key with two names": _set(("log", 0, "box"), {"track_id": "42", "added_by": "e5"}),
    "a row digest that is not hexadecimal": _set(("log", 0, "box"), {"row": "z" * 64}),
    "an unknown box key": _set(("log", 0, "box"), {"index": 3}),
    "a time as text": _set(("log", 0, "time_us"), "100000"),
    "a time with a fraction": _set(("log", 0, "time_us"), 100000.5),
    "an add without its track id": _drop("log", 4, "track_id"),
    "an undo with an operation": _set(("log", 7, "op"), "delete"),
    "an empty note": _set(("log", 3, "note"), ""),
    "a note of 501 characters": _set(("log", 3, "note"), "x" * 501),
    "an empty agent id": _set(("log", 0, "agent_id"), ""),
    "an entry without an id": _drop("log", 5, "id"),
    "an undo with a group": _set(("log", 7, "group"), "e8"),
    "a group that is not an id": _set(("log", 9, "group"), "e 10"),
    "a prediction on a delete": _set(("log", 6, "prediction"), {}),
    "a prediction that is a text": _set(("log", 4, "prediction"), "det-v1"),
    "a prediction without its row": _drop("log", 4, "prediction", "row"),
    "a prediction with a path": _set(("log", 4, "prediction", "path"), "runs/det-v1"),
    "a prediction without a run id": _set(("log", 4, "prediction", "run_id"), ""),
    "a prediction with a short digest": _set(("log", 4, "prediction", "boxes_sha256"), "0" * 63),
    "a prediction of a negative row": _set(("log", 4, "prediction", "row"), -1),
    "a prediction of the row true": _set(("log", 4, "prediction", "row"), True),
    "a prediction with a score as text": _set(("log", 4, "prediction", "score"), "0.83"),
    "a prediction with a model number": _set(("log", 4, "prediction", "model"), 3),
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_the_checker_and_the_schema_refuse_the_same_malformed_documents(name: str) -> None:
    document = _document(cooperative_scene(), *_every_entry())
    MALFORMED[name](document)
    assert check_patch(document) != []
    assert not _schema_accepts(document)
    with pytest.raises(PatchError, match="not a usable annotation patch"):
        load_patch(document)


READER_ONLY: dict[str, tuple[Callable[[dict[str, Any]], None], str]] = {
    "a posix path": (_set(("log", 3, "note"), "see /data/shared/labels"), "absolute path"),
    "a home path": (_set(("log", 3, "note"), "~/labels/fixed.json"), "absolute path"),
    "a drive path": (_set(("log", 3, "note"), "from C:\\labels\\fixed"), "absolute path"),
    "a path as a class": (_set(("log", 3, "category"), "/data/classes/truck"), "absolute path"),
    "a path in backticks": (_set(("log", 3, "note"), "per `/home/alice/fix.json`"), "absolute"),
    "a path after a colon": (_set(("log", 3, "note"), "source:/data/shared/labels"), "absolute"),
    "a path in square brackets": (_set(("log", 3, "note"), "[/srv/labels]"), "absolute path"),
    "a path in angle brackets": (_set(("log", 3, "note"), "</home/alice/x>"), "absolute path"),
    "a path as a track id": (_set(("log", 4, "track_id"), "(/srv/labels/7)"), "absolute path"),
    "a drive path in backticks": (_set(("log", 3, "note"), "`C:\\labels\\fixed`"), "absolute path"),
    "a drive path with slashes": (_set(("log", 3, "note"), "copy of D:/labels"), "absolute path"),
    "a network share": (_set(("log", 3, "note"), "on \\\\store\\labels"), "absolute path"),
    "a network address": (_set(("log", 3, "note"), "copied from 10.0.0.5"), "network address"),
    "a network address as an agent": (_set(("log", 0, "agent_id"), "192.0.2.7"), "network address"),
    "a link": (_set(("log", 3, "note"), "https://example.org/issue/7"), "a URL"),
    "an account": (_set(("log", 3, "note"), "ask someone@example.org"), "account"),
    "a host": (_set(("log", 3, "note"), "copied from login.example.edu"), "host name"),
    "a host as the patch id": (_set(("patch_id",), "node1.example.org"), "host name"),
    "a scene id with a separator": (_set(("scene", "scene_id"), "a/b"), "one folder name"),
    "a whole number as a float": (_set(("log", 0, "time_us"), 100000.0), "whole number"),
    "a rotation that is not unit": (_set(("log", 1, "rotation"), [0.6, 0.6, 0.0, 0.0]), "unit"),
    "a centre that is not finite": (_set(("log", 0, "center"), [math.nan, 0.0, 0.0]), "finite"),
    "an id used twice": (_set(("log", 1, "id"), "e1"), "already the id"),
    "a redo with nothing undone": (_set(("log",), [_redo("r1")]), "no undone edit"),
    "a run id that is a path": (
        _set(("log", 4, "prediction", "run_id"), "/data/runs/det-v1"),
        "run_id looks like an absolute path",
    ),
    "a model that is a link": (
        _set(("log", 4, "prediction", "model"), "https://example.org/weights"),
        "model looks like a URL",
    ),
    "a source that is a host": (
        _set(("log", 4, "prediction", "source"), "node1.example.org"),
        "source looks like a host name",
    ),
    "a row as a float": (_set(("log", 4, "prediction", "row"), 12.0), "row must be a whole number"),
    "a score that is not finite": (
        _set(("log", 4, "prediction", "score"), math.inf),
        "score must be a finite number",
    ),
}


@pytest.mark.parametrize("name", sorted(READER_ONLY))
def test_the_checker_refuses_what_the_schema_cannot_say(name: str) -> None:
    change, words = READER_ONLY[name]
    document = _document(cooperative_scene(), *_every_entry())
    change(document)
    problems = check_patch(document)
    assert len(problems) == 1 and words in problems[0], problems
    assert _schema_accepts(document)  # the schema's description lists these reader rules


def test_ordinary_notes_and_names_are_not_mistaken_for_paths_or_hosts() -> None:
    document = _document(cooperative_scene(), *_every_entry())
    document["log"][3]["note"] = "moved 0.5 m left/right, w/ occlusion (~0.3); class was N/A"
    document["log"][3]["category"] = "traffic.cone"
    assert check_patch(document) == []
    for note in (
        "+/-0.2 m at 40 km/h, 1/2 hidden, and/or parked",
        "a / b, yes/no (a)/(b), on 2026/12/22 at 12:30, ratio 3:1",
        "tool version 1.2.3, x: 1.5, y: 2.5, score 0.25",
    ):
        document["log"][3]["note"] = note
        assert check_patch(document) == [], note
    for category in ("vehicle.bus.rigid", "human.pedestrian.adult", "car/van"):
        document["log"][3]["category"] = category
        assert check_patch(document) == [], category


def test_the_text_rule_on_shapes_built_to_slip_past_it() -> None:
    document = _document(cooperative_scene(), *_every_entry())
    refused = {
        "file:///srv/labels/fix.json": "a URL",
        "file:/srv/labels/fix.json": "an absolute path",
        "~alice/labels/fix.json": "an absolute path",
        "//store/labels/fix.json": "an absolute path",
        '"/srv/labels"': "an absolute path",
        "{/srv/labels}": "an absolute path",
        "\u2192/srv/labels": "an absolute path",  # after a symbol outside ASCII
        "\u00e9C:\\labels": "an absolute path",  # a drive letter after a letter outside ASCII
        "LOGIN.EXAMPLE.EDU": "a host name",
        "copied from 10.0.0.5.": "a network address",  # at the end of a sentence
        # Harmless text that is refused all the same; the design note lists it under Risks.
        "see fig.de": "a host name",
        "tool version 1.2.3.4": "a network address",
        "turning at 5 \u00b0/s": "an absolute path",  # a slash right after a symbol
    }
    for note, what in refused.items():
        document["log"][3]["note"] = note
        problems = check_patch(document)
        assert len(problems) == 1, note
        assert problems[0].startswith(f"$.log[3].note: looks like {what}; "), note
    # What the rule cannot see, as the guide and the design note say: read before sharing.
    for note in (
        "labels/srv/fix.json",  # a path right after a letter reads as a relative path
        "caf\u00e9/srv/fix.json",  # and so it does after a letter outside ASCII
        "/-old/labels",  # after the slash comes no letter, digit, "_" or "."
        "node17 as alice",  # a bare host label and a bare account name
        "login.example.ch",  # a top-level domain outside the list
        "2001:db8::7",  # an IPv6 address
        "release 1.2.3.4.5",  # five numbers are not an address
        "turning at 5 deg/s",  # what the guide says to write for a rate
    ):
        document["log"][3]["note"] = note
        assert check_patch(document) == [], note


def test_the_checker_names_the_place_of_each_problem_and_a_non_object() -> None:
    document = _document(cooperative_scene(), *_every_entry())
    document["log"][0]["center"] = "here"
    document["log"][2]["frame"] = "body"
    assert check_patch(document) == [
        "$.log[0].center: must be three finite numbers [x, y, z] in metres",
        "$.log[2].frame: is not part of an annotation patch",
    ]
    assert check_patch([document]) == ["$: a patch is a JSON object with string keys"]
    assert not _schema_accepts([document])


# --- the undo and redo log -----------------------------------------------------------


def _moves(*names: str) -> list[dict[str, Any]]:
    """One set_center of the vehicle's track 42 per name: m1 moves it to x = 1, and so on."""
    key = {"track_id": "42"}
    centre = {name: [float(name[1:]), 0.0, 0.0] for name in names}
    return [
        _edit(name, "set_center", "vehicle", 100_000, box=key, frame="body", center=centre[name])
        for name in names
    ]


def _log_state(*log: dict[str, Any]) -> tuple[list[str], list[tuple[str, str | None, str | None]]]:
    patch = load_patch(_document(cooperative_scene(), *log))
    in_effect = [edit.id for edit in patch.edits]
    return in_effect, [(row.id, row.state, row.target) for row in patch.history]


def test_undo_takes_the_most_recent_edit_out_and_redo_puts_it_back() -> None:
    m1, m2 = _moves("m1", "m2")
    assert _log_state(m1, m2, _undo("u1")) == (
        ["m1"],
        [("m1", "applied", None), ("m2", "undone", None), ("u1", None, "m2")],
    )
    assert _log_state(m1, m2, _undo("u1"), _redo("r1")) == (
        ["m1", "m2"],
        [("m1", "applied", None), ("m2", "applied", None), ("u1", None, "m2"), ("r1", None, "m2")],
    )


def test_undo_after_redo_and_several_undos_keep_the_log_order() -> None:
    m1, m2 = _moves("m1", "m2")
    in_effect, history = _log_state(m1, _undo("u1"), _redo("r1"), _undo("u2"))
    assert in_effect == []
    assert history[0] == ("m1", "undone", None) and history[3] == ("u2", None, "m1")
    in_effect, history = _log_state(m1, m2, _undo("u1"), _undo("u2"), _redo("r1"), _redo("r2"))
    assert in_effect == ["m1", "m2"]
    assert [target for _id, _state, target in history[2:]] == ["m2", "m1", "m1", "m2"]


def test_a_new_edit_after_an_undo_ends_the_chance_to_redo() -> None:
    m1, m2, m3 = _moves("m1", "m2", "m3")
    in_effect, history = _log_state(m1, m2, _undo("u1"), m3)
    assert in_effect == ["m1", "m3"]
    assert history[1] == ("m2", "undone", None)  # still in the file, as history
    problems = check_patch(_document(cooperative_scene(), m1, m2, _undo("u1"), m3, _redo("r1")))
    assert problems == [
        "$.log[4]: redo, but no undone edit is waiting at this point of the log "
        "(a new edit after an undo ends the chance to redo)"
    ]
    in_effect, _history = _log_state(m1, m2, _undo("u1"), m3, _undo("u2"), _redo("r1"))
    assert in_effect == ["m1", "m3"]


def test_an_undo_with_nothing_in_effect_is_refused() -> None:
    (m1,) = _moves("m1")
    scene = cooperative_scene()
    assert check_patch(_document(scene, _undo("u1"))) == [
        "$.log[0]: undo, but no edit is in effect at this point of the log"
    ]
    problems = check_patch(_document(scene, m1, _undo("u1"), _undo("u2")))
    assert problems == ["$.log[2]: undo, but no edit is in effect at this point of the log"]


def test_applying_a_log_equals_applying_its_edits_in_effect() -> None:
    scene = cooperative_scene()
    m1, m2, m3 = _moves("m1", "m2", "m3")
    patched = _apply(scene, m1, m2, _undo("u1"), m3, _undo("u2"), _redo("r1"))
    assert patched == _apply(scene, m1, m3)
    assert _one(patched.scene, "vehicle", 100_000, "42").center == (3.0, 0.0, 0.0)
    undone = _apply(scene, m1, _undo("u1"))
    assert undone.scene == scene and undone.edited == 0


def test_the_log_shown_in_the_guide_is_a_valid_log() -> None:
    guide = (ROOT / "docs/guides/annotation-patches.md").read_text(encoding="utf-8")
    log = json.loads(guide.split('```json\n"log": ', 1)[1].split("```", 1)[0])
    document = _document(cooperative_scene(), *log)
    assert check_patch(document) == [] and _schema_accepts(document)
    patch = load_patch(document)
    assert [edit.id for edit in patch.edits] == ["e1", "e2"]
    states = {row.id: (row.state, row.target) for row in patch.history}
    assert states["e3"] == ("undone", None) and states["e4"] == (None, "e3")


# --- applying a patch ----------------------------------------------------------------


def test_an_empty_patch_gives_the_scene_back() -> None:
    scene = cooperative_scene()
    patched = _apply(scene)
    assert patched == PatchedScene(scene, (), 0, 0, 0)


def test_set_center_in_the_stored_frame_stores_the_numbers_as_given() -> None:
    scene = cooperative_scene()
    key = {"track_id": "42"}
    centre = [8.25, 1.5, 0.5]
    edit = _edit("e1", "set_center", "vehicle", 100_000, box=key, frame="body", center=centre)
    patched = _apply(scene, edit)
    before = scene.annotations[0]
    assert (before.agent_id, before.time_us, before.track_id) == ("vehicle", 100_000, "42")
    assert patched.scene.annotations[0] == replace(before, center=(8.25, 1.5, 0.5))
    assert patched.scene.annotations[1:] == scene.annotations[1:]
    assert (patched.edited, patched.added, patched.deleted) == (1, 0, 0)
    assert patched.scene.objects == scene.objects


def test_a_world_value_is_converted_into_a_body_box_with_the_agents_pose() -> None:
    scene = _tilted(_box("a", 0, "1", (0.0, 0.0, 0.0)))
    key = {"track_id": "1"}
    patched = _apply(
        scene,
        _edit("e1", "set_center", "a", 0, box=key, frame="world", center=list(C_W)),
        _edit("e2", "set_rotation", "a", 0, box=key, frame="world", rotation=QUARTER),
    )
    box = _one(patched.scene, "a", 0, "1")
    assert box.frame is BoxFrame.BODY
    assert box.center == pytest.approx(C_A, abs=1e-12)
    # Q_A = R_A^T Rz(90). Its x axis is R_A^T (0, 1, 0) = Rx(-30) Rz(-90) (0, 1, 0) = (1, 0, 0).
    assert box.box_from_rpy.apply((1.0, 0.0, 0.0)) == pytest.approx((1.0, 0.0, 0.0), abs=1e-12)
    assert box.box_from_rpy.apply((0.0, 0.0, 1.0)) == pytest.approx((0.0, 0.5, COS30), abs=1e-12)


def test_a_body_value_is_converted_into_a_world_box_with_the_agents_pose() -> None:
    scene = _tilted(_box("a", 0, "1", (0.0, 0.0, 0.0), frame=BoxFrame.WORLD))
    key = {"track_id": "1"}
    patched = _apply(
        scene,
        _edit("e1", "set_center", "a", 0, box=key, frame="body", center=list(C_A)),
        _edit("e2", "set_rotation", "a", 0, box=key, frame="body", rotation=QUARTER),
    )
    box = _one(patched.scene, "a", 0, "1")
    assert box.frame is BoxFrame.WORLD
    assert box.center == pytest.approx(C_W, abs=1e-12)
    # Q_W = R_A Rz(90): the box's x axis is R_A (0, 1, 0) = Rz(90) (0, cos 30, sin 30).
    assert box.box_from_rpy.apply((1.0, 0.0, 0.0)) == pytest.approx((-COS30, 0.0, 0.5), abs=1e-12)
    assert (box.box_from_rpy.tx, box.box_from_rpy.ty, box.box_from_rpy.tz) == (0.0, 0.0, 0.0)


def test_a_value_in_the_other_frame_needs_a_pose_at_exactly_that_time() -> None:
    scene = _tilted(_box("b", 50, "1", (0.0, 0.0, 0.0)), b_times=(0, 100))
    key = {"track_id": "1"}
    edit = _edit("e1", "set_center", "b", 50, box=key, frame="world", center=[1.0, 2.0, 3.0])
    message = _refusal(scene, edit)
    assert message.startswith("edit e1 (set_center) cannot be applied: the value is in the world")
    assert "agent b has no pose at exactly 50 us" in message
    assert message.endswith("Give the value in the body frame.")
    same_frame = _apply(scene, {**edit, "frame": "body"})
    assert _one(same_frame.scene, "b", 50, "1").center == (1.0, 2.0, 3.0)


def test_set_rotation_size_and_class_change_only_their_field() -> None:
    scene = cooperative_scene()
    key = {"track_id": "5"}
    before = _one(scene, "vehicle", 100_000, "5")
    patched = _apply(
        scene,
        _edit("e1", "set_rotation", "vehicle", 100_000, box=key, frame="body", rotation=QUARTER),
        _edit("e2", "set_size", "vehicle", 100_000, box=key, size_lwh=[6.0, 2.5, 2.0]),
        _edit("e3", "set_class", "vehicle", 100_000, box=key, category="truck"),
    )
    quarter = SE3(QUARTER[0], 0.0, 0.0, QUARTER[3], 0.0, 0.0, 0.0)
    assert _one(patched.scene, "vehicle", 100_000, "5") == replace(
        before, box_from_rpy=quarter, size_lwh=(6.0, 2.5, 2.0), category="truck"
    )
    assert patched.edited == 1
    # Both agents now call track 5 a truck, so it becomes a shared object of the scene.
    assert set(patched.scene.objects) == {SharedObject("42", "car"), SharedObject("5", "truck")}


def _cone(entry_id: str, track_id: str | None = None) -> dict[str, Any]:
    return _edit(
        entry_id,
        "add",
        "uav",
        100_000,
        frame="world",
        track_id=track_id,
        category="cone",
        center=[12.0, 3.0, 0.35],
        rotation=[1.0, 0.0, 0.0, 0.0],
        size_lwh=[0.3, 0.3, 0.7],
    )


def test_add_appends_a_box_that_later_edits_name_by_the_adding_edit() -> None:
    scene = cooperative_scene()
    added_key = {"added_by": "e1"}
    patched = _apply(
        scene,
        _cone("e1"),
        _edit("e2", "set_size", "uav", 100_000, box=added_key, size_lwh=[0.4, 0.4, 0.8]),
    )
    assert patched.scene.annotations[:-1] == scene.annotations
    size = (0.4, 0.4, 0.8)
    assert patched.scene.annotations[-1] == Annotation(
        "uav", 100_000, None, "cone", (12.0, 3.0, 0.35), size, LEVEL, None, BoxFrame.WORLD
    )
    assert (patched.edited, patched.added, patched.deleted) == (0, 1, 0)
    gone = _apply(scene, _cone("e1"), _edit("e2", "delete", "uav", 100_000, box=added_key))
    assert gone.scene == scene and (gone.added, gone.deleted) == (0, 0)


def test_add_refuses_a_second_live_box_with_the_same_track_id_and_an_unknown_agent() -> None:
    scene = cooperative_scene()
    message = _refusal(scene, _cone("e1", track_id="42"))
    assert message.startswith(
        "edit e1 (add) cannot be applied: agent uav at 100000 us already has a box with track "
        "id '42'"
    )
    key = {"track_id": "42"}
    replaced = _apply(scene, _edit("e0", "delete", "uav", 100_000, box=key), _cone("e1", "42"))
    assert _one(replaced.scene, "uav", 100_000, "42").category == "cone"
    assert (replaced.added, replaced.deleted) == (1, 1)
    message = _refusal(scene, {**_cone("e1"), "agent_id": "lorry"})
    assert message == (
        "edit e1 (add) cannot be applied: the scene has no agent 'lorry'. "
        "Its agents: mast, uav, vehicle."
    )


def test_add_in_the_body_frame_needs_a_pose_sample_at_that_time() -> None:
    scene = _tilted(_box("a", 0, "1", (0.0, 0.0, 0.0)), b_times=(0, 100))
    add = {**_cone("e1"), "agent_id": "b", "time_us": 50, "frame": "body"}
    assert _refusal(scene, add) == (
        "edit e1 (add) cannot be applied: the box is given in the body frame, and agent b has "
        "no pose at exactly 50 us, so nothing could place it in the scene. Give it in the "
        "world frame, or at the time of one of the agent's pose samples."
    )
    in_the_world = _apply(scene, {**add, "frame": "world"})
    assert in_the_world.scene.annotations[-1].frame is BoxFrame.WORLD
    at_a_sample = _apply(scene, {**add, "time_us": 100})
    assert at_a_sample.scene.annotations[-1].frame is BoxFrame.BODY
    assert in_world(at_a_sample.scene, at_a_sample.scene.annotations[-1]) is not None


def test_delete_removes_the_box_and_a_later_edit_of_it_is_refused() -> None:
    scene = cooperative_scene()
    key = {"track_id": "99"}
    delete = _edit("e1", "delete", "vehicle", 100_000, box=key)
    patched = _apply(scene, delete)
    assert len(patched.scene.annotations) == 8 and patched.deleted == 1
    assert all(box.track_id != "99" for box in patched.scene.annotations)
    again = _edit("e2", "set_class", "vehicle", 100_000, box=key, category="x")
    message = _refusal(scene, delete, again)
    assert message.startswith(
        "edit e2 (set_class) cannot be applied: agent vehicle at 100000 us has no box "
        "with track id '99' (it has 2 boxes)."
    )
    # Track 42 was shared by two agents; without the uav's box it is no longer a scene object.
    lone = _apply(scene, _edit("e1", "delete", "uav", 100_000, box={"track_id": "42"}))
    assert lone.scene.objects == ()


def test_keyframes_are_recorded_for_live_tracked_boxes_only() -> None:
    scene = cooperative_scene()
    key = {"track_id": "42"}
    first = _edit("k1", "keyframe", "vehicle", 200_000, box=key)
    second = _edit("k2", "keyframe", "vehicle", 100_000, box=key, note="checked against the sweep")
    patched = _apply(scene, first, second)
    assert patched.keyframes == (
        Keyframe("vehicle", "42", 100_000),
        Keyframe("vehicle", "42", 200_000),
    )
    assert patched.scene == scene and patched.edited == 0  # a keyframe is a mark, not a change
    undone = _apply(scene, first, second, _undo("u1"))
    assert undone.keyframes == (Keyframe("vehicle", "42", 200_000),)
    deleted = _apply(scene, first, _edit("d1", "delete", "vehicle", 200_000, box=key))
    assert deleted.keyframes == ()
    cone = row_digest(_one(scene, "vehicle", 200_000, None))
    message = _refusal(scene, _edit("k1", "keyframe", "vehicle", 200_000, box={"row": cone}))
    assert message.startswith("edit k1 (keyframe) cannot be applied: the box has no track id")


# --- box identity --------------------------------------------------------------------


def test_an_untracked_box_is_named_by_its_row_digest_even_after_it_was_edited() -> None:
    scene = cooperative_scene()
    sign = _one(scene, "uav", 100_000, None)
    key = {"row": row_digest(sign)}
    patched = _apply(
        scene,
        _edit("e1", "set_class", "uav", 100_000, box=key, category="board"),
        _edit("e2", "set_size", "uav", 100_000, box=key, size_lwh=[0.2, 1.0, 1.2]),
    )
    assert _one(patched.scene, "uav", 100_000, None) == replace(
        sign, category="board", size_lwh=(0.2, 1.0, 1.2)
    )
    # The digest names a row of one agent and time: the same digest elsewhere finds nothing.
    message = _refusal(scene, _edit("e1", "delete", "vehicle", 100_000, box=key))
    assert f"has no box whose row digest is {key['row']}" in message


def _twins(second_center: tuple[float, float, float]) -> Scene:
    first = _box("a", 0, "7", (1.0, 0.0, 0.0))
    return _tilted(first, replace(first, center=second_center), _box("a", 0, "8", (5.0, 0.0, 0.0)))


def test_an_ambiguous_track_id_is_an_error_that_lists_the_row_digests() -> None:
    scene = _twins((2.0, 0.0, 0.0))
    rows = sorted(row_digest(box) for box in scene.annotations[:2])
    message = _refusal(scene, _edit("e1", "delete", "a", 0, box={"track_id": "7"}))
    assert message == (
        "edit e1 (delete) cannot be applied: 2 boxes of agent a at 0 us have track id '7', so "
        "the key is ambiguous. Nothing was guessed. Name one box by its row digest: "
        f"{rows[0]}, {rows[1]}."
    )
    second = row_digest(scene.annotations[1])
    patched = _apply(scene, _edit("e1", "delete", "a", 0, box={"row": second}))
    assert patched.scene.annotations == (scene.annotations[0], scene.annotations[2])
    # With one of the two gone, the track id names the other again.
    after = _apply(
        scene,
        _edit("e1", "delete", "a", 0, box={"row": second}),
        _edit("e2", "set_class", "a", 0, box={"track_id": "7"}, category="van"),
    )
    assert after.scene.annotations[0].category == "van"


def test_identical_rows_cannot_be_told_apart_and_are_refused() -> None:
    scene = _twins((1.0, 0.0, 0.0))
    digest = row_digest(scene.annotations[0])
    message = _refusal(scene, _edit("e1", "delete", "a", 0, box={"row": digest}))
    assert message.startswith(
        "edit e1 (delete) cannot be applied: 2 boxes of agent a at 0 us are identical rows"
    )
    assert "Nothing was guessed" in message
    # Named by their track id they are refused the same way: a digest would not help.
    assert _refusal(scene, _edit("e1", "delete", "a", 0, box={"track_id": "7"})) == (
        "edit e1 (delete) cannot be applied: 2 boxes of agent a at 0 us are identical rows with "
        "track id '7', so no key can name one of them. Nothing was guessed; such boxes cannot "
        "be edited by a patch."
    )


def test_an_ambiguous_track_id_lists_only_the_digests_that_name_one_box() -> None:
    twin = _box("a", 0, "7", (1.0, 0.0, 0.0))
    other = replace(twin, center=(2.0, 0.0, 0.0))
    scene = _tilted(twin, other, twin)
    message = _refusal(scene, _edit("e1", "delete", "a", 0, box={"track_id": "7"}))
    assert message == (
        "edit e1 (delete) cannot be applied: 3 boxes of agent a at 0 us have track id '7', so "
        "the key is ambiguous. Nothing was guessed. Name one box by its row digest: "
        f"{row_digest(other)} (the others are identical rows, which no key can name)."
    )
    patched = _apply(scene, _edit("e1", "delete", "a", 0, box={"row": row_digest(other)}))
    assert patched.scene.annotations == (twin, twin)


def test_the_first_edit_that_cannot_be_applied_is_named() -> None:
    scene = cooperative_scene()
    good = _edit("e1", "set_class", "vehicle", 100_000, box={"track_id": "42"}, category="van")
    missing = _edit("e2", "delete", "vehicle", 300_000, box={"track_id": "42"})
    also_missing = _edit("e3", "delete", "mast", 0, box={"track_id": "8"})
    message = _refusal(scene, good, missing, also_missing)
    assert message.startswith(
        "edit e2 (delete) cannot be applied: agent vehicle at 300000 us has no box with track "
        "id '42' (it has 0 boxes)."
    )
    assert _apply(scene, good, missing, _undo("u1")).edited == 1  # an undone edit is not applied


# --- scene identity and determinism --------------------------------------------------


def test_a_patch_is_refused_for_a_scene_whose_boxes_changed() -> None:
    scene = cooperative_scene()
    document = _document(scene, *_moves("m1"))
    moved = replace(scene.annotations[8], center=(21.0, 2.0, 0.5))
    changed = replace(scene, annotations=(*scene.annotations[:8], moved))
    with pytest.raises(PatchError) as caught:
        apply_patch(changed, load_patch(document))
    message = str(caught.value)
    assert message.startswith(
        "patch review-1 was made for another state of scene 'coop-fixture': it records 9 boxes "
        f"with fingerprint {annotations_fingerprint(scene.annotations)[:12]}, and the scene now "
        f"has 9 boxes with fingerprint {annotations_fingerprint(changed.annotations)[:12]}."
    )
    assert message.endswith("or start a new patch.")
    fewer = replace(scene, annotations=scene.annotations[1:], objects=())
    with pytest.raises(PatchError, match="the scene now has 8 boxes"):
        apply_patch(fewer, load_patch(document))


def test_a_patch_is_refused_for_another_scene_and_accepts_another_row_order() -> None:
    scene = cooperative_scene()
    document = _document(scene, *_moves("m1"))
    with pytest.raises(PatchError, match="belongs to scene 'coop-fixture', and this is scene 'x'"):
        apply_patch(replace(scene, scene_id="x"), load_patch(document))
    shuffled = replace(scene, annotations=tuple(reversed(scene.annotations)))
    patched = apply_patch(shuffled, load_patch(document))
    assert _one(patched.scene, "vehicle", 100_000, "42").center == (1.0, 0.0, 0.0)
    assert [box.track_id for box in patched.scene.annotations] == [
        box.track_id for box in shuffled.annotations
    ]


def test_applying_is_deterministic_and_changes_neither_the_scene_nor_the_document() -> None:
    scene = cooperative_scene()
    document = _document(scene, *_every_entry())
    kept = copy.deepcopy(document)
    first = apply_patch(scene, load_patch(document))
    second = apply_patch(cooperative_scene(), load_patch(copy.deepcopy(document)))
    assert first == second
    assert document == kept and scene == cooperative_scene()
    assert first.keyframes == (Keyframe("vehicle", "42", 200_000),)
    assert (first.edited, first.added, first.deleted) == (1, 0, 0)


# --- propagation across agents -------------------------------------------------------


def test_a_body_box_is_carried_to_the_world_and_to_another_agents_body_frame() -> None:
    box = _box("a", 0, "7", C_A)
    scene = _tilted(box)
    world = in_world(scene, box)
    assert world is not None and world.frame is BoxFrame.WORLD
    # c_W = Rz(90) Rx(30) c_A + t_A. Rx(30) first: (2, cos 30 - 0.25, 0.5 + 0.5 cos 30).
    assert world.center == pytest.approx((9.383974596215562, 22.0, 1.9330127018922193), abs=1e-12)
    assert world.center == pytest.approx(C_W, abs=1e-12)
    swapped_order = (9.0, 20.0 + 2.0 * COS30 - 0.25, 1.0 + 1.0 + 0.5 * COS30)
    assert math.dist(world.center, swapped_order) > 0.5
    # Q_W = R_A for a level box: its x axis points along world +y, its z axis leans to +x.
    assert world.box_from_rpy.apply((1.0, 0.0, 0.0)) == pytest.approx((0.0, 1.0, 0.0), abs=1e-12)
    assert world.box_from_rpy.apply((0.0, 0.0, 1.0)) == pytest.approx((0.5, 0.0, COS30), abs=1e-12)
    assert rpy_deg(world.box_from_rpy) == pytest.approx((30.0, 0.0, 90.0), abs=1e-9)

    carried = propagate_to_agent(scene, box, "b")
    assert carried.reason is None and carried.pose_time_us == 0
    assert carried.world == replace(world, agent_id="b", visibility=None)
    body = carried.body
    assert body is not None and body.frame is BoxFrame.BODY and body.agent_id == "b"
    # c_B = R_B^T (c_W - t_B), and R_B^T sends (x, y, z) to (-x, z, y).
    assert body.center == pytest.approx((-0.383974596215562, -0.0669872981077807, 0.0), abs=1e-12)
    assert body.center == pytest.approx(C_B, abs=1e-12)
    # Q_B = R_B^T Q_W: the box's x axis, world +y, is b's +z.
    assert body.box_from_rpy.apply((1.0, 0.0, 0.0)) == pytest.approx((0.0, 0.0, 1.0), abs=1e-12)
    assert (body.track_id, body.category, body.size_lwh) == ("7", "car", SIZE)
    assert body.visibility is None and box.visibility == 0.5


def test_a_to_world_to_b_and_back_to_the_world_is_the_same_box() -> None:
    box = _box("a", 0, "7", C_A, rotation=SE3.from_rpy_deg(5.0, -10.0, 40.0))
    scene = _tilted(box)
    carried = propagate_to_agent(scene, box, "b")
    assert carried.world is not None and carried.body is not None
    again = in_world(scene, carried.body)
    assert again is not None
    assert again.center == pytest.approx(carried.world.center, abs=1e-12)
    assert again.box_from_rpy.almost_equal(carried.world.box_from_rpy, abs_tol=1e-12)
    back = propagate_to_agent(scene, carried.body, "a").body
    assert back is not None and back.center == pytest.approx(C_A, abs=1e-12)
    assert back.box_from_rpy.almost_equal(box.box_from_rpy, abs_tol=1e-12)


def test_a_world_box_needs_no_pose_of_its_own_agent() -> None:
    box = _box("a", 500, "7", C_W, frame=BoxFrame.WORLD)
    scene = _tilted(box, b_times=(500,))
    assert in_world(scene, box) is box
    carried = propagate_to_agent(scene, box, "b")
    assert carried.body is not None and carried.body.center == pytest.approx(C_B, abs=1e-12)


def test_no_pose_at_the_time_is_reported_and_never_filled_in() -> None:
    box = _box("a", 0, "7", C_A)
    scene = _tilted(box, b_times=(-100, 100))
    carried = propagate_to_agent(scene, box, "b")
    assert (carried.world, carried.body, carried.pose_time_us) == (None, None, None)
    assert carried.reason == "no pose: agent b has no pose at exactly 0 us"
    assert pose_at(scene.agent("b"), 0) is None
    close = propagate_to_agent(scene, box, "b", nearest_within_us=99)
    assert close.reason == "no pose: agent b has no pose at exactly 0 us or within 99 us of it"
    # Asked for the nearest pose within 100 us: the tie keeps the earlier sample.
    near = propagate_to_agent(scene, box, "b", nearest_within_us=100)
    assert near.reason is None and near.pose_time_us == -100
    assert near.body is not None and near.body.time_us == -100
    assert near.body.center == pytest.approx(C_B, abs=1e-12)
    no_poses = _scene((scene.agent("a"), Agent("b", AgentType.UAV, ())), (box,))
    assert propagate_to_agent(no_poses, box, "b", nearest_within_us=10**9).body is None
    with pytest.raises(ValueError, match="nearest_within_us"):
        pose_at(scene.agent("b"), 0, nearest_within_us=-1)


def test_a_body_box_whose_own_agent_has_no_pose_cannot_be_placed() -> None:
    box = _box("a", 250, "7", C_A)
    scene = _tilted(box, b_times=(250,))
    assert in_world(scene, box) is None
    carried = propagate_to_agent(scene, box, "b", nearest_within_us=1000)
    assert carried.reason == "no pose: agent a has no pose at exactly 250 us"
    with pytest.raises(KeyError):
        propagate_to_agent(scene, box, "nobody")


def test_roll_pitch_and_yaw_follow_the_scene_formats_rotation_order() -> None:
    for angles in ((10.0, 20.0, 30.0), (-170.0, -45.0, 179.0), (0.0, 0.0, -90.0)):
        assert rpy_deg(SE3.from_rpy_deg(*angles)) == pytest.approx(angles, abs=1e-9)
    assert rpy_deg(HALF_TURN) == (0.0, 0.0, 180.0)
    for rotation in (POSE_A, POSE_B, SE3.from_rpy_deg(3.0, -7.0, 123.0)):
        assert rpy_deg(rotation)[2] == yaw_deg(rotation)
    # Nose straight down: roll and yaw turn about one axis, so roll is 0 and yaw carries both.
    straight_down = SE3.from_rpy_deg(20.0, 90.0, 50.0)
    roll, pitch, yaw = rpy_deg(straight_down)
    assert roll == 0.0 and pitch == pytest.approx(90.0, abs=1e-4)
    assert SE3.from_rpy_deg(roll, pitch, yaw).almost_equal(straight_down, abs_tol=1e-6)


# --- propagation along a track -------------------------------------------------------


def _keyframe(
    time_us: int,
    center: tuple[float, float, float],
    rotation: SE3 = LEVEL,
    size: tuple[float, float, float] = SIZE,
) -> Annotation:
    return _box("a", time_us, "7", center, frame=BoxFrame.WORLD, rotation=rotation, size=size)


QUARTERS = (100_000, 200_000, 300_000)


def test_centre_and_size_are_linear_between_two_keyframes() -> None:
    first = _keyframe(0, (0.0, 0.0, 0.0))
    second = _keyframe(400_000, (8.0, 4.0, 2.0), size=(6.0, 2.0, 2.5))
    boxes = interpolate_world(first, second, QUARTERS)
    assert [box.time_us for box in boxes] == [100_000, 200_000, 300_000]
    assert [box.center for box in boxes] == [(2.0, 1.0, 0.5), (4.0, 2.0, 1.0), (6.0, 3.0, 1.5)]
    assert [box.size_lwh for box in boxes] == [(4.5, 2.0, 1.75), (5.0, 2.0, 2.0), (5.5, 2.0, 2.25)]
    for box in boxes:
        assert (box.agent_id, box.track_id, box.category) == ("a", "7", "car")
        assert box.frame is BoxFrame.WORLD and box.visibility is None
        assert box.box_from_rpy.almost_equal(LEVEL, abs_tol=1e-12)


def test_yaw_takes_the_shorter_arc_across_the_wrap() -> None:
    first = _keyframe(0, (0.0, 0.0, 0.0), SE3.from_rpy_deg(0.0, 0.0, 170.0))
    second = _keyframe(400_000, (0.0, 0.0, 0.0), SE3.from_rpy_deg(0.0, 0.0, -170.0))
    boxes = interpolate_world(first, second, QUARTERS)
    for box, expected in zip(boxes, (175.0, 180.0, -175.0), strict=True):
        assert _yaw_is(box.box_from_rpy, expected), rpy_deg(box.box_from_rpy)
    back = interpolate_world(replace(second, time_us=0), replace(first, time_us=400_000), QUARTERS)
    for box, expected in zip(back, (-175.0, 180.0, 175.0), strict=True):
        assert _yaw_is(box.box_from_rpy, expected), rpy_deg(box.box_from_rpy)


def test_exactly_half_a_turn_goes_the_increasing_way() -> None:
    level = _keyframe(0, (0.0, 0.0, 0.0))
    turned = _keyframe(400_000, (0.0, 0.0, 0.0), HALF_TURN)
    assert rpy_deg(turned.box_from_rpy)[2] - rpy_deg(level.box_from_rpy)[2] == 180.0
    boxes = interpolate_world(level, turned, QUARTERS)
    for box, expected in zip(boxes, (45.0, 90.0, 135.0), strict=True):
        assert _yaw_is(box.box_from_rpy, expected), rpy_deg(box.box_from_rpy)
    # From 180 back to 0 the difference is again exactly half a turn: 225, 270, 315 degrees.
    back = interpolate_world(replace(turned, time_us=0), replace(level, time_us=400_000), QUARTERS)
    for box, expected in zip(back, (-135.0, -90.0, -45.0), strict=True):
        assert _yaw_is(box.box_from_rpy, expected), rpy_deg(box.box_from_rpy)


def test_half_a_turn_read_back_from_rotations_does_not_depend_on_rounding() -> None:
    # Yaw 90 and -90 are half a turn apart, but the angles read back from the two
    # quaternions need not differ by exactly 180.0: either order must still increase.
    left = _keyframe(0, (0.0, 0.0, 0.0), SE3.from_rpy_deg(0.0, 0.0, 90.0))
    right = _keyframe(400_000, (0.0, 0.0, 0.0), SE3.from_rpy_deg(0.0, 0.0, -90.0))
    forth = interpolate_world(left, right, QUARTERS)
    for box, expected in zip(forth, (135.0, 180.0, -135.0), strict=True):
        assert _yaw_is(box.box_from_rpy, expected), rpy_deg(box.box_from_rpy)
    back = interpolate_world(replace(right, time_us=0), replace(left, time_us=400_000), QUARTERS)
    for box, expected in zip(back, (-45.0, 0.0, 45.0), strict=True):
        assert _yaw_is(box.box_from_rpy, expected), rpy_deg(box.box_from_rpy)
    # A difference that misses half a turn by 1e-10 degrees on the far side is still a tie ...
    level = _keyframe(0, (0.0, 0.0, 0.0))
    nearly = _keyframe(400_000, (0.0, 0.0, 0.0), SE3.from_rpy_deg(0.0, 0.0, 180.0 + 1e-10))
    assert rpy_deg(nearly.box_from_rpy)[2] < 0.0
    tie = interpolate_world(level, nearly, QUARTERS)
    for box, expected in zip(tie, (45.0, 90.0, 135.0), strict=True):
        assert _yaw_is(box.box_from_rpy, expected), rpy_deg(box.box_from_rpy)
    # ... and one that misses it by a thousandth of a degree takes its shorter arc.
    past = _keyframe(400_000, (0.0, 0.0, 0.0), SE3.from_rpy_deg(0.0, 0.0, 180.001))
    shorter = interpolate_world(level, past, QUARTERS)
    for box, expected in zip(shorter, (-45.0, -90.0, -135.0), strict=True):
        assert abs(rpy_deg(box.box_from_rpy)[2] - expected) < 0.001, rpy_deg(box.box_from_rpy)


def test_pitch_is_linear_and_never_turns_the_box_upside_down() -> None:
    down = _keyframe(0, (0.0, 0.0, 0.0), SE3.from_rpy_deg(0.0, 90.0, 0.0))
    up = _keyframe(400_000, (0.0, 0.0, 0.0), SE3.from_rpy_deg(0.0, -90.0, 0.0))
    boxes = interpolate_world(down, up, QUARTERS)
    for box, expected in zip(boxes, (45.0, 0.0, -45.0), strict=True):
        assert rpy_deg(box.box_from_rpy)[1] == pytest.approx(expected, abs=1e-4)
        assert box.box_from_rpy.apply((0.0, 0.0, 1.0))[2] > 0.7  # its top stays up
    # Halfway the box is level; through 180 degrees it would be on its roof, z axis down.
    assert boxes[1].box_from_rpy.apply((0.0, 0.0, 1.0)) == pytest.approx((0.0, 0.0, 1.0), abs=1e-5)
    assert boxes[1].box_from_rpy.apply((1.0, 0.0, 0.0)) == pytest.approx((1.0, 0.0, 0.0), abs=1e-5)


def test_roll_and_pitch_move_linearly_with_the_yaw() -> None:
    first = _keyframe(0, (0.0, 0.0, 0.0), SE3.from_rpy_deg(10.0, -20.0, 0.0))
    second = _keyframe(400_000, (0.0, 0.0, 0.0), SE3.from_rpy_deg(30.0, 20.0, 40.0))
    boxes = interpolate_world(first, second, QUARTERS)
    expected = ((15.0, -10.0, 10.0), (20.0, 0.0, 20.0), (25.0, 10.0, 30.0))
    for box, angles in zip(boxes, expected, strict=True):
        assert rpy_deg(box.box_from_rpy) == pytest.approx(angles, abs=1e-9)


def test_nothing_is_produced_at_or_outside_the_keyframes() -> None:
    first = _keyframe(100_000, (0.0, 0.0, 0.0))
    second = _keyframe(300_000, (4.0, 0.0, 0.0))
    assert interpolate_world(first, second, (0, 99_999, 100_000, 300_000, 300_001, 900_000)) == ()
    boxes = interpolate_world(first, second, (250_000, 0, 150_000, 250_000, 400_000))
    assert [(box.time_us, box.center[0]) for box in boxes] == [(150_000, 1.0), (250_000, 3.0)]
    with pytest.raises(ValueError, match="later than the first"):
        interpolate_world(second, first, QUARTERS)
    with pytest.raises(ValueError, match="world frame"):
        interpolate_world(replace(first, frame=BoxFrame.BODY), second, QUARTERS)


def _turning_scene(*boxes: Annotation) -> Scene:
    """Agent t stands at the origin and turns by 90 degrees every 100 ms."""
    poses = tuple(
        StampedPose(step * 100_000, SE3.from_rpy_deg(0.0, 0.0, 90.0 * step)) for step in range(4)
    )
    return _scene((Agent("t", AgentType.VEHICLE, poses),), boxes)


def test_a_track_is_interpolated_in_the_world_frame_not_in_the_moving_body_frame() -> None:
    # One parked object at world (10, 0, 0), seen by the turning agent at 0 and at 200 ms.
    first = _box("t", 0, "7", (10.0, 0.0, 0.0))
    second = _box("t", 200_000, "7", (-10.0, 0.0, 0.0), rotation=SE3.from_rpy_deg(0.0, 0.0, 180.0))
    scene = _turning_scene(first, second)
    (middle,) = interpolate_track(scene, first, second)
    assert (middle.time_us, middle.frame, middle.agent_id) == (100_000, BoxFrame.BODY, "t")
    # In the world the object did not move, so at 100 ms (agent yaw 90) it is at body (0, -10, 0).
    # Interpolating the two body centres instead would put it at the agent's own position.
    assert middle.center == pytest.approx((0.0, -10.0, 0.0), abs=1e-9)
    assert _yaw_is(middle.box_from_rpy, -90.0)
    world = in_world(scene, middle)
    assert world is not None and world.center == pytest.approx((10.0, 0.0, 0.0), abs=1e-9)
    assert _yaw_is(world.box_from_rpy, 0.0)


def test_a_track_uses_the_agents_pose_times_strictly_between_the_keyframes() -> None:
    first = _box("t", 0, "7", (0.0, 0.0, 0.0), frame=BoxFrame.WORLD)
    second = _box("t", 300_000, "7", (3.0, 0.0, 0.0), frame=BoxFrame.WORLD)
    scene = _turning_scene(first, second)
    boxes = interpolate_track(scene, first, second)
    assert [(box.time_us, box.frame) for box in boxes] == [
        (100_000, BoxFrame.WORLD),
        (200_000, BoxFrame.WORLD),
    ]
    assert boxes[0].center == pytest.approx((1.0, 0.0, 0.0), abs=1e-12)
    assert boxes[1].center == pytest.approx((2.0, 0.0, 0.0), abs=1e-12)
    neighbours = _box("t", 100_000, "7", (1.0, 0.0, 0.0), frame=BoxFrame.WORLD)
    assert interpolate_track(scene, first, neighbours) == ()


def test_keyframes_of_a_track_are_checked_before_anything_is_interpolated() -> None:
    first = _box("t", 0, "7", (10.0, 0.0, 0.0))
    second = _box("t", 200_000, "7", (-10.0, 0.0, 0.0))
    scene = _turning_scene(first, second)
    with pytest.raises(ValueError, match="same track id"):
        interpolate_track(scene, first, replace(second, track_id="8"))
    with pytest.raises(ValueError, match="one agent"):
        interpolate_track(scene, replace(first, track_id=None), second)
    with pytest.raises(ValueError, match="same frame"):
        interpolate_track(scene, first, replace(second, frame=BoxFrame.WORLD))
    with pytest.raises(ValueError, match="no pose: agent t has no pose at a keyframe's time"):
        interpolate_track(scene, first, replace(second, time_us=250_000))


def test_keyframes_marked_in_a_patch_anchor_the_interpolation() -> None:
    first = _box("t", 0, "7", (10.0, 0.0, 0.0))
    second = _box("t", 200_000, "7", (-10.0, 0.0, 0.0), rotation=SE3.from_rpy_deg(0.0, 0.0, 180.0))
    stray = _box("t", 300_000, "7", (0.0, 5.0, 0.0))
    scene = _turning_scene(first, second, stray)
    key = {"track_id": "7"}
    patched = _apply(
        scene,
        _edit("k1", "keyframe", "t", 0, box=key),
        _edit("e1", "set_center", "t", 200_000, box=key, frame="world", center=[12.0, 0.0, 0.0]),
        _edit("k2", "keyframe", "t", 200_000, box=key),
    )
    assert patched.keyframes == (Keyframe("t", "7", 0), Keyframe("t", "7", 200_000))
    start, end = (_one(patched.scene, "t", mark.time_us, "7") for mark in patched.keyframes)
    (middle,) = interpolate_track(patched.scene, start, end)
    world = in_world(patched.scene, middle)
    assert world is not None and world.center == pytest.approx((11.0, 0.0, 0.0), abs=1e-9)
    # The box at 300 ms is not a keyframe: it anchors nothing and nothing is produced for it.
    assert middle.time_us == 100_000


# --- the patched scene on disk --------------------------------------------------------


def _prepared(tmp_path: Path) -> tuple[Scene, Path]:
    scene = cooperative_scene()
    folder = tmp_path / "scenes" / scene.scene_id
    write_scene(scene, folder)
    return scene, folder


def test_a_patched_scene_written_as_a_prepared_scene_reads_back_exactly(tmp_path: Path) -> None:
    scene, folder = _prepared(tmp_path)
    before = _hashes(folder)
    key = {"track_id": "42"}
    centre = [18.1, 0.9, 0.4]
    document = _document(
        scene,
        *_every_entry()[:6],
        _edit("w1", "set_center", "uav", 100_000, box=key, frame="world", center=centre),
    )
    patched = apply_patch(read_scene(folder), load_patch(document))
    assert patched == apply_patch(scene, load_patch(document))
    out = tmp_path / "patched"
    write_scene(patched.scene, out)  # the writer accepts the new shared-id table
    again = read_scene(out)
    assert again.annotations == patched.scene.annotations
    assert again == replace(patched.scene, objects=again.objects)
    assert set(again.objects) == set(patched.scene.objects)
    assert _hashes(folder) == before  # the scene that was read is unchanged
    # The uav's box was given in the world frame and is stored in its body frame.
    assert _one(again, "uav", 100_000, "42").center == pytest.approx((8.1, -4.1, -24.6), abs=1e-12)


# --- where a patch lives -------------------------------------------------------------


def test_a_patch_file_beside_the_scenes_is_read_back_and_is_not_taken_for_a_scene(
    tmp_path: Path,
) -> None:
    scene, _folder = _prepared(tmp_path)
    assert PATCHES_DIR == "annotation-patches"
    path = tmp_path / "scenes" / PATCHES_DIR / scene.scene_id / "review-1.json"
    path.parent.mkdir(parents=True)
    document = _document(scene, *_moves("m1"))
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    assert read_document(path) == document
    assert load_patch(read_document(path)) == load_patch(document)
    assert [found.name for found in scene_directories(tmp_path / "scenes")] == ["coop-fixture"]


def test_an_unreadable_patch_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(PatchError, match="cannot read .* as a patch file"):
        read_document(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(PatchError, match="A patch is one JSON object in a UTF-8 text file"):
        read_document(broken)
    broken.write_text("[" * 100_000, encoding="utf-8")  # nested deeper than the parser goes
    with pytest.raises(PatchError, match="as a patch file"):
        read_document(broken)
    broken.write_bytes(b"\xff\xfe{}")
    with pytest.raises(PatchError, match="as a patch file"):
        read_document(broken)


# --- command line --------------------------------------------------------------------


def _run(capsys: pytest.CaptureFixture[str], *argv: object) -> tuple[int, str, str]:
    code = 0
    try:
        cli.main(["patches", *(str(item) for item in argv)])
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_command_line_checks_a_patch_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scene, _folder = _prepared(tmp_path)
    root = tmp_path / "scenes"
    path = root / "annotation-patches" / "coop-fixture" / "review-1.json"
    path.parent.mkdir(parents=True)
    m1, m2 = _moves("m1", "m2")
    mark = _edit("k1", "keyframe", "vehicle", 200_000, box={"track_id": "42"})
    path.write_text(json.dumps(_document(scene, m1, m2, _undo("u1"), mark)), encoding="utf-8")
    before = _hashes(root)  # the scene's files and the patch file

    code, out, err = _run(capsys, "check", path, "--scenes", root, "--history")
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "patch review-1 for scene coop-fixture: format ok, 4 log entries, 2 edits in effect, "
        "1 undone",
        "  m1  edit  set_center applied",
        "  m2  edit  set_center undone",
        "  u1  undo  of m2",
        "  k1  edit  keyframe applied",
        "applies: 9 boxes before, 9 after (1 edited, 0 added, 0 deleted), 1 keyframe",
    ]
    code, out, err = _run(capsys, "check", path)
    assert (code, err, len(out.splitlines())) == (0, "", 1)

    assert _hashes(root) == before  # nothing read was changed and nothing was added
    assert sorted(item.name for item in root.iterdir()) == ["annotation-patches", "coop-fixture"]

    single = tmp_path / "single.json"  # a patch file may be anywhere; counts of one read well
    single.write_text(json.dumps(_document(scene, m1)), encoding="utf-8")
    code, out, err = _run(capsys, "check", single, "--scenes", root)
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "patch review-1 for scene coop-fixture: format ok, 1 log entry, 1 edit in effect, 0 undone",
        "applies: 9 boxes before, 9 after (1 edited, 0 added, 0 deleted), 0 keyframes",
    ]


def test_the_command_line_reports_problems_and_exits_with_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scene, _folder = _prepared(tmp_path)
    root = tmp_path / "scenes"
    path = tmp_path / "patch.json"

    document = _document(scene, _undo("u1"))
    document["author"] = "someone"
    path.write_text(json.dumps(document), encoding="utf-8")
    code, out, err = _run(capsys, "check", path, "--scenes", root)
    assert (code, out) == (1, "")
    assert err.splitlines() == [
        f"{path} is not a usable annotation patch, 2 problems:",
        "  $.author: is not part of an annotation patch",
        "  $.log[0]: undo, but no edit is in effect at this point of the log",
        "Correct the file and check it again.",
    ]
    del document["author"]
    path.write_text(json.dumps(document), encoding="utf-8")
    code, out, err = _run(capsys, "check", path)
    assert code == 1 and err.splitlines()[0].endswith("not a usable annotation patch, 1 problem:")

    missing = _edit("e1", "delete", "vehicle", 100_000, box={"track_id": "1000"})
    path.write_text(json.dumps(_document(scene, missing)), encoding="utf-8")
    code, out, err = _run(capsys, "check", path, "--scenes", root)
    assert code == 1 and out.count("\n") == 1
    assert err.startswith("edit e1 (delete) cannot be applied: agent vehicle at 100000 us has no")
    code, out, err = _run(capsys, "check", path)  # the format alone is fine
    assert (code, err) == (0, "")

    code, _out, err = _run(capsys, "check", path, "--scenes", tmp_path)
    assert code == 1 and "has no scene directory named 'coop-fixture'" in err
    code, _out, err = _run(capsys, "check", tmp_path / "none.json")
    assert code == 1 and "as a patch file" in err

    # A patch that names a place outside --scenes as its scene is stopped by the checker,
    # before any folder is looked at; one that names another scene's folder is refused.
    (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")
    climbing = _document(scene)
    climbing["scene"]["scene_id"] = ".."
    path.write_text(json.dumps(climbing), encoding="utf-8")
    code, out, err = _run(capsys, "check", path, "--scenes", root)
    assert (code, out) == (1, "")
    assert "$.scene.scene_id: must be one folder name, without a path separator" in err
    write_scene(scene, root / "renamed")
    renamed = _document(scene)
    renamed["scene"]["scene_id"] = "renamed"
    path.write_text(json.dumps(renamed), encoding="utf-8")
    code, _out, err = _run(capsys, "check", path, "--scenes", root)
    assert code == 1 and "belongs to scene 'renamed', and this is scene 'coop-fixture'" in err
    assert sorted(item.name for item in root.iterdir()) == ["coop-fixture", "renamed"]


def test_a_link_in_place_of_the_scene_folder_is_not_followed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scene, folder = _prepared(tmp_path)
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / scene.scene_id).symlink_to(folder, target_is_directory=True)
    path = tmp_path / "patch.json"
    path.write_text(json.dumps(_document(scene)), encoding="utf-8")
    code, _out, err = _run(capsys, "check", path, "--scenes", linked)
    assert code == 1 and err.startswith("unsafe scene path: 'coop-fixture' is a symlink. A scene")
    assert err.rstrip().endswith("point --scenes at the directory that holds the scene itself.")
    code, _out, err = _run(capsys, "check", path, "--scenes", tmp_path / "scenes")
    assert (code, err) == (0, "")


def test_the_command_line_reports_a_scene_it_cannot_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scene, folder = _prepared(tmp_path)
    path = tmp_path / "patch.json"
    path.write_text(json.dumps(_document(scene)), encoding="utf-8")
    (folder / "annotations.parquet").write_bytes(b"not a parquet file")
    code, out, err = _run(capsys, "check", path, "--scenes", tmp_path / "scenes")
    assert code == 1 and out.count("\n") == 1
    assert err.startswith("cannot read the scene: ")
    assert err.rstrip().endswith("(`coperceive validate` reports what is wrong with one).")
