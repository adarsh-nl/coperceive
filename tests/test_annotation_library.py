# SPDX-License-Identifier: Apache-2.0
"""The app's list of scenes to review: every row equals ``coperceive patches queue``, what a
row was made from tells when it is out of date, and ranking disturbs nothing.

The library is made of tests/disagreement_fixture.py's scene, which scores 4 with 5 entries.
``a-scene`` and ``b-scene`` are the same without the boxes of 100000 us: 1 + 1 = 2. In
``lone`` only one agent has boxes, and ``broken`` has a manifest that is no scene.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive import cli
from coperceive.app import server
from coperceive.app.server import create_app
from coperceive.diagnostics import shared_objects
from coperceive.disagreement import DisagreementThresholds
from coperceive.model import Scene
from coperceive.patches import library
from coperceive.patches.files import append_entry, create_patch
from coperceive.patches.library import library_basis, library_scene
from coperceive.patches.queue import library_queue
from coperceive.remote_view.scenes import DiskCache, RemoteScenes
from coperceive.store import read_scene, write_scene
from fastapi.testclient import TestClient

from tests.disagreement_fixture import disagreement_scene

SCENE = "disagree-000"
CSRF = {"X-Coperceive-Request": "1"}
LIMITS = DisagreementThresholds()
MOVE: dict[str, object] = {
    **{"entry": "edit", "op": "set_center", "agent_id": "b", "time_us": 100_000},
    **{"box": {"track_id": "7"}, "frame": "world", "center": [0.0, 0.0, 0.8]},
}


def _without(scene_id: str, *, time_us: int | None = None, agent_id: str | None = None) -> Scene:
    scene = disagreement_scene(scene_id)
    kept = tuple(
        box for box in scene.annotations if box.time_us != time_us and box.agent_id != agent_id
    )
    return replace(scene, annotations=kept, objects=shared_objects(kept))


def _store(root: Path, *scenes: Scene) -> None:
    for scene in scenes:
        write_scene(scene, root / scene.scene_id)
        (root / scene.scene_id / "COMPLETE.json").write_text("{}\n", encoding="utf-8")


def _library(root: Path) -> None:
    """Five folders; review-1 of ``disagree-000`` has car 7 of b moved onto a's, so its score
    is 3, and ``a-scene`` has an empty review-1."""
    small = [_without(name, time_us=100_000) for name in ("b-scene", "a-scene")]
    _store(root, *small, disagreement_scene(), _without("lone", agent_id="b"))
    (root / "broken").mkdir()
    (root / "broken" / "manifest.json").write_text("{}", encoding="utf-8")
    (root / "broken" / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    create_patch(root, disagreement_scene(), "review-1")
    append_entry(root, disagreement_scene(), "review-1", MOVE, expected_entries=0)
    create_patch(root, small[1], "review-1")


def _client(root: Path, *, token: str | None = None, **options: Any) -> Any:
    # Any on purpose, as in tests/test_annotation_patch_routes.py.
    return TestClient(create_app(root=root, token=token, **options))


def _ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def _url(scene_id: str, tail: str, patch_id: str | None) -> str:
    query = "" if patch_id is None else f"?patch_id={patch_id}"
    return f"/api/scenes/{scene_id}/{tail}{query}"


def _command(
    capsys: pytest.CaptureFixture[str], root: Path, patch_id: str | None
) -> dict[str, Any]:
    asked = [] if patch_id is None else ["--patch-id", patch_id]
    capsys.readouterr()
    cli.main(["patches", "queue", "--scenes", str(root), "--json", *asked])
    return cast(dict[str, Any], json.loads(capsys.readouterr().out))


def _hashes(root: Path) -> dict[str, str]:
    files = (path for path in sorted(root.rglob("*")) if path.is_file())
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


@pytest.mark.parametrize("patch_id", [None, "review-1"])
def test_every_row_has_the_numbers_of_the_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], patch_id: str | None
) -> None:
    _library(tmp_path)
    client = _client(tmp_path)
    queue = _ok(client.get(f"/api/scenes/{SCENE}/patches/review-1/queue"))
    first = queue["entries"][0]
    named = {name: first["record"][name] for name in ("kind", "time_us", "agent_a", "agent_b")}
    seen = {name: first[name] for name in ("boxes", "boxes_sha256", "record_sha256")}
    body = {"expected_entries": 1, "reviewed": True, **named, **seen}
    _ok(client.post(f"/api/scenes/{SCENE}/patches/review-1/reviews", json=body, headers=CSRF))
    before = _hashes(tmp_path)

    names = [item["scene_id"] for item in _ok(client.get("/api/scenes"))]
    assert sorted(names) == ["a-scene", "b-scene", "broken", SCENE, "lone"]
    rows = [_ok(client.get(_url(name, "review-progress", patch_id))) for name in names]
    command = _command(capsys, tmp_path, patch_id)

    ranked = sorted(
        (row for row in rows if row["error"] is None),
        key=lambda row: (-row["score"], row["directory"]),
    )
    shared = ("patch_id", "log_entries", "score", "stored_score", "progress", "thresholds")
    assert [(row["directory"], {name: row[name] for name in shared}) for row in ranked] == [
        (item["directory"], {name: item["queue"][name] for name in shared})
        for item in command["scenes"]
    ]
    failed = [row for row in rows if row["error"] is not None]
    assert [{name: row[name] for name in ("directory", "error")} for row in failed] == command[
        "unreadable"
    ]
    assert [row["directory"] for row in failed] == ["broken"] and str(tmp_path) not in str(rows)

    scores = {row["directory"]: row["score"] for row in ranked}
    patched = patch_id == "review-1"
    assert scores == {SCENE: 3.0 if patched else 4.0, "a-scene": 2.0, "b-scene": 2.0, "lone": 0.0}
    assert [row["directory"] for row in ranked] == [SCENE, "a-scene", "b-scene", "lone"]
    used = [patch_id if patched else None] * 2
    assert [row["patch_id"] for row in ranked] == [*used, None, None]
    assert ranked[0]["progress"]["reviewed"] == int(patched)
    assert [row["agents_with_boxes"] for row in ranked] == [2, 2, 2, 1]
    assert {row["asked_patch_id"] for row in rows} == {patch_id}
    assert _hashes(tmp_path) == before


def test_a_scene_without_the_patch_asked_for_is_counted_as_stored(tmp_path: Path) -> None:
    _library(tmp_path)
    client = _client(tmp_path)
    stored = _ok(client.get(_url(SCENE, "review-progress", None)))
    asked = _ok(client.get(_url(SCENE, "review-progress", "nowhere")))
    assert (asked["asked_patch_id"], asked["patch_id"], asked["score"]) == ("nowhere", None, 4.0)
    assert {**asked, "asked_patch_id": None, "basis": stored["basis"]} == stored


def test_a_patch_that_cannot_be_used_is_the_scenes_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _library(tmp_path)
    (tmp_path / "annotation-patches" / "a-scene" / "review-1.json").write_text("{", "utf-8")
    row = _ok(_client(tmp_path).get(_url("a-scene", "review-progress", "review-1")))
    command = _command(capsys, tmp_path, "review-1")
    reasons = {item["directory"]: item["error"] for item in command["unreadable"]}
    assert row["error"] == reasons["a-scene"] and row["error"]
    assert (row["score"], row["progress"], row["log_entries"]) == (None, None, 0)


def test_the_basis_changes_with_what_the_numbers_depend_on_and_with_nothing_else(
    tmp_path: Path,
) -> None:
    _library(tmp_path)
    folder = tmp_path / SCENE

    def basis(patch_id: str | None = "review-1", limits: DisagreementThresholds = LIMITS) -> Any:
        return library_basis(tmp_path, folder, limits, patch_id)

    def changed(then: Any, now: Any) -> list[str]:
        return [name for name in then if then[name] != now[name]]

    first = basis()
    assert library_scene(tmp_path, folder, LIMITS, "review-1")["basis"] == first == basis()
    assert basis(None)["patch"] is None and changed(first, basis("other")) == ["patch"]
    assert changed(first, basis(limits=replace(LIMITS, center_m=0.75))) == ["thresholds"]
    append_entry(
        tmp_path,
        read_scene(folder, points=False),
        "review-1",
        {**MOVE, "center": [0.5, 0.0, 0.8]},
        expected_entries=1,
    )
    second = basis()
    assert changed(first, second) == ["patch"]
    # Another choice of camera images rewrites this file only, and moves no box.
    (folder / "images.parquet").write_bytes(b"other images")
    assert basis() == second
    (folder / "COMPLETE.json").write_text('{"adapter": "generic"}\n', encoding="utf-8")
    assert changed(second, basis()) == ["scene"]


@pytest.mark.parametrize("named", ["../../outside", "..", "a/../../../outside", "{outside}"])
def test_the_basis_never_looks_outside_the_folder_of_the_patches(
    tmp_path: Path, named: str
) -> None:
    """The scene id comes from the manifest, so it can be anything. The row says that the id is
    unsafe, in the command's words, whether or not the place it leads to exists."""
    root, outside = tmp_path / "scenes", tmp_path / "outside"
    outside.mkdir()
    _store(root, disagreement_scene())
    folder = root / SCENE
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest["scene_id"] = named.format(outside=outside)
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    refused = library_scene(root, folder, LIMITS, "review-1")["error"]
    # Every folder on the way that such an id takes from the folder of the patches.
    (root / "annotation-patches" / "a").mkdir(parents=True)
    places = [outside / "review-1.json", tmp_path / "review-1.json", root / "review-1.json"]
    before = library_basis(root, folder, LIMITS, "review-1")
    for place in places:
        place.write_text("{}", encoding="utf-8")
    assert library_basis(root, folder, LIMITS, "review-1") == before
    row = library_scene(root, folder, LIMITS, "review-1")
    assert "unsafe scene id" in str(refused) and row["error"] == refused
    assert (row["basis"], row["score"], row["patch_id"]) == (before, None, None)
    command = library_queue(root, [folder], LIMITS, patch_id="review-1")
    assert command["unreadable"] == [{"directory": SCENE, "error": refused}]
    assert (command["scenes"], command["scenes_with_patch"]) == ([], 0)


