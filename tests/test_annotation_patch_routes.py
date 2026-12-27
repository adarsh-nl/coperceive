# SPDX-License-Identifier: Apache-2.0
"""The app's annotation patch routes, and each box's key in the frame document."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, cast, get_args

import pytest
from coperceive.app import patch_views
from coperceive.app.server import create_app
from coperceive.model import SCHEMA_VERSION, Scene
from coperceive.patches import files
from coperceive.patches.apply import apply_patch, apply_patch_with_keys
from coperceive.patches.files import (
    WRITING_SUFFIX,
    PatchConflict,
    PatchMissing,
    append_entry,
    create_patch,
)
from coperceive.patches.format import (
    OPS,
    PATCHES_DIR,
    BoxKey,
    PatchError,
    check_patch,
    load_patch,
    new_patch,
    next_targets,
    read_document,
    row_digest,
)
from coperceive.remote_view.scenes import DiskCache, RemoteScenes
from coperceive.store import read_scene, write_scene
from coperceive.viewdata import frame_document
from fastapi.testclient import TestClient

from tests.cooperative import cooperative_scene

SCENE = "coop-fixture"
CSRF = {"X-Coperceive-Request": "1"}
# Spaces, quotes, $, backticks and a letter outside ASCII (one that Latin-1 can also
# encode, so the test does not depend on the file-name encoding of the machine).
SHELLY = " 'q' \"d\" $HOME `x` \u00fc"
MOVE = {
    "op": "set_center",
    "agent_id": "vehicle",
    "time_us": 100_000,
    "box": {"track_id": "42"},
    "frame": "body",
    "center": [1.0, 0.0, 0.0],
}
CONE = {
    "op": "add",
    "agent_id": "vehicle",
    "time_us": 100_000,
    "frame": "world",
    "track_id": None,
    "category": "cone",
    "center": [3.0, 4.0, 0.0],
    "rotation": [1.0, 0.0, 0.0, 0.0],
    "size_lwh": [0.3, 0.3, 0.3],
}
DROP = {"op": "delete", "agent_id": "uav", "time_us": 100_000, "box": {"track_id": "5"}}
MARK = {"op": "keyframe", "agent_id": "vehicle", "time_us": 100_000, "box": {"track_id": "42"}}


def _prepared(scenes: Path) -> Path:
    scene = cooperative_scene()
    folder = scenes / scene.scene_id
    write_scene(scene, folder)
    marker = {"scene_id": scene.scene_id, "schema_version": SCHEMA_VERSION, "adapter": "fixture"}
    (folder / "COMPLETE.json").write_text(json.dumps(marker), encoding="utf-8")
    return folder


def _client(scenes: Path, *, prepare: bool = True, token: str | None = None, **options: Any) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, text and JSON.
    if prepare:
        _prepared(scenes)
    return TestClient(create_app(root=scenes, token=token, **options))


def _base(patch_id: str = "review-1") -> str:
    return f"/api/scenes/{SCENE}/patches/{patch_id}"


def _begin(client: Any, patch_id: object, scene_id: str = SCENE) -> Any:
    url = f"/api/scenes/{scene_id}/patches"
    return client.post(url, json={"patch_id": patch_id}, headers=CSRF)


def _start(client: Any, patch_id: str = "review-1") -> dict[str, Any]:
    response = _begin(client, patch_id)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _post(
    client: Any, what: str, expected: int, body: dict[str, Any] | None = None, patch: str = ""
) -> Any:
    payload = {"expected_entries": expected, **(body or {})}
    return client.post(f"{_base(patch or 'review-1')}/{what}", json=payload, headers=CSRF)


def _ok(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _file(scenes: Path, patch_id: str = "review-1") -> Path:
    return scenes / PATCHES_DIR / SCENE / f"{patch_id}.json"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _scene(scenes: Path) -> Scene:
    return read_scene(scenes / SCENE, points=False)


# --- the frame document carries each box's key ------------------------------------------


def test_each_box_of_the_frame_document_carries_its_row_digest(tmp_path: Path) -> None:
    client = _client(tmp_path)
    scene = _scene(tmp_path)
    times = sorted({box.time_us for box in scene.annotations})
    assert len(times) == 3 and any(box.track_id is None for box in scene.annotations)
    for time_us in times:
        boxes = _ok(client.get(f"/api/scenes/{SCENE}/frame?time_us={time_us}"))["boxes"]
        expected = [box for box in scene.annotations if box.time_us == time_us]
        assert [row["row_digest"] for row in boxes] == [row_digest(box) for box in expected]
        assert [row["track_id"] for row in boxes] == [box.track_id for box in expected]
        assert all("added_by" not in row for row in boxes)


def test_keys_name_each_box_of_a_patched_scene_by_its_original_row_or_its_add() -> None:
    scene = cooperative_scene()
    document = cast(dict[str, Any], new_patch(scene, "review-1"))
    document["log"] = [
        {"id": "e1", "entry": "edit", **MOVE},
        {"id": "e2", "entry": "edit", **CONE},
        {"id": "e3", "entry": "edit", **DROP},
    ]
    patched, keys = apply_patch_with_keys(scene, load_patch(document))
    assert patched == apply_patch(scene, load_patch(document))
    assert len(keys) == len(patched.scene.annotations)
    original = {row_digest(box): box for box in scene.annotations}
    for box, key in zip(patched.scene.annotations, keys, strict=True):
        if key.added_by is not None:
            assert key == BoxKey(added_by="e2") and box.category == "cone"
            continue
        assert key.row is not None and key.track_id is None
        before = original[key.row]  # the scene's own row, also for the moved box
        assert (before.agent_id, before.time_us) == (box.agent_id, box.time_us)
        assert before.track_id == box.track_id
        if (box.agent_id, box.time_us, box.track_id) == ("vehicle", 100_000, "42"):
            assert (box.center, before.center) == ((1.0, 0.0, 0.0), (8.0, 1.0, 0.5))
    assert sum(1 for key in keys if key.added_by is not None) == 1


# --- start, list and history -------------------------------------------------------------


def test_a_patch_started_by_the_route_is_the_writers_file_and_is_listed(tmp_path: Path) -> None:
    scenes = tmp_path / f"scenes{SHELLY}"
    client = _client(scenes)
    listed = _ok(client.get(f"/api/scenes/{SCENE}/patches"))
    assert listed == {"scene_id": SCENE, "available": True, "reason": None, "patches": []}
    assert not (scenes / PATCHES_DIR).exists()  # listing creates nothing

    started = _start(client)
    assert started == {
        "scene_id": SCENE,
        "patch_id": "review-1",
        "entries": 0,
        "edits_in_effect": 0,
        "undone": 0,
        "undo_target": None,
        "redo_target": None,
        "history": [],
    }
    path = _file(scenes)
    assert read_document(path) == new_patch(_scene(scenes), "review-1")
    expected = scenes / "elsewhere"
    create_patch(expected, _scene(scenes), "review-1")  # the CLI's writer: the same bytes
    assert path.read_bytes() == _file(expected).read_bytes()

    listed = _ok(client.get(f"/api/scenes/{SCENE}/patches"))
    assert listed["patches"] == [
        {
            "patch_id": "review-1",
            "problem": None,
            "entries": 0,
            "edits_in_effect": 0,
            "matches_scene": True,
        }
    ]
    assert _ok(client.get(f"{_base()}/history")) == started


def test_a_patch_is_never_overwritten_and_a_refused_id_writes_nothing(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _start(client)
    path = _file(tmp_path)
    text = path.read_text(encoding="utf-8").replace('"log": []', '"log": [ ]')
    path.write_text(text, encoding="utf-8")  # someone's work in that file
    before = _sha(path)
    again = _begin(client, "review-1")
    assert again.status_code == 409
    assert "already exists" in again.json()["detail"]
    assert "never overwritten" in again.json()["detail"]
    assert _sha(path) == before
    for patch_id, words in (
        ("../up", "cannot be a patch id"),
        ("CON", "names a device on Windows"),
        ("x.example.org", "looks like a host name"),
    ):
        refused = _begin(client, patch_id)
        assert refused.status_code == 400 and words in refused.json()["detail"], refused.text
    assert _begin(client, 7).status_code == 422  # a number is not taken for an id
    assert sorted(item.name for item in path.parent.iterdir()) == ["review-1.json"]


def test_a_file_that_is_not_a_usable_patch_is_listed_with_its_problem(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _start(client)
    folder = _file(tmp_path).parent
    (folder / "broken.json").write_text("{", encoding="utf-8")
    other = cast(dict[str, Any], new_patch(_scene(tmp_path), "elsewhere"))
    (folder / "renamed.json").write_text(json.dumps(other), encoding="utf-8")
    stale = cast(dict[str, Any], new_patch(_scene(tmp_path), "stale"))
    stale["scene"]["annotations_sha256"] = "0" * 64
    (folder / "stale.json").write_text(json.dumps(stale), encoding="utf-8")
    (folder / "notes.txt").write_text("not a patch", encoding="utf-8")
    (folder / f"review-1.json{WRITING_SUFFIX}").write_text("", encoding="utf-8")
    listed = _ok(client.get(f"/api/scenes/{SCENE}/patches"))["patches"]
    rows = {row["patch_id"]: row for row in listed}
    assert sorted(rows) == ["broken", "renamed", "review-1", "stale"]
    assert "cannot read" in rows["broken"]["problem"] and rows["broken"]["entries"] is None
    assert "records patch elsewhere" in rows["renamed"]["problem"]
    assert rows["stale"]["problem"] is None and rows["stale"]["matches_scene"] is False
    assert rows["review-1"]["matches_scene"] is True
    missing = client.get(f"{_base('absent')}/history")
    assert missing.status_code == 404 and "has no patch absent" in missing.json()["detail"]


# --- append, undo and redo -----------------------------------------------------------------


def _log_rows(path: Path) -> list[dict[str, Any]]:
    """The history the patch module reads from the file itself."""
    document = cast(dict[str, Any], read_document(path))
    patch = load_patch(document)
    return [
        {"entry": raw, "state": row.state, "target": row.target}
        for raw, row in zip(document["log"], patch.history, strict=True)
    ]


def test_edits_undo_and_redo_are_appended_to_the_log_and_history_reads_it(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    _start(client)
    path = _file(tmp_path)
    first = _ok(_post(client, "entries", 0, MOVE))
    assert first["history"][-1]["entry"] == {"id": "e1", "entry": "edit", **MOVE}
    assert first["entries"] == 1 and first["undo_target"] == "e1"
    second = _ok(_post(client, "entries", 1, {**CONE, "note": "a cone the labels missed"}))
    assert second["history"][-1]["entry"]["id"] == "e2"
    assert second["history"][-1]["entry"]["note"] == "a cone the labels missed"

    undone = _ok(_post(client, "undo", 2))
    last = {"entry": {"id": "u3", "entry": "undo"}, "state": None, "target": "e2"}
    assert undone["history"][-1] == last
    assert [row["state"] for row in undone["history"][:2]] == ["applied", "undone"]
    assert (undone["undo_target"], undone["redo_target"]) == ("e1", "e2")
    assert (undone["edits_in_effect"], undone["undone"]) == (1, 1)

    redone = _ok(_post(client, "redo", 3, {"note": "it was right"}))
    assert redone["history"][-1] == {
        "entry": {"id": "r4", "entry": "redo", "note": "it was right"},
        "state": None,
        "target": "e2",
    }
    assert (redone["undo_target"], redone["redo_target"]) == ("e2", None)
    for body in (first, second, undone, redone):
        assert body["entries"] == len(body["history"])
    assert redone["history"] == _log_rows(path)  # the response is the file's own log
    assert _ok(client.get(f"{_base()}/history")) == redone
    assert check_patch(read_document(path)) == []
    patch = load_patch(read_document(path))
    assert [edit.id for edit in patch.edits] == ["e1", "e2"]
    assert next_targets(patch.history) == ("e2", None)


def test_a_new_edit_after_an_undo_ends_the_redo_and_a_lone_undo_or_redo_is_refused(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    _start(client)
    path = _file(tmp_path)
    nothing = _post(client, "undo", 0)
    assert nothing.status_code == 400
    assert nothing.json()["detail"] == (
        "the entry was not added to patch review-1: the entry: undo, but no edit is in effect "
        "at this point of the log. Nothing was written."
    )
    assert _post(client, "redo", 0).status_code == 400
    _ok(_post(client, "entries", 0, MOVE))
    _ok(_post(client, "undo", 1))
    after = _ok(_post(client, "entries", 2, DROP))
    assert after["redo_target"] is None and after["history"][-1]["entry"]["id"] == "e3"
    before = _sha(path)
    refused = _post(client, "redo", 3)
    assert refused.status_code == 400
    assert "a new edit after an undo ends the chance to redo" in refused.json()["detail"]
    assert _sha(path) == before


def test_an_entry_is_written_only_when_the_checker_and_apply_patch_accept_it(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    _start(client)
    path = _file(tmp_path)
    before = _sha(path)
    cases: list[tuple[dict[str, Any], str]] = [
        ({**MOVE, "center": [1.0, 2.0]}, "center: must be three finite numbers"),
        ({**MOVE, "size_lwh": [1.0, 1.0, 1.0]}, "size_lwh: is not part of an annotation patch"),
        ({k: v for k, v in CONE.items() if k != "track_id"}, "the entry: track_id is missing"),
        ({**MOVE, "note": "as in /data/labels"}, "note: looks like an absolute path"),
        ({**MOVE, "box": {"track_id": "nobody"}}, "edit e1 (set_center) cannot be applied"),
        ({**MOVE, "box": {}}, "box: must be an object with exactly one of"),
        ({**MOVE, "agent_id": "ghost"}, "the scene has no agent 'ghost'"),
    ]
    for body, words in cases:
        response = _post(client, "entries", 0, body)
        assert response.status_code == 400, response.text
        detail = response.json()["detail"]
        assert words in detail and "Nothing was" in detail, detail
    assert _sha(path) == before
    malformed: list[dict[str, Any]] = [
        {**MOVE, "colour": "red"},
        {**MOVE, "time_us": 1.5},
        {**MOVE, "op": "move"},
        # Text or true for a number is refused, never turned into a number for the checker.
        {**MOVE, "center": ["1", 0.0, 0.0]},
        {**MOVE, "center": [True, 0.0, 0.0]},
        {**CONE, "rotation": [1.0, 0.0, 0.0, False]},
        {**CONE, "size_lwh": [0.3, "0.3", 0.3]},
    ]
    for body in malformed:
        assert _post(client, "entries", 0, body).status_code == 422, body
    assert _sha(path) == before
    assert sorted(item.name for item in path.parent.iterdir()) == ["review-1.json"]


def test_numbers_reach_the_file_as_the_client_wrote_them(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _start(client)
    body = {**CONE, "center": [3, 4.5, 0], "rotation": [1, 0, 0, 0], "size_lwh": [1e-1, 2, 3]}
    _ok(_post(client, "entries", 0, body))
    written = cast(dict[str, Any], read_document(_file(tmp_path)))["log"][0]
    assert written == {"id": "e1", "entry": "edit", **body}
    shapes = [
        [type(value) for value in cast(list[object], written[name])]
        for name in ("center", "size_lwh", "rotation")
    ]
    assert shapes == [[int, float, int], [float, int, int], [int] * 4]


def test_a_change_made_for_an_older_log_is_refused(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _start(client)
    _ok(_post(client, "entries", 0, MOVE))
    path = _file(tmp_path)
    before = _sha(path)
    for what, body in (("entries", DROP), ("undo", None), ("redo", None)):
        stale = _post(client, what, 0, body)
        assert stale.status_code == 409, stale.text
        assert stale.json()["detail"] == (
            "patch review-1 changed after it was read: its log has 1 entry, and this change was "
            "made for a log of 0. Nothing was written: read the patch again and repeat the change."
        )
    assert _sha(path) == before


def test_concurrent_appends_for_the_same_log_write_exactly_one_entry(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _start(client)
    count = 6
    ready = threading.Barrier(count)
    codes: list[int] = []

    def send(index: int) -> None:
        ready.wait(timeout=30)
        body = {**MOVE, "center": [float(index), 0.0, 0.0]}
        codes.append(_post(client, "entries", 0, body).status_code)

    threads = [threading.Thread(target=send, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert sorted(codes) == [200] + [409] * (count - 1)
    path = _file(tmp_path)
    document = cast(dict[str, Any], read_document(path))
    assert [entry["id"] for entry in document["log"]] == ["e1"]
    assert check_patch(document) == []
    assert sorted(item.name for item in path.parent.iterdir()) == ["review-1.json"]


def test_another_writers_file_keeps_the_patch_as_it_is(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _start(client)
    path = _file(tmp_path)
    busy = path.with_name(path.name + WRITING_SUFFIX)
    busy.write_text("", encoding="utf-8")
    before = _sha(path)
    response = _post(client, "entries", 0, MOVE)
    assert response.status_code == 409
    assert "is being changed by another writer" in response.json()["detail"]
    assert "delete it and try again" in response.json()["detail"]
    assert _sha(path) == before and busy.read_text(encoding="utf-8") == ""
    busy.unlink()
    _ok(_post(client, "entries", 0, MOVE))
    assert not busy.exists()


def test_a_link_named_like_the_writers_file_is_never_followed(tmp_path: Path) -> None:
    client = _client(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("someone's file", encoding="utf-8")
    folder = tmp_path / PATCHES_DIR / SCENE
    folder.mkdir(parents=True)
    starting = folder / f"review-1.json{WRITING_SUFFIX}"
    starting.symlink_to(outside)
    refused = _begin(client, "review-1")
    assert refused.status_code == 409 and "being changed by another writer" in refused.text
    assert not _file(tmp_path).exists()
    starting.unlink()

    _start(client)
    path = _file(tmp_path)
    before = _sha(path)
    busy = path.with_name(path.name + WRITING_SUFFIX)
    busy.symlink_to(outside)
    for what, body in (("entries", MOVE), ("undo", None)):
        response = _post(client, what, 0, body)
        assert response.status_code == 409, response.text
        assert "being changed by another writer" in response.json()["detail"]
    assert _sha(path) == before and busy.is_symlink()
    assert outside.read_text(encoding="utf-8") == "someone's file"


def test_a_patch_being_started_is_never_seen_half_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the start route writes a new patch, another program finds no patch, not part
    of one, and an append is told that a writer is at work (409), not that the file is
    unusable (400)."""
    client = _client(tmp_path)
    scene = _scene(tmp_path)
    path = _file(tmp_path)
    link = os.link
    seen: list[object] = []

    def watched(source: Any, target: Any, **kwargs: Any) -> None:
        if Path(target) == path:
            assert Path(source) == path.with_name(path.name + WRITING_SUFFIX)
            assert read_document(Path(source)) == new_patch(scene, "review-1")  # whole
            assert not path.exists()
            edit = {"entry": "edit", **MOVE}
            try:
                append_entry(tmp_path, scene, "review-1", edit, expected_entries=0)
            except PatchError as error:
                seen.append(error)
            try:
                files.read_patch_file(tmp_path, SCENE, "review-1")
            except PatchError as error:
                seen.append(error)
            seen.append(files.list_patches(tmp_path, SCENE))
        link(source, target, **kwargs)

    monkeypatch.setattr(os, "link", watched)
    started = _start(client)
    appended, read, listed = seen
    assert isinstance(appended, PatchConflict) and "another writer" in str(appended)
    assert isinstance(read, PatchMissing) and listed == []
    assert started["entries"] == 0 and read_document(path) == new_patch(scene, "review-1")
    assert sorted(item.name for item in path.parent.iterdir()) == ["review-1.json"]


