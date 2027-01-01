# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""Preparing a scene again never loses the old one.

Both places that build a scene again are checked: local ingest (``ingest_one``) and the
cluster cache's per-scene worker. The worker is called in this process, not through the
pool of ``prepare_cluster_dataset``, so that a patched ``os`` or store function reaches it.
The old scene is made stale by writing another manifest digest into its ``COMPLETE.json``,
as in ``tests/test_stale_on_manifest.py``.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from coperceive import cluster_datasets
from coperceive.adapters.ingest import COMPLETE, MANIFEST_SHA256, IngestError, ingest
from coperceive.adapters.registry import resolve_adapter
from coperceive.store import read_scene
from coperceive.viewdata import scene_directories

from tests.opencood_release import two_cav_scene
from tests.opencood_release import write_release as write_opencood

SCENE = "scene_0001"
OLD_DIGEST = "0" * 64
PARAMS = {"split": "test"}


def _local(raw: Path, root: Path) -> str | None:
    """Prepare the scene with local ingest; the error, or ``None`` when it succeeded."""
    try:
        ingest(resolve_adapter("opv2v"), raw, root, params=PARAMS, workers=1)
    except IngestError as exc:
        return str(exc)
    return None


def _cluster(raw: Path, root: Path) -> str | None:
    """Prepare the scene with the cluster worker; the recorded reason, or ``None``."""
    if not (root / "dataset.json").is_file():
        cluster_datasets.prepare_cluster_dataset("opv2v", raw / "test", root)
    _scene_id, state, reason, _prepared = cluster_datasets._claim_and_prepare_scene(
        "opv2v", str(raw), str(root), SCENE, PARAMS, None
    )
    if state == "ready":
        return None
    assert state == "failed" and reason
    return reason


Prepare = Callable[[Path, Path], str | None]
both = pytest.mark.parametrize("prepare", [_local, _cluster])


def _digest(scene: Path) -> str:
    return json.loads((scene / COMPLETE).read_text(encoding="utf-8"))[MANIFEST_SHA256]


def _make_stale(scene: Path) -> None:
    marker = json.loads((scene / COMPLETE).read_text(encoding="utf-8"))
    marker[MANIFEST_SHA256] = OLD_DIGEST
    (scene / COMPLETE).write_text(json.dumps(marker), encoding="utf-8")


def _files(scene: Path) -> dict[str, bytes]:
    return {
        path.relative_to(scene).as_posix(): path.read_bytes()
        for path in scene.rglob("*")
        if path.is_file()
    }


def _old_scene(tmp_path: Path, prepare: Prepare) -> tuple[Path, Path, dict[str, bytes]]:
    """A raw tree, the folder its scene was prepared into, and the files of that scene,
    which the next preparation has to build again."""
    raw, root = tmp_path / "raw", tmp_path / "scenes"
    write_opencood(raw, "test", [two_cav_scene(SCENE)])
    assert prepare(raw, root) is None
    _make_stale(root / SCENE)
    return raw, root, _files(root / SCENE)


def _break_raw(raw: Path) -> None:
    (raw / "test" / SCENE / "641" / "000069.pcd").write_text("not a point cloud", encoding="utf-8")


def _assert_old(root: Path, old: dict[str, bytes]) -> None:
    """The old scene is at its name with equal content, and nothing else is left."""
    assert _files(root / SCENE) == old
    assert read_scene(root / SCENE).scene_id == SCENE
    _assert_no_leftovers(root)


def _assert_new(root: Path) -> None:
    assert _digest(root / SCENE) != OLD_DIGEST
    assert read_scene(root / SCENE).scene_id == SCENE
    _assert_no_leftovers(root)


def _assert_no_leftovers(root: Path) -> None:
    assert not (root / f".old-{SCENE}").exists()
    assert not (root / ".partial" / SCENE).exists()