@pytest.mark.parametrize("linked", ["folder", "scene", "file", "loop"])
def test_the_basis_follows_no_link_in_place_of_a_patch(tmp_path: Path, linked: str) -> None:
    """What a link leads to is not looked at, also when it leads to itself."""
    root, outside = tmp_path / "scenes", tmp_path / "outside"
    _store(root, disagreement_scene())
    kept_in = root / "annotation-patches"
    target = (outside / SCENE if linked == "folder" else outside) / "review-1.json"
    target.parent.mkdir(parents=True)
    target.write_text("{}", encoding="utf-8")
    if linked == "loop":
        kept_in.symlink_to(kept_in, target_is_directory=True)
    elif linked == "folder":
        kept_in.symlink_to(outside, target_is_directory=True)
    elif linked == "scene":
        kept_in.mkdir()
        (kept_in / SCENE).symlink_to(outside, target_is_directory=True)
    else:
        (kept_in / SCENE).mkdir(parents=True)
        (kept_in / SCENE / "review-1.json").symlink_to(target)
    before = library_basis(root, root / SCENE, LIMITS, "review-1")
    target.write_text("{} ", encoding="utf-8")
    assert library_basis(root, root / SCENE, LIMITS, "review-1") == before


def test_a_change_while_a_scene_is_read_makes_its_row_out_of_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library(tmp_path)
    folder = tmp_path / SCENE
    real = library.folder_queue

    def meanwhile(*args: Any, **kwargs: Any) -> Any:
        made = real(*args, **kwargs)
        moved = {**MOVE, "center": [0.5, 0.0, 0.8]}
        append_entry(tmp_path, disagreement_scene(), "review-1", moved, expected_entries=1)
        return made

    monkeypatch.setattr(library, "folder_queue", meanwhile)
    row = library_scene(tmp_path, folder, LIMITS, "review-1")
    now = library_basis(tmp_path, folder, LIMITS, "review-1")
    assert cast(dict[str, Any], row["basis"])["patch"] != now["patch"]
    assert row["log_entries"] == 1


