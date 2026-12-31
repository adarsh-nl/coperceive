# SPDX-License-Identifier: Apache-2.0
"""Export labels from the viewer: the check, the export, and what the routes refuse."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive import cli
from coperceive.adapters.ingest import ingest
from coperceive.adapters.registry import resolve_adapter
from coperceive.app import serve
from coperceive.app.server import create_app
from coperceive.model import Annotation, Scene
from coperceive.patches.export import MANIFEST, check_labels, export_labels
from coperceive.patches.files import append_entry, create_patch, read_patch_file
from coperceive.patches.format import PATCHES_DIR, row_digest
from coperceive.remote_view.scenes import DiskCache, RemoteScenes
from coperceive.store import read_scene, write_scene
from fastapi.testclient import TestClient

from tests.cooperative import cooperative_scene
from tests.label_releases import RELEASES

CSRF = {"X-Coperceive-Request": "1"}
PATCH = "review-1"
TILTED = {"rotation": [0.9961946980917455, 0.08715574274765817, 0.0, 0.0]}  # a roll of 10 degrees


@dataclass(frozen=True)
class Case:
    """A synthetic raw dataset, its prepared scene, and a patch of it kept beside the scene."""

    base: Path
    raw: Path
    scenes: Path
    scene: Scene
    params: dict[str, str]  # what the scene does not record

    @property
    def file(self) -> Path:
        return self.scenes / PATCHES_DIR / self.scene.scene_id / f"{PATCH}.json"

    @property
    def url(self) -> str:
        return f"/api/scenes/{self.scene.scene_id}/patches/{PATCH}/label-export"

    @property
    def entries(self) -> int:
        return len(read_patch_file(self.scenes, self.scene.scene_id, PATCH)[2].history)

    def edit(self, box: Annotation, op: str, **fields: object) -> None:
        key = {"agent_id": box.agent_id, "time_us": box.time_us, "box": {"row": row_digest(box)}}
        entry = {"entry": "edit", "op": op, **key, **fields}
        append_entry(self.scenes, self.scene, PATCH, entry, expected_entries=self.entries)

    def body(self, out: Path | str, *, write: bool, **more: object) -> dict[str, object]:
        head = {"expected_entries": self.entries, "write": write}
        return {**head, "raw": str(self.raw), "out": str(out), "params": self.params, **more}

    def ran(self, client: Any, out: Path | str, *, write: bool, **more: object) -> dict[str, Any]:
        """Start a check or an export and wait until it has ended."""
        body = self.body(out, write=write, **more)
        return _ended(client, self.url, client.post(self.url, json=body, headers=CSRF))


def _case(base: Path, name: str, *, tilt: bool = False) -> Case:
    """One box moved and another deleted; with ``tilt`` one more is tilted."""
    raw, scenes = base / "raw", base / "scenes"
    raw.mkdir(parents=True)
    release = RELEASES[name](raw)
    ingest(resolve_adapter(release.adapter), raw, scenes, params=release.params, workers=1)
    scene = read_scene(scenes / release.scene_id, points=False)
    create_patch(scenes, scene, PATCH)
    params = release.params if release.adapter == "dair-v2x-c" else {}
    case = Case(base, raw, scenes, scene, params)
    first, second, third = scene.annotations[:3]
    x, y, z = first.center
    case.edit(first, "set_center", frame=first.frame.value, center=[x + 0.5, y - 0.25, z])
    case.edit(second, "delete")
    if tilt:
        case.edit(third, "set_rotation", frame=third.frame.value, **TILTED)
    return case


def _client(scenes: Path, *, token: str | None = None, **options: Any) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, text and JSON.
    return _over(create_app(root=scenes, token=token, **options))


def _over(app: Any) -> Any:
    return TestClient(app)


def _ended(client: Any, url: str, answer: Any) -> dict[str, Any]:
    assert answer.status_code == 200, answer.text
    deadline = time.monotonic() + 120  # a bound for a hang, never waited for
    while answer.json()["run"]["state"] == "running":
        assert time.monotonic() < deadline, "the run did not end"
        time.sleep(0.01)
        answer = client.get(url)
    return cast(dict[str, Any], answer.json()["run"])


def _tree(folder: Path) -> dict[str, str]:
    """Every file, folder and link below ``folder``, the files with their digest."""

    def what(path: Path) -> str:
        if path.is_file():
            return hashlib.sha256(path.read_bytes()).hexdigest()
        return "link" if path.is_symlink() else "folder"

    return {path.relative_to(folder).as_posix(): what(path) for path in sorted(folder.rglob("*"))}


# --- the same export as the command -----------------------------------------------------------


@pytest.mark.parametrize("name", ["opv2v", "dair-v2x-c", "griffin", "generic"])
def test_the_route_and_the_command_write_the_same_folder(tmp_path: Path, name: str) -> None:
    case = _case(tmp_path, name)
    before = (_tree(case.raw), _tree(case.scenes))
    run = case.ran(_client(case.scenes), tmp_path / "by-route", write=True)
    assert (run["state"], run["problem"]) == ("done", None), run
    command = ["patches", "export", str(case.file), "--scenes", str(case.scenes)]
    command += [f"--raw={case.raw}", f"--out={tmp_path / 'by-command'}"]
    for item in case.params.items():
        command += ["--param", "=".join(item)]
    cli.main(command)
    ours, theirs = _tree(tmp_path / "by-route"), _tree(tmp_path / "by-command")
    assert ours == theirs and MANIFEST in ours  # the manifest too: it names no folder
    assert (_tree(case.raw), _tree(case.scenes)) == before
    manifest = json.loads((tmp_path / "by-route" / MANIFEST).read_text("utf-8"))
    assert manifest["patch"]["sha256"] == hashlib.sha256(case.file.read_bytes()).hexdigest()
    files, outcome = manifest["files"], run["outcome"]
    for count in ("kept", "changed", "added", "deleted"):
        assert outcome[count] == sum(file[count] for file in files)
    assert (outcome["changed"], outcome["deleted"], outcome["files"]) == (1, 1, len(files))
    assert outcome["fields_kept"] == manifest["fields_kept"]
    assert outcome["fields_emptied"] == manifest["fields_emptied"]
    assert run["folder"] == str(tmp_path / "by-route")


def test_a_check_writes_nothing_and_lists_what_must_be_left_out(tmp_path: Path) -> None:
    case = _case(tmp_path, "generic", tilt=True)
    client, out = _client(case.scenes), tmp_path / "labels"
    seen = client.get(case.url).json()
    assert (seen["unavailable"], seen["run"], seen["params"]) == (None, None, [])
    assert seen["format"]["dataset"] == "generic"
    assert seen["format"]["tilt"].startswith("no: a tilted box")
    before = _tree(tmp_path)

    run = case.ran(client, out, write=False)
    assert (run["state"], run["write"]) == ("done", False)
    (part,) = run["outcome"]["left_out"]
    assert part["what"] == "rotation" and "tilt" in part["reason"], part
    refused = case.ran(client, out, write=True)
    assert refused["state"] == "failed" and refused["outcome"] is None
    assert "the generic label format cannot hold 1 part of patch review-1" in refused["problem"]
    assert _tree(tmp_path) == before

    written = case.ran(client, out, write=True, leave_out=True)
    assert written["state"] == "done" and written["outcome"] == run["outcome"]
    manifest = json.loads((out / MANIFEST).read_text("utf-8"))
    assert manifest["left_out"] == [part]


def test_the_check_function_gives_the_exports_result_and_writes_nothing(tmp_path: Path) -> None:
    case = _case(tmp_path, "opv2v")
    folder = case.scenes / case.scene.scene_id
    patch = read_patch_file(case.scenes, case.scene.scene_id, PATCH)[2]
    out, before = tmp_path / "new" / "labels", _tree(tmp_path)
    planned = check_labels(folder, patch, case.raw, out, patch_sha256="0" * 64)
    assert _tree(tmp_path) == before
    assert export_labels(folder, patch, case.raw, out, patch_sha256="0" * 64) == planned


def test_the_scene_says_which_parameters_it_records(tmp_path: Path) -> None:
    case = _case(tmp_path, "dair-v2x-c")
    client = _client(case.scenes)
    assert client.get(case.url).json()["params"] == [{"name": "split", "recorded": None}]
    body: dict[str, object] = {**case.body(tmp_path / "labels", write=True), "params": {}}
    run = _ended(client, case.url, client.post(case.url, json=body, headers=CSRF))
    assert run["state"] == "failed" and "--param split=VALUE" in run["problem"]
    other = _case(tmp_path / "other", "opv2v")
    recorded = _client(other.scenes).get(other.url).json()["params"]
    assert recorded == [{"name": "split", "recorded": "validate"}]


# --- the places it refuses ----------------------------------------------------------------------


def test_the_new_folder_and_the_raw_folder_follow_the_commands_rules(tmp_path: Path) -> None:
    case = _case(tmp_path, "generic")
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "mine.txt").write_text("mine", encoding="utf-8")
    (tmp_path / "to-raw").symlink_to(case.raw, target_is_directory=True)
    (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
    other, linked = case.scenes / "other", tmp_path / "linked"  # a scene, and its dataset
    other.mkdir()
    linked.mkdir()
    (other / "manifest.json").write_text("{}", encoding="utf-8")
    (other / "raw").symlink_to(linked, target_is_directory=True)
    client, before = _client(case.scenes), _tree(tmp_path)
    inside = "inside it or reached through it. Exported labels are never written into"
    exists = "exists. Labels are exported only into a folder that does not"
    cases: list[tuple[Path | str, str]] = [
        (tmp_path / "taken", exists),
        (tmp_path / "dangling", exists),
        (case.raw, inside),
        (case.raw / "new", inside),
        (tmp_path / "to-raw" / "new", inside),
        (f"{tmp_path}/taken/../raw/new", f"is the raw dataset {case.raw}, {inside}"),
        (case.scenes / case.scene.scene_id / "new", inside),
        (case.scenes / PATCHES_DIR / "new", inside),
        (other / "new", f"is the folder of scene 'other', {inside}"),
        (linked / "new", f"scene 'other' links to ({linked.resolve()}), {inside}"),
    ]
    for out, expected in cases:
        for write in (False, True):
            run = case.ran(client, out, write=write, leave_out=True)
            assert run["state"] == "failed" and expected in run["problem"], run
    run = case.ran(client, tmp_path / "labels", write=True, raw=str(tmp_path / "taken"))
    assert run["state"] == "failed" and "Point --raw at" in run["problem"], run
    assert _tree(tmp_path) == before


def test_a_folder_must_be_a_full_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _case(tmp_path, "generic")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    client, before = _client(case.scenes), _tree(tmp_path)
    for name in ("raw", "out"):
        for value, expected in [("", "is missing"), ("  ", "is missing"), ("a\0b", "is missing")]:
            body = {**case.body(tmp_path / "labels", write=True), name: value}
            answer = client.post(case.url, json=body, headers=CSRF)
            assert answer.status_code == 400 and expected in answer.json()["detail"]
        for value in ("labels", "../labels", "./labels"):
            body = {**case.body(tmp_path / "labels", write=True), name: value}
            answer = client.post(case.url, json=body, headers=CSRF)
            assert answer.status_code == 400 and "not a full path" in answer.json()["detail"]
    assert client.get(case.url).json()["run"] is None and _tree(tmp_path) == before
    run = case.ran(client, "~/labels", write=True)
    assert run["state"] == "done" and (tmp_path / "labels" / MANIFEST).is_file()
    assert (run["out"], run["folder"]) == ("~/labels", str(tmp_path / "labels"))


def test_a_patch_that_changed_or_is_not_there_is_not_exported(tmp_path: Path) -> None:
    case = _case(tmp_path, "generic")
    client, before = _client(case.scenes), _tree(tmp_path)
    body = {**case.body(tmp_path / "labels", write=True), "expected_entries": 1}
    answer = client.post(case.url, json=body, headers=CSRF)
    assert answer.status_code == 409 and "2 entries, not 1" in answer.json()["detail"]
    gone = case.url.replace(PATCH, "other")
    assert client.get(gone).status_code == 404
    assert client.post(gone, json=body, headers=CSRF).status_code == 404
    extra = {**body, "expected_entries": 2, "overwrite": True}
    assert client.post(case.url, json=extra, headers=CSRF).status_code == 422
    assert _tree(tmp_path) == before


# --- one at a time ------------------------------------------------------------------------------


def _held(monkeypatch: pytest.MonkeyPatch, end: Callable[[], Any]) -> threading.Event:
    """Make every check wait for the event returned, then do what ``end`` does."""
    release = threading.Event()

    def wait(*_args: object, **_options: object) -> Any:
        assert release.wait(120)
        return end()

    monkeypatch.setattr("coperceive.app.label_export.check_labels", wait)
    return release


def test_one_runs_at_a_time_and_an_unexpected_end_is_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(tmp_path, "generic")
    create_patch(case.scenes, case.scene, "other")
    client, out = _client(case.scenes), tmp_path / "labels"

    def broken() -> None:
        raise RuntimeError("no more memory")

    release = _held(monkeypatch, broken)
    started = client.post(case.url, json=case.body(out, write=False), headers=CSRF)
    assert started.status_code == 200 and started.json()["run"]["state"] == "running"
    second = client.post(case.url, json=case.body(out, write=True), headers=CSRF)
    assert second.status_code == 409
    assert "a check of patch review-1 of scene own-scene is running" in second.json()["detail"]
    elsewhere = client.get(case.url.replace(PATCH, "other")).json()
    assert (elsewhere["patch_id"], elsewhere["run"]["patch_id"]) == ("other", PATCH)
    release.set()
    run = _ended(client, case.url, client.get(case.url))
    assert run["state"] == "failed" and "RuntimeError: no more memory" in run["problem"]
    assert not out.exists()
    assert case.ran(client, out, write=True)["state"] == "done"


def test_an_export_that_fails_part_way_leaves_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(tmp_path, "griffin")
    client, before = _client(case.scenes), _tree(tmp_path)

    def full(_self: Path, _data: bytes) -> int:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "write_bytes", full)
        run = case.ran(client, tmp_path / "labels", write=True)
    assert run["state"] == "failed" and "No space left on device" in run["problem"]
    assert _tree(tmp_path) == before


# --- who may ask --------------------------------------------------------------------------------


def test_another_page_can_neither_start_an_export_nor_learn_about_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page of another origin can send a plain POST, but not the request mark: the browser
    asks the server first, which allows it to no origin. A page whose own name was pointed at
    this computer keeps that name in Host. Every answer is the same whatever the folders are."""
    case = _case(tmp_path, "generic")
    asked: list[object] = []

    def exporter(*args: object, **_options: object) -> None:
        asked.append(args)

    for name in ("check_labels", "export_labels"):
        monkeypatch.setattr(f"coperceive.app.label_export.{name}", exporter)
    (tmp_path / "there").mkdir()
    port = 8731
    here, evil = f"127.0.0.1:{port}", "https://evil.example"
    plain = _client(case.scenes, loopback_port=port)
    keyed = _client(case.scenes, token="t0ken")
    before = _tree(tmp_path)
    for out in (tmp_path / "there", tmp_path / "not-there"):
        text = json.dumps(case.body(out, write=True))
        simple = {"Origin": evil, "Content-Type": "text/plain"}

        def post(client: Any, headers: dict[str, str], text: str = text) -> tuple[int, str]:
            answer = client.post(case.url, content=text, headers=headers)
            assert "access-control-allow-origin" not in answer.headers
            assert str(tmp_path) not in answer.text
            return int(answer.status_code), answer.text

        assert post(plain, {**simple, "Host": here})[0] == 403
        assert post(plain, {**simple, **CSRF, "Host": f"evil.example:{port}"})[0] == 400
        assert post(keyed, {**simple, **CSRF})[0] == 401
        assert post(keyed, {**simple, **CSRF, "Authorization": "Bearer other"})[0] == 401
        assert post(keyed, {**simple, "Authorization": "Bearer t0ken"})[0] == 403
    ask = {"Origin": evil, "Access-Control-Request-Method": "POST", "Host": here}
    ask["Access-Control-Request-Headers"] = "x-coperceive-request, content-type"
    preflight = plain.options(case.url, headers=ask)
    assert "access-control-allow-origin" not in preflight.headers
    assert keyed.get(case.url).status_code == 401
    assert asked == [] and _tree(tmp_path) == before