def _kill_between_the_renames(root: Path) -> None:
    """The disk as a kill leaves it once the old scene is set aside and the new one is
    not yet in place; in a cluster cache the scene's claim is left behind too."""
    (root / SCENE).rename(root / f".old-{SCENE}")
    dataset_json = root / "dataset.json"
    if dataset_json.is_file():
        dataset = json.loads(dataset_json.read_text(encoding="utf-8"))
        # Claimed long ago, so that the next preparation takes the scene over.
        dataset["scenes"][SCENE].update({"state": "preparing", "claimed_unix": 0})
        dataset_json.write_text(json.dumps(dataset), encoding="utf-8")


def _refuse_the_new_name(monkeypatch: pytest.MonkeyPatch, final: Path) -> None:
    """Renaming the new scene out of ``.partial`` to ``final`` fails; other renames work."""

    def guarded(real: Callable[..., None]) -> Callable[..., None]:
        def rename(src: str | Path, dst: str | Path, **kwargs: Any) -> None:
            if Path(dst) == final and Path(src).parent.name == ".partial":
                raise OSError("the new name was refused")
            real(src, dst, **kwargs)

        return rename

    monkeypatch.setattr(os, "rename", guarded(os.rename))
    monkeypatch.setattr(os, "replace", guarded(os.replace))


@both
def test_a_load_error_keeps_the_old_scene(tmp_path: Path, prepare: Prepare) -> None:
    raw, root, old = _old_scene(tmp_path, prepare)
    _break_raw(raw)
    error = prepare(raw, root)
    assert error is not None and "000069.pcd" in error
    _assert_old(root, old)


@both
def test_a_write_error_keeps_the_old_scene(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepare: Prepare
) -> None:
    raw, root, old = _old_scene(tmp_path, prepare)

    def disk_full(_scene: object, path: Path) -> None:
        (path / "manifest.json").write_text("{}", encoding="utf-8")
        raise OSError("no space left")

    monkeypatch.setattr("coperceive.store.write_scene", disk_full)
    error = prepare(raw, root)
    assert error is not None and "no space left" in error
    _assert_old(root, old)


@both
def test_an_old_scene_is_replaced_and_nothing_is_left_over(
    tmp_path: Path, prepare: Prepare
) -> None:
    raw, root, _old = _old_scene(tmp_path, prepare)
    # What a kill during the removal of an even older scene leaves.
    (root / f".old-{SCENE}").mkdir()
    (root / f".old-{SCENE}" / "poses.parquet").write_bytes(b"half removed")
    assert prepare(raw, root) is None
    _assert_new(root)


@both
def test_a_failed_second_rename_gives_the_old_scene_its_name_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepare: Prepare
) -> None:
    raw, root, old = _old_scene(tmp_path, prepare)
    with monkeypatch.context() as patched:
        _refuse_the_new_name(patched, root / SCENE)
        error = prepare(raw, root)
    assert error is not None and "the new name was refused" in error
    _assert_old(root, old)
    assert prepare(raw, root) is None
    _assert_new(root)


@both
def test_a_kill_between_the_renames_is_recovered_also_when_the_next_build_fails(
    tmp_path: Path, prepare: Prepare
) -> None:
    raw, root, old = _old_scene(tmp_path, prepare)
    _kill_between_the_renames(root)
    assert scene_directories(root) == []  # the set-aside copy is not listed as a scene
    good = (raw / "test" / SCENE / "641" / "000069.pcd").read_bytes()
    _break_raw(raw)
    assert prepare(raw, root) is not None
    _assert_old(root, old)

    (raw / "test" / SCENE / "641" / "000069.pcd").write_bytes(good)
    _kill_between_the_renames(root)
    assert prepare(raw, root) is None
    _assert_new(root)


def test_a_recovered_scene_that_is_up_to_date_is_not_built_again(tmp_path: Path) -> None:
    raw, root, _old = _old_scene(tmp_path, _local)
    assert _local(raw, root) is None
    current = _files(root / SCENE)
    _kill_between_the_renames(root)
    report = ingest(resolve_adapter("opv2v"), raw, root, params=PARAMS, workers=1)
    assert report.skipped == (SCENE,)
    _assert_old(root, current)