def test_a_scene_folder_that_is_a_link_to_another_place_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The app lists such a scene but reads nothing outside the scenes folder; the command
    ranks it. A link to a folder beside it is ranked by both."""
    root, elsewhere = tmp_path / "scenes", tmp_path / "elsewhere"
    _store(root, disagreement_scene())
    _store(elsewhere, _without("outside", time_us=100_000))
    (root / "outside").symlink_to(elsewhere / "outside", target_is_directory=True)
    (root / "within").symlink_to(root / SCENE, target_is_directory=True)
    client = _client(root)
    names = [item["scene_id"] for item in _ok(client.get("/api/scenes"))]
    assert names == [SCENE, "outside", "within"]
    for tail in ("review-progress", "review-basis"):
        refused = client.get(_url("outside", tail, None))
        said = refused.json()["detail"]
        assert refused.status_code == 400 and "is a link to a place outside" in said
        assert "coperceive patches queue" in said and str(tmp_path) not in said
        assert client.get(_url("a..b", tail, None)).json()["detail"] == "bad scene id"
    command = _command(capsys, root, None)
    scores = {row["directory"]: row["queue"]["score"] for row in command["scenes"]}
    assert scores == {SCENE: 4.0, "within": 4.0, "outside": 2.0}
    assert _ok(client.get(_url("within", "review-progress", None)))["score"] == 4.0


def test_ranking_leaves_the_open_scene_decoded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library(tmp_path)
    decoded: list[str] = []

    def reading(folder: Path, *args: Any, **kwargs: Any) -> Scene:
        decoded.append(folder.name)
        return read_scene(folder, *args, **kwargs)

    monkeypatch.setattr(server, "read_scene", reading)
    client = _client(tmp_path)
    _ok(client.get(f"/api/scenes/{SCENE}/frame?time_us=0"))
    assert decoded == [SCENE]
    for name in ("a-scene", "b-scene", "lone"):
        _ok(client.get(_url(name, "review-progress", None)))
    _ok(client.get(f"/api/scenes/{SCENE}/frame?time_us=100000"))
    assert decoded == [SCENE]


def test_bad_requests_and_a_missing_token_are_refused(tmp_path: Path) -> None:
    _library(tmp_path)
    client = _client(tmp_path)
    guarded = _client(tmp_path, token="t0ken")
    for tail in ("review-progress", "review-basis"):
        bad = client.get(f"/api/scenes/{SCENE}/{tail}", params={"patch_id": "../a"})
        assert bad.status_code == 400 and "cannot be a patch id" in bad.json()["detail"]
        assert client.get(_url("missing", tail, None)).status_code == 404
        assert guarded.get(_url(SCENE, tail, None)).status_code == 401


def test_apps_that_keep_no_patches_rank_nothing_and_say_why(tmp_path: Path) -> None:
    single = tmp_path / "single"
    write_scene(disagreement_scene(), single)
    (single / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    mirror = tmp_path / "mirror"
    remote = RemoteScenes(cast(Any, object()), mirror, DiskCache(tmp_path / "cache", 1024))
    report = tmp_path / "open.json"
    report.write_text(json.dumps({"schema": "coperceive-bundle-open"}), encoding="utf-8")
    bundle = tmp_path / "bundle"
    _store(bundle, disagreement_scene())
    clients = {
        "one scene folder": _client(single),
        "local cache": _client(mirror, remote=remote),
        "read-only": _client(bundle, bundle_info=report),
    }
    for words, client in clients.items():
        for tail in ("review-progress", "review-basis"):
            refused = client.get(_url(SCENE, tail, None))
            assert refused.status_code == 400 and words in refused.json()["detail"], words