def test_a_server_that_other_computers_reach_takes_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _case(tmp_path, "generic")
    apps: dict[str, Any] = {}

    def take(app: Any, *, host: str, **_options: object) -> None:
        apps[host] = app

    monkeypatch.setattr(serve.uvicorn, "run", take)
    for host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "192.0.2.7"):
        serve.run(host=host, port=8731, root=str(case.scenes), token="t0ken", root_path="")
    bearer = {"Authorization": "Bearer t0ken"}
    before = _tree(tmp_path)
    for host, app in apps.items():
        client = _over(app)
        seen = client.get(case.url, headers=bearer).json()
        if host in ("127.0.0.1", "localhost", "::1"):
            assert seen["unavailable"] is None, host
            continue
        assert "`coperceive patches export`" in seen["unavailable"] and seen["format"] is None
        body = case.body(tmp_path / "labels", write=True)
        answer = client.post(case.url, json=body, headers={**bearer, **CSRF})
        assert answer.status_code == 400 and answer.json()["detail"] == seen["unavailable"]
    assert len(apps) == 5 and _tree(tmp_path) == before


def test_a_scene_that_cannot_be_exported_says_why_and_names_the_command(tmp_path: Path) -> None:
    scene = cooperative_scene()
    scenes = tmp_path / "scenes"
    folder = scenes / scene.scene_id
    write_scene(scene, folder)
    (folder / "COMPLETE.json").write_text('{"adapter": "my-own"}\n', encoding="utf-8")
    create_patch(scenes, scene, PATCH)
    url = f"/api/scenes/{scene.scene_id}/patches/{PATCH}/label-export"
    client = _client(scenes)
    seen = client.get(url).json()
    assert "is from 'my-own'" in seen["unavailable"]
    assert "`coperceive patches apply`" in seen["unavailable"]
    assert (seen["format"], seen["params"]) == (None, [])
    body: dict[str, object] = {
        "expected_entries": 0,
        "write": True,
        "raw": "/raw",
        "out": "/new",
        "params": {},
    }
    answer = client.post(url, json=body, headers=CSRF)
    assert answer.status_code == 400 and answer.json()["detail"] == seen["unavailable"]

    # Scenes read from a cluster keep no patch here, so there is none to export.
    remote = RemoteScenes(cast(Any, object()), tmp_path / "m", DiskCache(tmp_path / "c", 1024))
    client = _client(tmp_path / "m", remote=remote)
    for answer in (client.get(url), client.post(url, json=body, headers=CSRF)):
        assert answer.status_code == 400
        assert "`coperceive patches export`" in answer.json()["detail"]