def test_a_copy_left_by_a_kill_during_its_removal_is_removed_by_the_next_run(
    tmp_path: Path,
) -> None:
    raw, root, _old = _old_scene(tmp_path, _local)
    assert _local(raw, root) is None
    current = _files(root / SCENE)
    shutil.copytree(root / SCENE, root / f".old-{SCENE}")
    report = ingest(resolve_adapter("opv2v"), raw, root, params=PARAMS, workers=1)
    assert report.skipped == (SCENE,)
    _assert_old(root, current)


@both
def test_a_half_removed_copy_is_not_taken_for_the_old_scene(
    tmp_path: Path, prepare: Prepare
) -> None:
    raw, root, _old = _old_scene(tmp_path, prepare)
    _kill_between_the_renames(root)
    (root / f".old-{SCENE}" / COMPLETE).unlink()
    _break_raw(raw)
    assert prepare(raw, root) is not None
    assert not (root / SCENE).exists()


@both
def test_an_old_scene_that_cannot_be_removed_does_not_fail_the_preparation(
    tmp_path: Path, prepare: Prepare
) -> None:
    raw, root, _old = _old_scene(tmp_path, prepare)
    locked = root / SCENE / "locked"
    locked.mkdir()
    (locked / "note.txt").write_text("x", encoding="utf-8")
    locked.chmod(0o500)
    try:
        assert prepare(raw, root) is None
        assert _digest(root / SCENE) != OLD_DIGEST
        assert not (root / SCENE / "locked").exists()
        assert [path.name for path in scene_directories(root)] == [SCENE]
        assert not (root / f".old-{SCENE}" / COMPLETE).exists()
    finally:
        for folder in root.glob("*/locked"):
            folder.chmod(0o700)


@both
def test_an_old_copy_that_stays_refuses_the_next_replacement_and_says_what_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepare: Prepare
) -> None:
    raw, root, _old = _old_scene(tmp_path, prepare)
    aside = root / f".old-{SCENE}"
    real: Callable[..., None] = shutil.rmtree

    def rmtree(path: str | Path, **kwargs: Any) -> None:
        if Path(path) != aside:
            real(path, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "rmtree", rmtree)
        assert prepare(raw, root) is None
        _make_stale(root / SCENE)
        old = _files(root / SCENE)
        error = prepare(raw, root)
    assert error is not None and f"{aside} could not be removed" in error
    assert "the scene is unchanged" in error and "delete it" in error
    assert _files(root / SCENE) == old
    assert read_scene(root / SCENE).scene_id == SCENE

    shutil.rmtree(aside)  # what the text asks for
    assert prepare(raw, root) is None
    _assert_new(root)


@both
def test_a_link_at_the_set_aside_name_is_refused(tmp_path: Path, prepare: Prepare) -> None:
    raw, root, old = _old_scene(tmp_path, prepare)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    (root / f".old-{SCENE}").symlink_to(outside, target_is_directory=True)
    error = prepare(raw, root)
    assert error is not None and "symlink" in error
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert _files(root / SCENE) == old


def test_a_finished_partial_replaces_the_old_scene_or_leaves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw, root, _old = _old_scene(tmp_path, _local)
    assert _local(raw, root) is None
    partial = root / ".partial" / SCENE
    shutil.copytree(root / SCENE, partial)
    _make_stale(root / SCENE)
    old = _files(root / SCENE)

    with monkeypatch.context() as patched:
        _refuse_the_new_name(patched, root / SCENE)
        error = _local(raw, root)
    assert error is not None and "the new name was refused" in error
    assert _files(root / SCENE) == old
    assert (partial / COMPLETE).is_file()  # the finished scene waits for the next run

    report = ingest(resolve_adapter("opv2v"), raw, root, params=PARAMS, workers=1)
    assert report.resumed == (SCENE,)
    _assert_new(root)


def test_a_failed_cluster_preparation_is_recorded_while_the_old_scene_stays(
    tmp_path: Path,
) -> None:
    raw, root, old = _old_scene(tmp_path, _cluster)
    _break_raw(raw)
    document = cluster_datasets.prepare_cluster_dataset("opv2v", raw / "test", root)
    (record,) = document["scenes"]
    assert record["state"] == "failed" and "000069.pcd" in record["reason"]
    assert record["prepared_unix"] is None
    _assert_old(root, old)
