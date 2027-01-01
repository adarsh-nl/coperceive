# SPDX-License-Identifier: Apache-2.0
"""The per-scene cache under the run directory (ADR 0011 decision 7)."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from coperceive.evaluation.config import DEFAULT_CONFIG
from coperceive.evaluation.evaluate import evaluate_run
from coperceive.evaluation.predictions import PredictionError, check_scene_id, read_boxes
from coperceive.model import Scene
from coperceive.models import batch
from coperceive.models.batch import RunOptions, run_batch
from coperceive.models.cache import CacheKey, SceneCache, prune
from coperceive.models.inputs import InputFile
from coperceive.models.protocol import BoxRow, Result
from coperceive.models.spec import load_manifest
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

CREATED = "2026-10-18T12:00:00Z"
MD5 = "0123456789abcdef0123456789abcdef"
ENV = {"python": "3.13", "checkpoint_md5": MD5}
SCENE = {"sensors": "1" * 64, "labels": "2" * 64}


def _env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp")}


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path, Scene]:
    scene = replace(cooperative_scene(), scene_id="coop")
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / "coop")
    return scenes, tmp_path / "predictions", scene


def _result(frame_id: int, agent_id: str = "vehicle") -> Result:
    box = BoxRow(
        agent_id,
        "single",
        "car",
        0.9,
        None,
        (5.0, 0.0, 0.0),
        (4.5, 1.9, 1.6),
        (1, 0, 0, 0),
        "world",
    )
    return Result(id=frame_id, boxes=(box,), artifacts=())


def test_path_is_plugin_model_md5_scene(tmp_path: Path) -> None:
    cache = SceneCache(tmp_path / "r1", plugin="fake", model="default")
    key = CacheKey("fake", "default", MD5, "coop")
    assert cache.path_for(key) == tmp_path / "r1" / "cache" / "fake" / "default" / MD5 / "coop"
    with pytest.raises(PredictionError):
        cache.path_for(CacheKey("fake", "default", MD5, "../x"))


def test_put_get_round_trip(roots: tuple[Path, Path, Scene], tmp_path: Path) -> None:
    _, _, scene = roots
    cache = SceneCache(tmp_path / "r1", plugin="fake", model="default")
    key = cache.key_for(scene, ENV)
    inputs = (InputFile("points.bin", tmp_path / "points.bin", 16, 1),)
    results = ((0, _result(1)), (100_000, _result(2)))
    directory = cache.put(
        key,
        manifest_sha256="a" * 64,
        options={"extra": False},
        fingerprint=SCENE,
        environment=ENV,
        inputs=inputs,
        results=results,
        artifacts=None,
    )
    assert (directory / "result.json").is_file()
    stored = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    assert stored["inputs"] == [{"path": "points.bin", "size": 16, "mtime_ns": 1}]
    assert stored["environment"] == ENV
    asked = {"scene": scene, "manifest_sha256": "a" * 64, "options": {"extra": False}}
    assert cache.get(key, **asked, fingerprint=SCENE) == results  # type: ignore[arg-type]
    assert stored["scene"] == SCENE and cache.outdated == set()
    for other in ({**SCENE, "sensors": "3" * 64}, {**SCENE, "labels": "3" * 64}):
        assert cache.get(key, **asked, fingerprint=other) is None  # type: ignore[arg-type]
    assert cache.outdated == {"coop"}


def test_other_options_or_manifest_miss(roots: tuple[Path, Path, Scene], tmp_path: Path) -> None:
    _, _, scene = roots
    cache = SceneCache(tmp_path / "r1", plugin="fake", model="default")
    key = cache.key_for(scene, ENV)
    cache.put(
        key,
        manifest_sha256="a" * 64,
        options={"extra": False},
        fingerprint=SCENE,
        environment=ENV,
        inputs=(),
        results=((0, _result(1)),),
        artifacts=None,
    )
    for digest, extra in (("a" * 64, True), ("b" * 64, False)):
        options = {"extra": extra}
        found = cache.get(
            key, scene=scene, manifest_sha256=digest, options=options, fingerprint=SCENE
        )
        assert found is None
    assert cache.outdated == set()  # nothing to say about the scene: it is another request
    assert (cache.path_for(key) / "result.json").is_file()  # a stale entry stays until overwritten


def test_corrupt_entry_is_dropped(roots: tuple[Path, Path, Scene], tmp_path: Path) -> None:
    _, _, scene = roots
    cache = SceneCache(tmp_path / "r1", plugin="fake", model="default")
    key = cache.key_for(scene, ENV)
    directory = cache.path_for(key)
    directory.mkdir(parents=True)
    (directory / "result.json").write_text("{", encoding="utf-8")
    assert (
        cache.get(key, scene=scene, manifest_sha256="a" * 64, options={}, fingerprint=SCENE) is None
    )
    assert not directory.exists()
    # Well-formed JSON whose rows fail validation is dropped too.
    directory.mkdir(parents=True)
    bad = _result(1, agent_id="ghost")
    cache.put(
        key,
        manifest_sha256="a" * 64,
        options={},
        fingerprint=SCENE,
        environment=ENV,
        inputs=(),
        results=((0, bad),),
        artifacts=None,
    )
    assert (
        cache.get(key, scene=scene, manifest_sha256="a" * 64, options={}, fingerprint=SCENE) is None
    )
    assert not directory.exists()


def _run(roots: tuple[Path, Path, Scene], **kwargs: object) -> batch.BatchReport:
    scenes, out, _ = roots
    options = RunOptions(**kwargs)  # type: ignore[arg-type]
    return run_batch(
        load_manifest(FAKE), scenes, out, "r1", options, created_utc=CREATED, parent_env=_env()
    )


def test_second_batch_run_is_all_hits_and_starts_no_child(
    roots: tuple[Path, Path, Scene], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, out, _ = roots
    first = _run(roots)
    assert first.cache_hits == 0 and first.frames_run > 0
    cache_dir = out / "r1" / "cache" / "fake" / "default"
    assert [p.name for p in cache_dir.iterdir()][0].isalnum()
    rows_first = read_boxes(out, "r1", "coop")

    def no_child(*args: object, **kwargs: object) -> object:
        raise AssertionError("a cached run must not start a plugin process")

    monkeypatch.setattr(batch.PluginProcess, "start", no_child)
    second = _run(roots, force=True)
    assert second.cache_hits == 1 and second.frames_run == 0
    assert second.completed == ("coop",) and second.status == "complete"
    assert read_boxes(out, "r1", "coop") == rows_first
    provenance = batch.read_run_meta(out, "r1").provenance
    assert provenance is not None and provenance["cache_hits"] == 1


def test_no_cache_option_sends_every_frame(roots: tuple[Path, Path, Scene]) -> None:
    _, out, _ = roots
    first = _run(roots, cache=False)
    assert not (out / "r1" / "cache").exists()
    second = _run(roots, cache=False, force=True)
    assert second.cache_hits == 0 and second.frames_run == first.frames_run > 0


def test_cache_dir_is_not_a_scene(roots: tuple[Path, Path, Scene]) -> None:
    scenes, out, _ = roots
    _run(roots)
    with pytest.raises(PredictionError, match="cache"):
        check_scene_id("cache")
    report = evaluate_run(scenes, out, "r1", DEFAULT_CONFIG, created_utc=CREATED)
    assert report.evaluated == ("coop",) and report.errors == ()
    with pytest.raises(PredictionError):
        read_boxes(out, "r1", "cache")


def test_dependency_artifacts_come_from_the_cache(roots: tuple[Path, Path, Scene]) -> None:
    _, out, scene = roots
    _run(roots, options={"misbehave": "marker"})
    provenance = batch.read_run_meta(out, "r1").provenance
    assert provenance is not None
    environment = cast(dict[str, str], provenance["environment"])
    cache = SceneCache(out / "r1", plugin="fake", model="default")
    key = cache.key_for(scene, environment)
    artifacts = cache.artifact_dir(key)
    assert artifacts is not None
    assert (artifacts / "marker" / "done.txt").read_text(encoding="utf-8") == "done\n"


def test_prune_counts(roots: tuple[Path, Path, Scene]) -> None:
    _, out, _ = roots
    _run(roots)
    assert prune(out, run_id="r1", plugin="other", model=None) == 0
    assert prune(out, run_id="r1", plugin=None, model=None) == 1
    assert not (out / "r1" / "cache").exists()
    assert prune(out, run_id=None, plugin=None, model=None) == 0


def _copy_plugin(tmp_path: Path) -> Path:
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    for name in ("model.yaml", "worker.py"):
        (plugin / name).write_bytes((FAKE.parent / name).read_bytes())
    return plugin / "model.yaml"


def _run_with(manifest_path: Path, scenes: Path, out: Path, **kwargs: object) -> batch.BatchReport:
    options = RunOptions(**kwargs)  # type: ignore[arg-type]
    manifest = load_manifest(manifest_path)
    return run_batch(manifest, scenes, out, "r1", options, created_utc=CREATED, parent_env=_env())


def _count_starts(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    starts: list[int] = []
    original = batch.PluginProcess.start

    def counting(*args: object, **kwargs: object) -> object:
        starts.append(1)
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(batch.PluginProcess, "start", counting)
    return starts


def test_changed_checkpoint_bytes_miss_the_cache_and_start_the_child(
    roots: tuple[Path, Path, Scene], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache key is recomputed from the checkpoint on disk, never taken from the old
    run.json: new bytes mean a new digest, a miss and a fresh child."""
    scenes, out, _ = roots
    manifest_path = _copy_plugin(tmp_path)
    starts = _count_starts(monkeypatch)
    first = _run_with(manifest_path, scenes, out)
    assert first.frames_run > 0 and len(starts) == 1
    provenance = batch.read_run_meta(out, "r1").provenance
    assert provenance is not None
    record = cast(dict[str, object], provenance["checkpoint"])
    assert record["path"] == str((manifest_path.parent / "worker.py").resolve())
    old_md5 = record["md5"]
    assert len(str(old_md5)) == 32
    # Same bytes, touched mtime: re-hashed, same digest, still a hit, no child.
    worker = manifest_path.parent / "worker.py"
    os.utime(worker, ns=(1, 1))
    second = _run_with(manifest_path, scenes, out, force=True)
    assert second.cache_hits == 1 and second.frames_run == 0 and len(starts) == 1
    # Changed bytes: a new digest, a miss, the child runs again under a new cache directory.
    worker.write_bytes(worker.read_bytes() + b"\n# a new checkpoint\n")
    third = _run_with(manifest_path, scenes, out, force=True)
    assert third.cache_hits == 0 and third.frames_run == first.frames_run and len(starts) == 2
    provenance = batch.read_run_meta(out, "r1").provenance
    assert provenance is not None
    new_md5 = cast(dict[str, object], provenance["checkpoint"])["md5"]
    assert new_md5 != old_md5
    digests = sorted(p.name for p in (out / "r1" / "cache" / "fake" / "default").iterdir())
    assert digests == sorted([str(old_md5), str(new_md5)])


def test_hello_digest_that_disagrees_with_the_file_is_a_violation(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    scenes, out, _ = roots
    manifest_path = _copy_plugin(tmp_path)
    worker = manifest_path.parent / "worker.py"
    worker.write_text(
        worker.read_text(encoding="utf-8").replace(
            '"checkpoint_md5": _own_md5()', '"checkpoint_md5": "0" * 32'
        ),
        encoding="utf-8",
    )
    report = _run_with(manifest_path, scenes, out)
    assert report.status == "partial" and report.reason is not None
    assert "hashes to" in report.reason