def test_without_hard_links_a_patch_is_still_started_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file system without hard links (FAT, some network shares): the new file is
    created exclusively under its name while the writer's file is held."""
    folder = _prepared(tmp_path)
    scene = read_scene(folder, points=False)
    expected = create_patch(tmp_path / "linked", scene, "review-1").read_bytes()

    def no_links(source: Any, target: Any, **kwargs: Any) -> None:
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "link", no_links)
    path = create_patch(tmp_path, scene, "review-1")
    assert path.read_bytes() == expected
    assert sorted(item.name for item in path.parent.iterdir()) == ["review-1.json"]
    with pytest.raises(PatchConflict, match="already exists"):
        create_patch(tmp_path, scene, "review-1")
    assert path.read_bytes() == expected


def test_a_patch_file_that_cannot_be_replaced_now_is_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows, a patch file that another program has open cannot be replaced: the
    append is refused as a conflict to try again (409), and the patch is as it was."""
    client = _client(tmp_path)
    _start(client)
    path = _file(tmp_path)
    before = _sha(path)
    replace = os.replace

    def held(source: Any, target: Any, **kwargs: Any) -> None:
        if Path(target) == path:
            raise PermissionError(errno.EACCES, "The process cannot access the file")
        replace(source, target, **kwargs)

    monkeypatch.setattr(os, "replace", held)
    response = _post(client, "entries", 0, MOVE)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert "another program has the file open" in detail and "Nothing was written" in detail
    assert _sha(path) == before
    assert sorted(item.name for item in path.parent.iterdir()) == ["review-1.json"]
    monkeypatch.setattr(os, "replace", replace)
    assert _ok(_post(client, "entries", 0, MOVE))["entries"] == 1


def test_a_read_in_this_process_waits_for_a_change_of_the_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No read of a patch file while this process replaces it (on Windows an open file
    cannot be replaced), and the reader then finds the whole new file."""
    folder = _prepared(tmp_path)
    scene = read_scene(folder, points=False)
    create_patch(tmp_path, scene, "review-1")
    checking, finish = threading.Event(), threading.Event()
    apply = files.apply_patch

    def slow(*args: Any, **kwargs: Any) -> Any:
        checking.set()
        assert finish.wait(timeout=30)
        return apply(*args, **kwargs)

    monkeypatch.setattr(files, "apply_patch", slow)
    edit: dict[str, object] = {"entry": "edit", **MOVE}
    arguments = (tmp_path, scene, "review-1", edit)
    writer = threading.Thread(target=append_entry, args=arguments, kwargs={"expected_entries": 0})
    found: list[int] = []

    def read() -> None:
        document = files.read_patch_file(tmp_path, SCENE, "review-1")[1]
        found.append(len(cast(list[object], document["log"])))

    reader = threading.Thread(target=read)
    writer.start()
    assert checking.wait(timeout=30)
    reader.start()
    reader.join(timeout=0.5)
    assert reader.is_alive() and found == []  # held while the change is under way
    finish.set()
    writer.join(timeout=30)
    reader.join(timeout=30)
    assert not writer.is_alive() and not reader.is_alive()
    assert found == [1]


