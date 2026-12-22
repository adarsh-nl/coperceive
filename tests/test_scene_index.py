# SPDX-License-Identifier: Apache-2.0
"""The scene index: its facts on synthetic scenes, its file, and when a scene is read again."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from coperceive.diagnostics import shared_objects
from coperceive.evaluation.schemautil import SchemaError, validate_schema
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    Clock,
    Scene,
    StampedPose,
)
from coperceive.query import TimeMode, query_agents
from coperceive.se3 import SE3
from coperceive.search import index as index_module
from coperceive.search.index import (
    Facts,
    SceneFacts,
    SceneIndexError,
    build_index,
    check_index,
    default_index_path,
    dump_index,
    load_index,
    parse_index,
    scene_folders,
)
from coperceive.store import write_scene

from tests.conftest import sample_scene
from tests.cooperative import cooperative_scene

ROOT = Path(__file__).parents[1]
SCHEMA = json.loads((ROOT / "docs/spec/scene-index.schema.json").read_text(encoding="utf-8"))
PATHS = ("coop", "nested/pair", "town")


def town_scene(*, extra_box: bool = False, times_us: tuple[int, ...] = (0, 100_000)) -> Scene:
    """Two vehicles 40 m apart that state a map, a weather and a time of day.

    Both have a pose at every time of ``times_us``, 3 m further along y each time; the
    boxes are at the first two times.
    """
    platform = (("map_name", "Carla/Maps/Town03"), ("time_of_day", "night"), ("weather", "rain"))
    agents = tuple(
        Agent(
            name,
            AgentType.VEHICLE,
            tuple(
                StampedPose(time_us, SE3.identity().translation(x, 3.0 * step, 0.0))
                for step, time_us in enumerate(times_us)
            ),
            platform,
        )
        for name, x in (("a", 0.0), ("b", 40.0))
    )
    box = SE3.identity()
    first, second = times_us[:2]
    annotations = [
        Annotation("a", first, "1", "car", (30.0, 40.0, 0.0), (4.0, 2.0, 1.5), box),
        Annotation("a", second, "1", "car", (6.0, 8.0, 0.0), (4.0, 2.0, 1.5), box),
        Annotation("b", second, None, "cyclist", (0.0, 5.0, 0.0), (1.8, 0.6, 1.6), box),
    ]
    if extra_box:
        annotations.append(
            Annotation("b", first, None, "car", (3.0, 4.0, 0.0), (4.0, 2.0, 1.5), box)
        )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id="town-night",
        world_frame="carla-map",
        clock=Clock("us", "scene search fixture"),
        agents=agents,
        sensors=(),
        annotations=tuple(annotations),
        objects=shared_objects(annotations),
    )


def write_fixture_scene(scene: Scene, folder: Path, adapter: str | None) -> None:
    """A prepared scene. ``adapter`` None writes a marker that names no adapter."""
    write_scene(scene, folder)
    marker: dict[str, object] = {"scene_id": scene.scene_id, "schema_version": SCHEMA_VERSION}
    if adapter is not None:
        marker["adapter"] = adapter
    (folder / "COMPLETE.json").write_text(json.dumps(marker) + "\n", encoding="utf-8")


def write_library(root: Path) -> Path:
    """Three scenes, one of them a folder deeper, and three folders an index must skip."""
    write_fixture_scene(cooperative_scene(), root / "coop", "griffin")
    write_fixture_scene(sample_scene(), root / "nested" / "pair", None)
    write_fixture_scene(town_scene(), root / "town", "opv2v")
    write_fixture_scene(sample_scene(), root / ".trash" / "old", None)
    write_fixture_scene(sample_scene(), root / "import.partial", None)
    shared_map = root / "maps" / "town03"  # has a manifest.json of its own, and is not a scene
    shared_map.mkdir(parents=True)
    (shared_map / "manifest.json").write_text('{"format": "a map"}\n', encoding="utf-8")
    return root


def _files(root: Path) -> dict[str, tuple[int, int]]:
    return {
        path.relative_to(root).as_posix(): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _facts(
    agent_types: dict[str, int], classes: dict[str, int], **stats: Mapping[str, float]
) -> Facts:
    return Facts(
        agents=sum(agent_types.values()),
        agent_types=agent_types,
        boxes=sum(classes.values()),
        classes=classes,
        **stats,
    )


def test_the_cooperative_fixture_is_indexed_with_its_known_numbers(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    report = build_index(root)
    assert (report.indexed, report.reused, report.failed) == (PATHS, (), ())
    assert report.index_path == root / ".coperceive-index" / "scenes.json"
    scenes = {scene.path: scene for scene in load_index(report.index_path)}
    assert tuple(scenes) == PATHS
    coop = scenes["coop"]
    assert (coop.scene_id, coop.dataset, coop.duration_s) == ("coop-fixture", "griffin", 0.4)
    assert (coop.town, coop.weather, coop.time_of_day) == (None, None, None)
    assert coop.facts == _facts(
        {"vehicle": 1, "uav": 1, "infrastructure": 1},
        {"car": 4, "pedestrian": 1, "sign": 1, "truck": 1, "pole": 1, "cone": 1},
        range_m={"min": 0.0, "median": 0.0, "max": 8.944},
        agent_distance_m={"min": 5.0, "max": 100.0},
        seen_by={"one": 2, "many": 2},
        visibility={"min": 0.4},
    )
    nobody: Mapping[str, float] = {"one": 0, "many": 0}
    assert [(row.time_us, row.facts) for row in coop.samples] == [
        (
            0,
            _facts(
                {"vehicle": 1, "infrastructure": 1},
                {"pole": 1},
                range_m={"min": 0.0, "median": 0.0, "max": 0.0},
                agent_distance_m={"min": 100.0, "max": 100.0},
                seen_by={"one": 1, "many": 0},
            ),
        ),
        (50_000, _facts({"uav": 1}, {}, seen_by=nobody)),
        (
            100_000,
            _facts(
                {"vehicle": 1, "uav": 1},
                {"car": 3, "pedestrian": 1, "sign": 1, "truck": 1},
                range_m={"min": 0.0, "median": 0.707, "max": 8.944},
                agent_distance_m={"min": 5.0, "max": 5.0},
                seen_by={"one": 1, "many": 2},
                visibility={"min": 0.4},
            ),
        ),
        (160_000, _facts({"uav": 1}, {}, seen_by=nobody)),
        (
            200_000,
            _facts(
                {"vehicle": 1, "uav": 1},
                {"car": 1, "cone": 1},
                range_m={"min": 0.0, "median": 1.118, "max": 2.236},
                agent_distance_m={"min": 5.0, "max": 5.0},
                seen_by={"one": 1, "many": 0},
            ),
        ),
        (300_000, _facts({"vehicle": 1}, {}, seen_by=nobody)),
        (400_000, _facts({"infrastructure": 1}, {}, seen_by=nobody)),
    ]


def test_a_fact_the_scene_does_not_record_is_absent_not_guessed(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    report = build_index(root)
    scenes = {scene.path: scene for scene in load_index(report.index_path)}
    pair = scenes["nested/pair"]  # its marker names no adapter: no dataset, no observer field
    assert (pair.scene_id, pair.dataset, pair.town, pair.weather) == ("synthetic", None, None, None)
    assert pair.facts == _facts(
        {"vehicle": 1, "uav": 1},
        {"car": 2, "pedestrian": 1},
        range_m={"min": 1.0, "median": 1.0, "max": 3.162},
        agent_distance_m={"min": 0.0, "max": 0.0},
        visibility={"min": 0.8},
    )
    assert [row.facts.seen_by for row in pair.samples] == [None, None, None]
    town = scenes["town"]
    assert (town.dataset, town.town, town.weather, town.time_of_day) == (
        "opv2v",
        "Town03",
        "rain",
        "night",
    )
    assert town.facts == _facts(
        {"vehicle": 2},
        {"car": 2, "cyclist": 1},
        range_m={"min": 5.0, "median": 10.0, "max": 50.0},
        agent_distance_m={"min": 40.0, "max": 40.0},
        seen_by={"one": 1, "many": 0},
    )
    document = json.loads(report.index_path.read_text(encoding="utf-8"))
    stored = {scene["path"]: scene for scene in document["scenes"]}
    assert "weather" not in stored["coop"] and "dataset" not in stored["nested/pair"]
    assert "seen_by" not in stored["nested/pair"]["facts"]
    assert "visibility" not in stored["town"]["facts"]
    assert "null" not in report.index_path.read_text(encoding="utf-8")


def test_point_data_is_not_needed_and_no_scene_folder_is_written_to(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    with_points = dump_index(load_index(build_index(root, tmp_path / "a.json").index_path))
    for path in PATHS:
        (root / path / "points.bin").unlink()
        (root / path / "point_index.parquet").unlink()
    before = _files(root)
    report = build_index(root, rebuild=True)
    assert dump_index(load_index(report.index_path)) == with_points
    after = _files(root)
    assert set(after) - set(before) == {".coperceive-index/scenes.json"}
    assert {name: stat for name, stat in after.items() if name in before} == before


def test_the_same_scenes_give_the_same_bytes(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    first = build_index(root, tmp_path / "first.json")
    second = build_index(root, tmp_path / "second.json")
    assert first.index_path.read_bytes() == second.index_path.read_bytes()
    assert first.size_bytes == len(first.index_path.read_bytes())
    again = build_index(root, tmp_path / "first.json", rebuild=True)
    assert (again.indexed, again.reused, again.written) == (PATHS, (), False)
    text = first.index_path.read_text(encoding="utf-8")
    assert dump_index(parse_index(json.loads(text))) == text
    validate_schema(json.loads(text), SCHEMA)


def test_only_a_changed_scene_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_library(tmp_path / "scenes")
    read: list[str] = []
    real = index_module.index_scene

    def counting(folder: Path, path: str, digest: str) -> SceneFacts:
        read.append(path)
        return real(folder, path, digest)

    monkeypatch.setattr(index_module, "index_scene", counting)
    assert build_index(root).written is True
    assert read == list(PATHS)
    read.clear()
    unchanged = build_index(root)
    assert (unchanged.indexed, unchanged.reused, unchanged.written) == ((), PATHS, False)
    assert read == []

    write_fixture_scene(town_scene(extra_box=True), root / "town", "opv2v")
    changed = build_index(root)
    assert (changed.indexed, changed.reused, changed.written) == (("town",), PATHS[:2], True)
    assert read == ["town"]
    fresh = build_index(root, tmp_path / "fresh.json")
    assert changed.index_path.read_bytes() == fresh.index_path.read_bytes()

    read.clear()
    manifest = root / "coop" / "manifest.json"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert build_index(root).indexed == ("coop",)  # the manifest's bytes are part of the digest
    shutil.rmtree(root / "nested")
    write_fixture_scene(sample_scene(), root / "added", None)
    moved = build_index(root)
    assert (moved.indexed, moved.reused, moved.removed) == (
        ("added",),
        ("coop", "town"),
        ("nested/pair",),
    )
    assert read == ["coop", "added"]


def test_a_stale_index_is_noticed_without_reading_tables(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    scenes = load_index(build_index(root).index_path)
    assert check_index(root, scenes) == {"changed": [], "new": [], "removed": []}
    write_fixture_scene(town_scene(extra_box=True), root / "town", "opv2v")
    write_fixture_scene(sample_scene(), root / "added", None)
    shutil.rmtree(root / "coop")
    stale = {"changed": ["town"], "new": ["added"], "removed": ["coop"]}
    assert check_index(root, scenes) == stale


def test_one_unreadable_scene_is_reported_and_the_others_are_indexed(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    write_fixture_scene(sample_scene(), root / "broken", None)
    (root / "broken" / "annotations.parquet").write_bytes(b"not a parquet file")
    report = build_index(root)
    assert report.indexed == PATHS
    assert [path for path, _reason in report.failed] == ["broken"]
    assert [scene.path for scene in load_index(report.index_path)] == list(PATHS)


def test_the_index_never_goes_inside_a_scene_folder(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    with pytest.raises(SceneIndexError, match="inside the scene folder"):
        build_index(root, root / "coop" / "index.json")
    with pytest.raises(SceneIndexError, match="inside the scene folder"):
        build_index(root / "coop")  # the folder is itself a scene: the default would be inside it
    outside = build_index(root / "coop", tmp_path / "one.json")
    assert [scene.path for scene in load_index(outside.index_path)] == ["."]
    assert not (root / "coop" / ".coperceive-index").exists()
    assert default_index_path(root) == root / ".coperceive-index" / "scenes.json"


def test_a_manifest_json_that_is_no_scene_does_not_block_the_index(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "manifest.json").write_text('{"name": "a web app"}\n', encoding="utf-8")
    root = write_library(project / "data" / "scenes")
    report = build_index(root)  # a folder above has a manifest.json and none of a scene's files
    assert (report.indexed, report.index_path) == (PATHS, default_index_path(root))
    (project / "COMPLETE.json").write_text("{}\n", encoding="utf-8")  # now it reads as a scene
    with pytest.raises(SceneIndexError, match="would be inside the scene folder .*project"):
        build_index(root, rebuild=True)


def test_a_root_that_is_listed_as_a_scene_never_gets_the_index_inside_it(tmp_path: Path) -> None:
    root = tmp_path / "project"
    write_library(root / "scenes")
    (root / "manifest.json").write_text('{"name": "a web app"}\n', encoding="utf-8")
    before = _files(root)
    with pytest.raises(SceneIndexError, match="would be inside the scene folder"):
        build_index(root)  # with a manifest.json the root is listed as the one scene "."
    assert _files(root) == before and not (root / ".coperceive-index").exists()


def test_a_box_at_a_time_without_a_pose_is_in_no_sample_and_in_no_scene_count(
    tmp_path: Path,
) -> None:
    scene = town_scene()
    stray = Annotation("a", 50_000, None, "truck", (1.0, 1.0, 0.0), (8.0, 2.5, 3.0), SE3.identity())
    annotations = (*scene.annotations, stray)
    odd = replace(scene, annotations=annotations, objects=shared_objects(annotations))
    write_fixture_scene(odd, tmp_path / "scenes" / "town", "opv2v")
    (facts,) = load_index(build_index(tmp_path / "scenes").index_path)
    assert [sample.time_us for sample in facts.samples] == [0, 100_000]
    assert facts.facts.boxes == 3 == sum(sample.facts.boxes for sample in facts.samples)
    assert "truck" not in facts.facts.classes


def test_an_index_file_nested_too_deeply_is_reported_and_built_again(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    index = build_index(root).index_path
    good = index.read_text(encoding="utf-8")
    index.write_text("[" * 100_000, encoding="utf-8")
    with pytest.raises(SceneIndexError, match="could not be read .* --rebuild"):
        load_index(index)
    report = build_index(root)
    assert (report.indexed, report.reused, report.written) == (PATHS, (), True)
    assert index.read_text(encoding="utf-8") == good


def test_the_agents_at_a_sample_are_those_an_exact_time_query_finds(tmp_path: Path) -> None:
    """The builder looks a time up in each agent's pose table; ``coperceive.query`` owns
    the rule, so the two are held equal on every fixture scene."""
    for number, scene in enumerate((cooperative_scene(), sample_scene(), town_scene())):
        root = tmp_path / str(number)
        write_fixture_scene(scene, root / "one", None)
        (indexed,) = load_index(build_index(root).index_path)
        types = {agent.agent_id: agent.agent_type.value for agent in scene.agents}
        assert len(indexed.samples) >= 2
        for row in indexed.samples:
            hits = query_agents(scene, row.time_us, TimeMode.EXACT, tolerance_us=0)
            found = Counter(types[hit.agent_id] for hit in hits if hit.matched)
            assert (row.facts.agents, row.facts.agent_types) == (sum(found.values()), found)


def test_a_target_that_cannot_be_written_is_refused_before_any_scene_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_library(tmp_path / "scenes")
    read: list[str] = []
    real = index_module.index_scene

    def counting(folder: Path, path: str, digest: str) -> SceneFacts:
        read.append(path)
        return real(folder, path, digest)

    monkeypatch.setattr(index_module, "index_scene", counting)
    a_file = tmp_path / "notes.txt"
    a_file.write_text("not a folder\n", encoding="utf-8")
    a_folder = tmp_path / "already-a-folder"
    a_folder.mkdir()
    message = (
        r"^The index file .* cannot be written \(.*\)\. "
        r"Pass --index PATH with a file in a folder you can write to\.$"
    )
    with pytest.raises(SceneIndexError, match=message):
        build_index(root, a_file / "scenes.json")  # its folder is a regular file
    with pytest.raises(SceneIndexError, match=r"cannot be written \(it is a folder, not a file"):
        build_index(root, a_folder)
    assert read == []
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "already-a-folder",
        "notes.txt",
        "scenes",
    ]
    assert not (root / ".coperceive-index").exists()


def test_a_write_that_fails_at_the_end_says_what_to_do_and_leaves_no_scratch_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_library(tmp_path / "scenes")
    target = tmp_path / "out" / "scenes.json"

    def refuse(source: object, destination: object) -> None:
        raise OSError(30, "Read-only file system", str(destination))

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", refuse)
        with pytest.raises(SceneIndexError, match="cannot be written .*Read-only file system"):
            build_index(root, target)
    assert list(target.parent.iterdir()) == []
    assert build_index(root, target).written is True
    # Nothing to change: the file is not written, and not probed either.
    monkeypatch.setattr(os, "replace", refuse)
    monkeypatch.setattr(Path, "write_bytes", refuse)
    unchanged = build_index(root, target)
    assert (unchanged.reused, unchanged.written) == (PATHS, False)


LOCKED = "lost+found"


def lock_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    """From now on a folder named ``LOCKED`` cannot be listed or looked into: the listing
    and the file probe raise, as they do for another user's folder. Unlike a chmod this
    holds on every platform and for every account."""
    real_iterdir, real_is_file = Path.iterdir, Path.is_file

    def iterdir(self: Path) -> Iterator[Path]:
        if self.name == LOCKED:
            raise PermissionError(13, "Permission denied", str(self))
        return real_iterdir(self)

    def is_file(self: Path) -> bool:
        if self.parent.name == LOCKED:
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(Path, "is_file", is_file)


def test_a_folder_that_cannot_be_listed_is_skipped_and_the_rest_indexed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_library(tmp_path / "scenes")
    (root / LOCKED).mkdir()  # beside the scenes
    (root / "nested" / LOCKED).mkdir()  # beside a scene one folder down
    lock_folders(monkeypatch)
    assert [path for path, _folder in scene_folders(root)] == list(PATHS)
    report = build_index(root)
    assert (report.indexed, report.failed) == (PATHS, ())
    scenes = load_index(report.index_path)
    assert check_index(root, scenes) == {"changed": [], "new": [], "removed": []}
    message = r"^The folder .* cannot be read \(.*Permission denied.*\)\. Check that you may list"
    with pytest.raises(SceneIndexError, match=message):
        build_index(root / LOCKED)  # the folder asked for is itself the locked one


def test_real_permissions_a_locked_folder_and_a_read_only_target(tmp_path: Path) -> None:
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("folder permissions are not enforced here")
    root = write_library(tmp_path / "scenes")
    locked = [root / "lost+found", root / "nested" / "private"]
    read_only = tmp_path / "read-only"
    for folder in (*locked, read_only):
        folder.mkdir()
    try:
        for folder in locked:
            folder.chmod(0o000)
        read_only.chmod(0o555)
        with pytest.raises(SceneIndexError, match=r"cannot be written \(.*\)\. Pass --index"):
            build_index(root, read_only / "index" / "scenes.json")
        report = build_index(root)
        assert (report.indexed, report.failed) == (PATHS, ())
        unchanged: dict[str, list[str]] = {"changed": [], "new": [], "removed": []}
        assert check_index(root, load_index(report.index_path)) == unchanged
    finally:
        for folder in (*locked, read_only):
            folder.chmod(0o755)


def test_an_index_with_a_number_that_is_not_finite_is_built_again(tmp_path: Path) -> None:
    root = write_library(tmp_path / "scenes")
    index = build_index(root).index_path
    good = index.read_text(encoding="utf-8")
    assert '"duration_s":0.4' in good
    index.write_text(good.replace('"duration_s":0.4', '"duration_s":NaN'), encoding="utf-8")
    with pytest.raises(SceneIndexError, match="not valid .*nan is not a finite number.* --rebuild"):
        load_index(index)
    report = build_index(root)
    assert (report.indexed, report.reused, report.written) == (PATHS, (), True)
    assert index.read_text(encoding="utf-8") == good


def test_which_folders_count_as_scenes(tmp_path: Path) -> None:
    root = tmp_path / "scenes"
    write_scene(sample_scene(), root / "bare")  # the viewer lists it: manifest.json is enough
    write_scene(sample_scene(), root / "set" / "unfinished")  # the library would not list it
    write_fixture_scene(sample_scene(), root / "set" / "done", "generic")
    write_fixture_scene(sample_scene(), root / "set" / "deeper" / "too-deep", "generic")
    assert build_index(root).indexed == ("bare", "set/done")


def test_a_folder_without_scenes_is_an_error_that_says_what_to_pass(tmp_path: Path) -> None:
    with pytest.raises(SceneIndexError, match="is not a folder. Pass the folder"):
        build_index(tmp_path / "missing")
    (tmp_path / "empty" / "deeper" / "still" / "nothing").mkdir(parents=True)
    with pytest.raises(SceneIndexError, match="No scene folders in .* contains manifest.json"):
        build_index(tmp_path / "empty")
    assert not (tmp_path / "empty" / ".coperceive-index").exists()
    with pytest.raises(SceneIndexError, match="There is no scene index at .*scenes index ROOT"):
        load_index(tmp_path / "empty" / "scenes.json")
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(SceneIndexError, match="could not be read .* --rebuild"):
        load_index(tmp_path / "bad.json")


Change = Callable[[Any], object]
BREAKS_THE_SCHEMA: list[tuple[str, Change]] = [
    ("no format", lambda d: d.pop("format")),
    ("another format", lambda d: d.update(format="coperceive-failures")),
    ("version 2", lambda d: d.update(format_version=2)),
    ("unknown top key", lambda d: d.update(created="today")),
    ("scene without facts", lambda d: d["scenes"][0].pop("facts")),
    ("unknown scene key", lambda d: d["scenes"][0].update(size_bytes=1)),
    ("null town", lambda d: d["scenes"][0].update(town=None)),
    ("negative count", lambda d: d["scenes"][0]["facts"].update(boxes=-1)),
    ("class with zero boxes", lambda d: d["scenes"][0]["facts"]["classes"].update(car=0)),
    ("unknown agent type", lambda d: d["scenes"][0]["facts"]["agent_types"].update(drone=1)),
    ("range without median", lambda d: d["scenes"][0]["facts"]["range_m"].pop("median")),
    ("negative distance", lambda d: d["scenes"][0]["facts"]["range_m"].update(min=-1.0)),
    ("time as text", lambda d: d["scenes"][0]["samples"][0].update(time_us="0")),
    ("samples not a list", lambda d: d["scenes"][0].update(samples={})),
]
BREAKS_THE_READER: list[tuple[str, Change]] = [
    ("no format", lambda d: d.pop("format")),
    ("another format", lambda d: d.update(format="coperceive-failures")),
    ("version 2", lambda d: d.update(format_version=2)),
    ("version true", lambda d: d.update(format_version=True)),
    ("no scenes", lambda d: d.pop("scenes")),
    ("scene without path", lambda d: d["scenes"][0].pop("path")),
    ("count as text", lambda d: d["scenes"][0]["facts"].update(agents="3")),
    ("count as true", lambda d: d["scenes"][0]["facts"].update(boxes=True)),
    ("statistic as text", lambda d: d["scenes"][0]["facts"]["range_m"].update(min="0")),
    ("samples as a number", lambda d: d["scenes"][0].update(samples=3)),
    ("facts as a list", lambda d: d["scenes"][0].update(facts=[])),
    ("same path twice", lambda d: d["scenes"].append(d["scenes"][0])),
    ("statistic NaN", lambda d: d["scenes"][0]["facts"]["range_m"].update(min=float("nan"))),
    ("duration infinite", lambda d: d["scenes"][0].update(duration_s=float("inf"))),
    ("count beyond a float", lambda d: d["scenes"][0]["facts"].update(boxes=10**400)),
]


@pytest.fixture(scope="module")
def index_text(tmp_path_factory: pytest.TempPathFactory) -> str:
    root = write_library(tmp_path_factory.mktemp("schema") / "scenes")
    return build_index(root).index_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(("name", "change"), BREAKS_THE_SCHEMA)
def test_the_schema_refuses_a_document_that_breaks_it(
    name: str, change: Change, index_text: str
) -> None:
    document = json.loads(index_text)
    validate_schema(document, SCHEMA)
    change(document)
    with pytest.raises(SchemaError):
        validate_schema(document, SCHEMA)


@pytest.mark.parametrize(("name", "change"), BREAKS_THE_READER)
def test_the_reader_refuses_a_damaged_index_and_says_to_rebuild(
    name: str, change: Change, index_text: str
) -> None:
    document = json.loads(index_text)
    assert len(parse_index(document)) == 3
    change(document)
    with pytest.raises(SceneIndexError, match="The scene index is not valid .* --rebuild"):
        parse_index(document)
    with pytest.raises(SceneIndexError, match="The scene index is not valid .* --rebuild"):
        parse_index([document])
