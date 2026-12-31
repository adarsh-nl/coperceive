# SPDX-License-Identifier: Apache-2.0
"""The viewer's feature-map routes over a run that ``model run --capture-features`` wrote.

The run folders are made by the real command path (``run_batch``) driving the fake capturing
plugin (``tests/fake_model_plugin/feature-model.yaml``), so the routes read what the store
wrote. Every file is checked against what wrote it; links and changed files are refused.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.app.feature_view import FeatureIndexView, scene_features
from coperceive.app.server import create_app
from coperceive.evaluation.predictions import read_run_meta
from coperceive.models.batch import RunOptions, run_batch
from coperceive.models.capture import FeatureError, parse_scene_index
from coperceive.models.spec import load_manifest
from coperceive.se3 import SE3
from coperceive.store import write_scene
from coperceive.viewdata import pose_times
from fastapi.testclient import TestClient

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as PLAIN

FEATURES = PLAIN.with_name("feature-model.yaml")
SCENE = "coop"


def _env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp")}


def _run(scenes: Path, out: Path, run_id: str, **options: Any) -> None:
    run_batch(
        load_manifest(FEATURES),
        scenes,
        out,
        run_id,
        RunOptions(**options),
        created_utc="2026-10-18T12:00:00Z",
        parent_env=_env(),
    )


def _block(out: Path, run_id: str) -> dict[str, Any]:
    provenance = read_run_meta(out, run_id).provenance
    assert provenance is not None
    return cast(dict[str, Any], provenance["feature_capture"])


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[int]]:
    """A scenes root with one cooperative scene and its predictions: ``full`` captured every
    frame, ``cut`` stopped at the byte budget after two frames, ``plain`` asked for nothing.
    Made once; each test gets its own copy (``served``), so a test may change files."""
    scene = replace(cooperative_scene(), scene_id=SCENE)
    scenes = tmp_path_factory.mktemp("features") / "scenes"
    write_scene(scene, scenes / SCENE)
    (scenes / SCENE / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    out = scenes / "predictions"
    _run(scenes, out, "full", capture_features=True)
    stored = (out / "full" / SCENE / "features" / "index.json").read_bytes()
    sizes = [frame.bytes for frame in parse_scene_index(stored, SCENE)]
    assert len(sizes) > 2
    _run(scenes, out, "cut", capture_features=True, capture_max_bytes=sum(sizes[:3]) - 1)
    _run(scenes, out, "plain")
    shutil.rmtree(out / ".work", ignore_errors=True)
    return scenes, list(pose_times(scene))


@pytest.fixture
def served(template: tuple[Path, list[int]], tmp_path: Path) -> tuple[Path, list[int]]:
    scenes = tmp_path / "scenes"
    shutil.copytree(template[0], scenes, symlinks=True)
    return scenes, template[1]


def _client(scenes: Path) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, bytes and JSON.
    return TestClient(create_app(root=scenes, token=None))


def _index(run_id: str) -> str:
    return f"/api/scenes/{SCENE}/predictions/{run_id}/features"


def _folder(scenes: Path, run_id: str = "full") -> Path:
    return scenes / "predictions" / run_id / SCENE / "features"


def _edit_entry(scenes: Path, run_id: str, **changes: object) -> None:
    """Change the scene's entry in the run's ``feature_capture`` block (run.json has no hash)."""
    path = scenes / "predictions" / run_id / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["provenance"]["feature_capture"]["scenes"][SCENE].update(changes)
    path.write_text(json.dumps(document), encoding="utf-8")


def _no_path(detail: str, scenes: Path) -> bool:
    return str(scenes) not in detail and str(scenes.resolve()) not in detail


def test_the_index_lists_each_stored_frame_with_its_planes_and_where_they_lie(
    served: tuple[Path, list[int]],
) -> None:
    scenes, times = served
    response = _client(scenes).get(_index("full"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["stop"], body["reason"]) == ("complete", None, None)
    assert body["max_bytes"] == _block(scenes / "predictions", "full")["max_bytes"]
    assert [frame["time_us"] for frame in body["frames"]] == times
    for frame in body["frames"]:
        stored = json.loads(
            (_folder(scenes) / f"{frame['time_us']}.features.json").read_text(encoding="utf-8")
        )
        assert body["model_class"] == stored["model"]["class"]
        kinds = [plane["kind"] for plane in frame["planes"]]
        assert kinds == [*(["agent"] * (len(kinds) - 1)), "fused"]
        offsets = [plane["offset"] for plane in frame["planes"]]
        sizes = [plane["rows"] * plane["cols"] for plane in frame["planes"]]
        assert offsets == [sum(sizes[:i]) for i in range(len(sizes))]
        assert frame["bytes"] == sum(sizes) == stored["planes_bytes"]
        # The corners are the grid's rectangle at the bottom of its height range, placed by
        # the fusing agent's pose: p_world = world_from_body * p_body.
        grid = stored["grid"]
        pose = SE3(**grid["world_from_body"])
        x, y = grid["corner_xy_m"]
        cx, cy = grid["col_edge_xy_m"]
        rx, ry = grid["row_edge_xy_m"]
        z = grid["z_range_m"][0]
        body_corners = [(x, y), (x + cx, y + cy), (x + rx, y + ry), (x + cx + rx, y + cy + ry)]
        expected = [pose.apply((px, py, z)) for px, py in body_corners]
        for got, want in zip(frame["corners"], expected, strict=True):
            assert all(math.isclose(a, b, abs_tol=1e-9) for a, b in zip(got, want, strict=True))
        assert frame["agent_id"] == grid["agent_id"]


def test_the_index_keys_are_the_documented_response_model(
    served: tuple[Path, list[int]],
) -> None:
    scenes, _ = served
    body = scene_features(scenes / "predictions", "full", SCENE)
    assert set(body) == set(FeatureIndexView.model_fields)
    FeatureIndexView.model_validate(body)


def test_the_planes_route_serves_the_frame_as_checked_bytes(
    served: tuple[Path, list[int]],
) -> None:
    scenes, times = served
    client = _client(scenes)
    response = client.get(f"{_index('full')}/{times[1]}")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.content == (_folder(scenes) / f"{times[1]}.features.bin").read_bytes()
    missing = client.get(f"{_index('cut')}/{times[-1]}")  # stopped before the last frame
    assert missing.status_code == 404
    assert "has no feature map at time" in missing.json()["detail"]


def test_a_capture_the_budget_stopped_says_so_and_where(served: tuple[Path, list[int]]) -> None:
    scenes, times = served
    body = _client(scenes).get(_index("cut")).json()
    assert (body["status"], body["stop"]) == ("partial", "budget")
    assert str(body["reason"]).startswith("byte budget reached")
    assert [frame["time_us"] for frame in body["frames"]] == times[:2]


def test_a_run_without_capture_and_a_scene_it_has_not_captured_say_so(
    served: tuple[Path, list[int]],
) -> None:
    scenes, _ = served
    client = _client(scenes)
    plain = client.get(_index("plain")).json()
    assert (plain["status"], plain["stop"], plain["frames"]) == ("not_captured", "not_captured", [])
    assert plain["max_bytes"] is None and plain["model_class"] is None
    assert client.get(f"{_index('plain')}/0").status_code == 404
    unknown = client.get(f"/api/scenes/{SCENE}/predictions/nothing/features")
    assert unknown.status_code == 404
    detail = unknown.json()["detail"]
    assert "has no run.json in the predictions root" in detail and _no_path(detail, scenes)
    assert client.get(f"/api/scenes/{SCENE}/predictions/.hidden/features").status_code == 400
    # A run id longer than a folder name may be: refused without the path the OS error holds.
    for route in (_index("r" * 300), f"{_index('r' * 300)}/0"):
        too_long = client.get(route)
        assert too_long.status_code == 409, too_long.text
        assert _no_path(too_long.json()["detail"], scenes), too_long.text


def test_a_run_that_captured_but_skipped_the_scene_says_so_apart_from_no_capture(
    served: tuple[Path, list[int]],
) -> None:
    """A run made without capture, then the same run id with capture and no --force: the
    scene, which has its boxes, is skipped; the run has a capture block that lists nothing
    for it, which is not the same as a run made without the option."""
    scenes, _ = served
    _run(scenes, scenes / "predictions", "plain", capture_features=True)
    assert SCENE not in _block(scenes / "predictions", "plain")["scenes"]
    body = _client(scenes).get(_index("plain")).json()
    assert (body["status"], body["stop"], body["frames"]) == ("not_captured", "not_in_capture", [])
    assert body["max_bytes"] is not None


def test_a_model_that_cannot_be_captured_and_an_unknown_status(
    served: tuple[Path, list[int]],
) -> None:
    scenes, _ = served
    client = _client(scenes)
    why = "model class Foo is not one the plugin captures"
    empty = {"index": None, "index_bytes": 0, "index_sha256": None, "frames": 0, "bytes": 0}
    _edit_entry(scenes, "full", status="unavailable", reason=why, **empty)
    response = client.get(_index("full"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["stop"], body["reason"]) == ("unavailable", "unavailable", why)
    assert body["frames"] == []
    _edit_entry(scenes, "cut", status="odd")
    odd = client.get(_index("cut"))
    assert odd.status_code == 409 and "unknown capture status" in odd.json()["detail"]
    _edit_entry(scenes, "cut", status="not_captured")  # a word of the answer, not of run.json
    assert client.get(_index("cut")).status_code == 409


def test_a_copy_of_the_run_without_its_features_folders_says_so(
    served: tuple[Path, list[int]], tmp_path: Path
) -> None:
    """The app's copy of a cluster run: ``run.json`` lists the maps and the folder is not
    here. The index says so with their number and size; a frame's planes are a 404; and with
    the folder in place the same index lists them."""
    scenes, times = served
    client = _client(scenes)
    whole = client.get(_index("full")).json()
    folder = _folder(scenes)
    size = sum(path.stat().st_size for path in folder.iterdir())
    assert (whole["saved_frames"], whole["saved_bytes"]) == (len(times), size)
    shutil.move(folder, tmp_path / "features")
    response = client.get(_index("full"))
    assert response.status_code == 200, response.text
    body = response.json()
    FeatureIndexView.model_validate(body)
    assert (body["status"], body["stop"], body["frames"]) == ("complete", "not_here", [])
    assert (body["saved_frames"], body["saved_bytes"]) == (len(times), size)
    planes = client.get(f"{_index('full')}/{times[0]}")
    assert planes.status_code == 404
    assert "this copy of the run has no features folder" in planes.json()["detail"]
    assert _no_path(planes.json()["detail"], scenes)
    # A link to nowhere is a link, not a missing folder.
    folder.symlink_to(tmp_path / "nowhere", target_is_directory=True)
    assert client.get(_index("full")).status_code == 409
    folder.unlink()
    shutil.move(tmp_path / "features", folder)
    assert client.get(_index("full")).json() == whole
    # A run that saved nothing for the scene has nothing to bring here.
    plain = client.get(_index("plain")).json()
    assert (plain["saved_frames"], plain["saved_bytes"]) == (0, 0)


def test_nothing_is_read_through_a_link(served: tuple[Path, list[int]], tmp_path: Path) -> None:
    scenes, times = served
    client = _client(scenes)
    predictions = scenes / "predictions"
    # A run folder that is a link: refused, whatever it leads to.
    (predictions / "linked").symlink_to(predictions / "full", target_is_directory=True)
    linked = client.get(_index("linked"))
    assert linked.status_code == 403 and "is a link" in linked.json()["detail"]
    # A planes file that is a link to an identical copy outside the run folder.
    planes = _folder(scenes) / f"{times[0]}.features.bin"
    outside = tmp_path / "elsewhere.bin"
    shutil.copyfile(planes, outside)
    planes.unlink()
    planes.symlink_to(outside)
    response = client.get(f"{_index('full')}/{times[0]}")
    assert response.status_code == 409 and "is a link" in response.json()["detail"]
    # A features folder that is a link to an identical copy.
    folder = _folder(scenes, "cut")
    shutil.copytree(folder, tmp_path / "copy")
    shutil.rmtree(folder)
    folder.symlink_to(tmp_path / "copy", target_is_directory=True)
    through = client.get(_index("cut"))
    assert through.status_code == 409 and "through a link" in through.json()["detail"]
    # A scene folder that is a link to an identical copy.
    scene_dir = predictions / "full" / SCENE
    shutil.move(scene_dir, tmp_path / "scene")
    scene_dir.symlink_to(tmp_path / "scene", target_is_directory=True)
    linked_scene = client.get(_index("full"))
    assert linked_scene.status_code == 409 and "through a link" in linked_scene.json()["detail"]
    # A run.json that is a link to an identical copy: refused before anything it says is used.
    record = predictions / "plain" / "run.json"
    shutil.copyfile(record, tmp_path / "run.json")
    record.unlink()
    record.symlink_to(tmp_path / "run.json")
    linked_record = client.get(_index("plain"))
    assert linked_record.status_code == 409
    detail = linked_record.json()["detail"]
    assert "run.json is a link" in detail and _no_path(detail, scenes)
    record.unlink()
    record.write_text("{", encoding="utf-8")
    broken = client.get(_index("plain"))
    assert broken.status_code == 409 and "not a run record" in broken.json()["detail"]


def test_a_file_changed_after_the_run_is_refused(served: tuple[Path, list[int]]) -> None:
    scenes, times = served
    client = _client(scenes)
    planes = _folder(scenes) / f"{times[0]}.features.bin"
    data = bytearray(planes.read_bytes())
    data[0] ^= 1
    planes.write_bytes(bytes(data))
    changed = client.get(f"{_index('full')}/{times[0]}")
    assert changed.status_code == 409
    detail = changed.json()["detail"]
    assert "does not match planes_sha256" in detail and "--force" in detail
    assert str(scenes) not in detail  # the reader's words, never a path
    index = _folder(scenes, "cut") / "index.json"
    index.write_text(index.read_text(encoding="utf-8") + " ", encoding="utf-8")
    refused = client.get(_index("cut"))
    assert refused.status_code == 409
    assert "not the file run.json lists" in refused.json()["detail"]


def _scene_index(**changes: object) -> bytes:
    digest = hashlib.sha256(b"x").hexdigest()
    frame = {
        "time_us": 100,
        "index": "100.features.json",
        "index_sha256": digest,
        "planes": "100.features.bin",
        "planes_sha256": digest,
        "bytes": 10,
    }
    document: dict[str, object] = {
        "format": "coperceive-feature-index",
        "format_version": 1,
        "scene_id": SCENE,
        "frames": [frame, {**frame, "time_us": 200, "index": "200.features.json"}],
    }
    document.update(changes)
    return json.dumps(document).encode("utf-8")


def test_the_scene_index_reader_takes_what_the_store_writes_and_nothing_else(
    served: tuple[Path, list[int]],
) -> None:
    scenes, times = served
    written = (_folder(scenes) / "index.json").read_bytes()
    assert [frame.time_us for frame in parse_scene_index(written, SCENE)] == times
    with pytest.raises(FeatureError, match="200.features.bin"):
        parse_scene_index(_scene_index(), SCENE)  # the second frame's planes name is wrong
    refusals: list[tuple[dict[str, object], str]] = [
        ({"format_version": 2}, "version 1"),
        ({"scene_id": "other"}, "another scene"),
        ({"frames": []}, "at least one frame"),
        ({"extra": 1}, "exactly the keys"),
    ]
    for changes, message in refusals:
        with pytest.raises(FeatureError, match=message):
            parse_scene_index(_scene_index(**changes), SCENE)
    loaded = json.loads(written)
    loaded["frames"].reverse()
    with pytest.raises(FeatureError, match="increasing time"):
        parse_scene_index(json.dumps(loaded).encode("utf-8"), SCENE)
    loaded["frames"] = [{**loaded["frames"][0], "index_sha256": "ABC"}]
    with pytest.raises(FeatureError, match="two SHA-256 digests"):
        parse_scene_index(json.dumps(loaded).encode("utf-8"), SCENE)