def test_the_writers_file_is_held_while_the_patch_is_read_and_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second program that starts while this one reads sees the writer's file and stops,
    so it can never write an entry over this one's from an older read."""
    folder = _prepared(tmp_path)
    scene = read_scene(folder, points=False)
    path = create_patch(tmp_path, scene, "review-1")
    reader = files.read_patch_file
    seen: list[bool] = []

    def watched(*args: Any, **kwargs: Any) -> Any:
        try:
            path.with_name(path.name + WRITING_SUFFIX).open("x", encoding="utf-8").close()
        except FileExistsError:
            seen.append(True)
        else:
            seen.append(False)
        return reader(*args, **kwargs)

    monkeypatch.setattr(files, "read_patch_file", watched)
    edit = {"entry": "edit", **MOVE}
    document, patch = append_entry(tmp_path, scene, "review-1", edit, expected_entries=0)
    assert seen == [True]
    assert read_document(path) == document and [item.id for item in patch.edits] == ["e1"]


def test_an_appended_id_skips_an_id_a_hand_written_entry_took(tmp_path: Path) -> None:
    folder = _prepared(tmp_path)
    scene = read_scene(folder, points=False)
    path = create_patch(tmp_path, scene, "review-1")
    document = cast(dict[str, Any], read_document(path))
    document["log"] = [{"id": "e2", "entry": "edit", **MOVE}]
    path.write_text(json.dumps(document), encoding="utf-8")
    undo: dict[str, object] = {"entry": "undo"}
    written = append_entry(tmp_path, scene, "review-1", undo, expected_entries=1)[0]
    assert [entry["id"] for entry in cast(list[dict[str, Any]], written["log"])] == ["e2", "u2"]
    drop: dict[str, object] = {"entry": "edit", **DROP}
    written = append_entry(tmp_path, scene, "review-1", drop, expected_entries=2)[0]
    assert cast(list[dict[str, Any]], written["log"])[-1]["id"] == "e3"
    with pytest.raises(PatchError, match="without an id"):
        append_entry(tmp_path, scene, "review-1", {**undo, "id": "x"}, expected_entries=3)


# --- the patched frame ------------------------------------------------------------------------


def test_the_patched_frame_is_apply_patchs_scene_with_each_boxs_key(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _start(client)
    _ok(_post(client, "entries", 0, MOVE))
    _ok(_post(client, "entries", 1, CONE))
    _ok(_post(client, "entries", 2, DROP))
    _ok(_post(client, "entries", 3, MARK))
    scene = read_scene(tmp_path / SCENE)  # with its points, as the app reads it
    patch = load_patch(read_document(_file(tmp_path)))
    patched, keys = apply_patch_with_keys(scene, patch)
    keyless = ("row_digest", "added_by")
    for time_us in (0, 100_000, 200_000):
        body = _ok(client.get(f"{_base()}/frame?time_us={time_us}"))
        expected = frame_document(patched.scene, time_us, keys=keys)
        assert {key: value for key, value in body.items() if key != "patch"} == expected
        # apply_patch's own scene draws the same boxes; only their keys are added.
        plain = frame_document(apply_patch(scene, patch).scene, time_us)["boxes"]
        shown = [{k: v for k, v in row.items() if k not in keyless} for row in body["boxes"]]
        rows = cast(list[dict[str, Any]], plain)
        assert shown == [{k: v for k, v in row.items() if k not in keyless} for row in rows]
    boxes = _ok(client.get(f"{_base()}/frame?time_us=100000"))["boxes"]
    original = {row_digest(box): box for box in scene.annotations}
    moved = next(row for row in boxes if (row["agent_id"], row["track_id"]) == ("vehicle", "42"))
    assert moved["center"] == pytest.approx([11.0, 0.0, 0.0])  # body (1, 0, 0) at x = 10
    assert original[moved["row_digest"]].center == (8.0, 1.0, 0.5) and moved["added_by"] is None
    cone = next(row for row in boxes if row["category"] == "cone")
    assert (cone["row_digest"], cone["added_by"]) == (None, "e2")
    assert not any((row["agent_id"], row["track_id"]) == ("uav", "5") for row in boxes)
    block = _ok(client.get(f"{_base()}/frame?time_us=100000"))["patch"]
    assert block == {
        "patch_id": "review-1",
        "entries": 4,
        "edits_in_effect": 4,
        "edited": 1,
        "added": 1,
        "deleted": 1,
        "keyframes": [
            {
                "agent_id": "vehicle",
                "track_id": "42",
                "time_us": 100_000,
                "box": {"row": moved["row_digest"]},
            }
        ],
    }


def test_the_patched_frame_follows_the_file_and_refuses_a_stale_patch(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _start(client)
    _ok(_post(client, "entries", 0, MOVE))
    url = f"{_base()}/frame?time_us=100000"

    def vehicle_42(body: dict[str, Any]) -> list[float]:
        rows = [row for row in body["boxes"] if row["agent_id"] == "vehicle"]
        return cast(list[float], next(row for row in rows if row["track_id"] == "42")["center"])

    assert vehicle_42(_ok(client.get(url))) == pytest.approx([11.0, 0.0, 0.0])
    _ok(_post(client, "undo", 1))
    assert vehicle_42(_ok(client.get(url))) == pytest.approx([18.0, 1.0, 0.5])  # unpatched
    path = _file(tmp_path)
    document = cast(dict[str, Any], read_document(path))
    document["scene"]["annotations_sha256"] = "0" * 64
    path.write_text(json.dumps(document), encoding="utf-8")
    stale = client.get(url)
    assert stale.status_code == 400 and "made for another state of scene" in stale.json()["detail"]
    refused = _post(client, "entries", 2, MOVE)
    assert refused.status_code == 400 and "Nothing was added to patch review-1" in refused.text
    assert read_document(path) == document


# --- places: links, the raw dataset, and apps that keep no patches --------------------------


def test_links_in_place_of_the_patch_folder_or_file_are_refused(tmp_path: Path) -> None:
    client = _client(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / PATCHES_DIR).symlink_to(elsewhere, target_is_directory=True)
    refused = _begin(client, "a")
    assert refused.status_code == 400 and "is a link" in refused.json()["detail"]
    assert client.get(f"/api/scenes/{SCENE}/patches").status_code == 400
    assert list(elsewhere.iterdir()) == []
    (tmp_path / PATCHES_DIR).unlink()

    _start(client)
    path = _file(tmp_path)
    outside = elsewhere / "outside.json"
    outside.write_text(json.dumps(new_patch(_scene(tmp_path), "linked")), encoding="utf-8")
    link = path.with_name("linked.json")
    link.symlink_to(outside)
    before = _sha(outside)
    history = client.get(f"{_base('linked')}/history")
    assert history.status_code == 400 and "is a link" in history.json()["detail"]
    written = _post(client, "entries", 0, MOVE, patch="linked")
    assert written.status_code == 400 and _sha(outside) == before
    assert sorted(item.name for item in path.parent.iterdir()) == ["linked.json", "review-1.json"]
    rows = _ok(client.get(f"/api/scenes/{SCENE}/patches"))["patches"]
    assert [(row["patch_id"], "is a link" in (row["problem"] or "")) for row in rows] == [
        ("linked", True),
        ("review-1", False),
    ]


def test_patches_are_never_written_into_the_raw_dataset(tmp_path: Path) -> None:
    """Scenes prepared inside the dataset folder that a scene's ``raw`` link leads to: the
    patch folder beside them would lie inside the raw dataset."""
    raw = tmp_path / "dataset"
    scenes = raw / "prepared"
    client = _client(scenes)
    (scenes / SCENE / "raw").symlink_to(raw, target_is_directory=True)
    response = _begin(client, "a")
    assert response.status_code == 400, response.text
    assert "nothing is ever written into the raw dataset" in response.json()["detail"]
    assert client.get(f"/api/scenes/{SCENE}/patches").status_code == 400
    assert sorted(item.name for item in raw.iterdir()) == ["prepared"]
    assert not (scenes / PATCHES_DIR).exists()


def test_a_scene_folder_that_is_a_link_keeps_no_patches(tmp_path: Path) -> None:
    folder = _prepared(tmp_path)
    folder.rename(tmp_path / "real-folder")
    (tmp_path / SCENE).symlink_to(tmp_path / "real-folder", target_is_directory=True)
    client = _client(tmp_path, prepare=False)
    assert client.get(f"/api/scenes/{SCENE}/frame?time_us=0").status_code == 200  # it is viewed
    response = _begin(client, "a")
    assert response.status_code == 400 and "never a link" in response.json()["detail"]
    assert not (tmp_path / PATCHES_DIR).exists()


def test_bad_or_missing_scenes_and_methods(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get("/api/scenes/missing/patches").status_code == 404
    assert client.get("/api/scenes/a..b/patches").status_code == 400
    assert _begin(client, "a", scene_id="missing").status_code == 404
    _start(client)
    no_header = client.post(f"{_base()}/entries", json={"expected_entries": 0, **MOVE})
    assert no_header.status_code == 403
    assert client.get(f"{_base()}/entries").status_code == 405
    assert client.get(f"{_base()}/undo").status_code == 405
    assert len(cast(dict[str, Any], read_document(_file(tmp_path)))["log"]) == 0


def test_every_patch_route_needs_the_servers_token(tmp_path: Path) -> None:
    client = _client(tmp_path, token="t0ken")
    bearer = {"Authorization": "Bearer t0ken"}
    wrong = {"Authorization": "Bearer other"}
    step = {"expected_entries": 0}
    requests: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", f"/api/scenes/{SCENE}/patches", None),
        ("POST", f"/api/scenes/{SCENE}/patches", {"patch_id": "review-1"}),
        ("GET", f"{_base()}/history", None),
        ("POST", f"{_base()}/entries", {**step, **MOVE}),
        ("POST", f"{_base()}/undo", step),
        ("POST", f"{_base()}/redo", step),
        ("GET", f"{_base()}/frame?time_us=0", None),
    ]
    for method, url, body in requests:
        for headers in (CSRF, {**CSRF, **wrong}):
            response = client.request(method, url, json=body, headers=headers)
            assert response.status_code == 401, (method, url, response.text)
    assert not (tmp_path / PATCHES_DIR).exists()
    started = client.post(requests[1][1], json=requests[1][2], headers={**CSRF, **bearer})
    assert started.status_code == 200, started.text
    listed = client.get(requests[0][1], headers=bearer)
    assert [row["patch_id"] for row in listed.json()["patches"]] == ["review-1"]


def test_patches_are_listed_in_the_order_of_their_ids(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for patch_id in ("a-b", "b", "a", "a_1"):
        _start(client, patch_id)
    listed = _ok(client.get(f"/api/scenes/{SCENE}/patches"))["patches"]
    assert [row["patch_id"] for row in listed] == sorted(["a-b", "b", "a", "a_1"])
    assert [row["patch_id"] for row in listed][:2] == ["a", "a-b"]  # "a-b.json" < "a.json"


def test_apps_that_keep_no_patches_say_why_and_write_nothing(tmp_path: Path) -> None:
    single = tmp_path / "single"
    write_scene(cooperative_scene(), single)
    (single / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    mirror = tmp_path / "mirror"
    remote = RemoteScenes(cast(Any, object()), mirror, DiskCache(tmp_path / "cache", 1024))
    report = tmp_path / "open.json"
    report.write_text(json.dumps({"schema": "coperceive-bundle-open"}), encoding="utf-8")
    bundle = tmp_path / "bundle"
    _prepared(bundle)
    clients = {
        "one scene folder": _client(single, prepare=False),
        "local cache": _client(mirror, prepare=False, remote=remote),
        "read-only": _client(bundle, prepare=False, bundle_info=report),
    }
    for words, client in clients.items():
        listed = _ok(client.get(f"/api/scenes/{SCENE}/patches"))
        assert listed["available"] is False and words in listed["reason"], listed
        assert listed["patches"] == []
        start = _begin(client, "a")
        assert start.status_code == 400 and start.json()["detail"] == listed["reason"]
        frame = client.get(f"{_base()}/frame?time_us=0")
        assert frame.status_code == 400
    assert not (tmp_path / PATCHES_DIR).exists() and not (bundle / PATCHES_DIR).exists()
    assert not (single / PATCHES_DIR).exists()


# --- the models ------------------------------------------------------------------------------


def test_the_operations_of_the_request_model_are_the_formats() -> None:
    assert get_args(patch_views.Op) == OPS
