# SPDX-License-Identifier: Apache-2.0
"""Feature capture: the ``coperceive-features`` format, the parent's store and byte budget,
what the parent refuses from a child, and what a run without the option still writes.

The child in these tests is ``tests/fake_model_plugin/feature_worker.py``: the OpenCOOD
plugin's own capture session over a torch-free stand-in model, so every test here runs
without torch. The hook and reduction tests are in ``tests/test_opencood_features.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from coperceive.cli import main
from coperceive.evaluation.predictions import read_boxes, read_run_meta
from coperceive.model import Scene
from coperceive.models.batch import BatchError, BatchReport, RunOptions, run_batch
from coperceive.models.capture import (
    DEFAULT_MAX_BYTES,
    MAX_INDEX_BYTES,
    FeatureError,
    FeatureStore,
    describe,
    discard_scene,
    parse_frame_index,
    read_planes,
)
from coperceive.models.commands import plan_slurm, prepare_run, run_arguments
from coperceive.models.protocol import (
    AgentRef,
    Configure,
    Configured,
    ProtocolError,
    Result,
    decode,
    encode,
)
from coperceive.models.slurm import SlurmError
from coperceive.models.spec import load_manifest
from coperceive.store import write_scene
from coperceive.viewdata import pose_times

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as PLAIN
from tests.opencood_plugin import load

FEATURES = PLAIN.with_name("feature-model.yaml")
# The run.json entry of a scene that completed without a stored frame; its reason varies.
NO_FEATURES: dict[str, object] = {
    "index": None,
    "index_bytes": 0,
    "index_sha256": None,
    "frames": 0,
    "bytes": 0,
    "status": "partial",
}
CREATED = "2026-10-18T12:00:00Z"
POSE = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "tx": 12.5, "ty": -3.0, "tz": 0.25}
GRID: dict[str, Any] = {
    "frame": "body",
    "agent_id": "a",
    "world_from_body": POSE,
    "corner_xy_m": [-8.0, 3.0],
    "col_edge_xy_m": [16.0, 0.0],
    "row_edge_xy_m": [0.0, -6.0],
    "z_range_m": [-3.0, 1.0],
}
LAYERS = {"class": "PointPillarCoBEVT", "agent_layer": "backbone", "fused_layer": "fusion_net"}
features: Any = load("opencood_features")


def _documents(time_us: int = 100, scene_id: str = "coop") -> tuple[bytes, bytes]:
    """One frame as the plugin writes it: two agents on a 2 x 3 grid and their fused map."""
    first = np.array([[0.0, 51.0, 102.0], [153.0, 204.0, 255.0]])
    index, planes = features.frame_documents(
        scene_id=scene_id,
        time_us=time_us,
        agent_ids=["a", "b"],
        agent_planes=np.array([first, first / 2.0]),
        fused_plane=np.zeros((2, 3)),
        grid=GRID,
        model=LAYERS,
    )
    return cast(bytes, index), cast(bytes, planes)


def _changed(**changes: object) -> bytes:
    document = cast(dict[str, object], json.loads(_documents()[0]))
    document.update(changes)
    return json.dumps(document).encode("utf-8")


# -- the format: writer, reader, quantisation ------------------------------------------------


def test_a_frame_round_trips_from_the_plugin_writer_to_the_parent_reader() -> None:
    index_bytes, planes_bytes = _documents()
    index = parse_frame_index(index_bytes)
    assert (index.scene_id, index.time_us) == ("coop", 100)
    assert index.planes_file == "100.features.bin"
    assert [(p.kind, p.agent_id, p.rows, p.cols) for p in index.planes] == [
        ("agent", "a", 2, 3),
        ("agent", "b", 2, 3),
        ("fused", None, 2, 3),
    ]
    # Scales by hand: the largest value over 255 (255 / 255, 127.5 / 255, and 0 for all zeros).
    assert [p.scale for p in index.planes] == [1.0, 0.5, 0.0]
    assert index.planes_bytes == 18 == len(planes_bytes)
    assert index.planes_sha256 == hashlib.sha256(planes_bytes).hexdigest()
    assert index.grid == GRID and index.model == LAYERS
    planes = read_planes(index, planes_bytes)
    ramp = [[0, 51, 102], [153, 204, 255]]
    assert [plane.tolist() for plane in planes] == [ramp, ramp, [[0, 0, 0], [0, 0, 0]]]
    assert all(plane.dtype == np.uint8 for plane in planes)
    # The file is the planes one after another, row by row, with no header.
    assert planes_bytes == bytes([0, 51, 102, 153, 204, 255] * 2 + [0] * 6)
    # The index is one line of JSON with sorted keys, so the same frame gives the same bytes.
    assert index_bytes.endswith(b"\n") and index_bytes.count(b"\n") == 1
    assert list(json.loads(index_bytes)) == sorted(json.loads(index_bytes))


def test_quantisation_keeps_values_within_half_a_step() -> None:
    quantised, scale, non_finite = features.quantise(np.array([[0.0, 0.5, 1.0]]))
    # 0.5 / (1 / 255) = 127.5, which rounds half to even: 128.
    assert quantised.tolist() == [[0, 128, 255]] and quantised.dtype == np.uint8
    assert scale == 1.0 / 255 and non_finite == 0
    values = np.linspace(0.0, 37.25, 60).reshape(6, 10) ** 2
    quantised, scale, _ = features.quantise(values)
    assert int(quantised.max()) == 255 and int(quantised.min()) == 0
    assert float(np.abs(quantised * scale - values).max()) <= scale / 2 + 1e-12


def test_quantisation_of_values_that_are_not_finite_or_not_positive() -> None:
    odd = np.array([[float("nan"), float("inf"), float("-inf"), 2.0, -1.0]])
    quantised, scale, non_finite = features.quantise(odd)
    assert quantised.tolist() == [[0, 0, 0, 255, 0]]  # not finite: 0 and counted; below 0: 0
    assert scale == 2.0 / 255 and non_finite == 3
    for plane in (np.zeros((2, 2)), -np.ones((2, 2))):
        quantised, scale, non_finite = features.quantise(plane)
        assert quantised.tolist() == [[0, 0], [0, 0]] and scale == 0.0 and non_finite == 0


def _plane(**changes: object) -> dict[str, object]:
    plane: dict[str, object] = {"kind": "agent", "agent_id": "a", "rows": 2, "cols": 3}
    return {**plane, "scale": 1.0, "non_finite": 0, **changes}


FUSED = _plane(kind="fused", agent_id=None)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"not json", "not JSON"),
        (b"[" * 60000, "not JSON"),
        (b"x" * (MAX_INDEX_BYTES + 1), "at most"),
        (_changed(extra=1), "exactly the keys"),
        (_changed(format_version=3), "version 1 or 2, which this coperceive reads"),
        (_changed(format_version=2), "model must be an object"),  # version 2 says its weights
        (_changed(format_version=True), "version 1"),
        (_changed(reduction="max"), "mean_abs"),
        (_changed(dtype="uint16"), "uint8"),
        (_changed(time_us=-1), "time_us"),
        (_changed(planes_bytes=17), "sum of rows x cols"),
        (_changed(planes_sha256="AB" * 32), "planes_sha256"),
        (_changed(planes_file="../100.features.bin"), "planes_file"),
        (_changed(planes=[FUSED]), "2 to"),
        (_changed(planes=[_plane(), _plane(), FUSED]), "each agent once"),
        (_changed(planes=[FUSED, _plane()]), "fused"),
        (_changed(planes=[_plane(rows=0), FUSED]), "rows"),
        (_changed(planes=[_plane(rows=4096, cols=4096), FUSED]), "cells"),
        (_changed(planes=[_plane(scale=-1.0), FUSED]), "negative"),
        (_changed(planes=[_plane(scale=float("nan")), FUSED]), "finite"),
        (_changed(planes=[_plane(non_finite=7), FUSED]), "non_finite"),
        (_changed(planes=[_plane(agent_id=""), FUSED]), "agent_id"),
        (_changed(grid={**GRID, "frame": "world"}), "body"),
        (_changed(grid={**GRID, "corner_xy_m": [1.0]}), "corner_xy_m"),
        (_changed(grid={**GRID, "world_from_body": {**POSE, "extra": 0.0}}), "world_from_body"),
        (_changed(model={"class": "X"}), "model"),
        # An integer of 401 digits is valid JSON and too large for a float.
        (_changed(planes=[_plane(scale=10**400), FUSED]), "scale must be a finite number"),
        (_changed(grid={**GRID, "world_from_body": {**POSE, "tx": 10**400}}), "tx must be a"),
        (_changed(grid={**GRID, "corner_xy_m": [-(10**400), 3.0]}), "must be a finite number"),
        # A grid a viewer could not draw.
        (_changed(grid={**GRID, "world_from_body": {**POSE, "qw": 1.00001}}), "unit quaternion"),
        (_changed(grid={**GRID, "world_from_body": {**POSE, "qw": 0.0}}), "unit quaternion"),
        (_changed(grid={**GRID, "col_edge_xy_m": [0.0, 0.0]}), "span a rectangle"),
        (_changed(grid={**GRID, "row_edge_xy_m": [-32.0, 0.0]}), "span a rectangle"),
        (_changed(grid={**GRID, "z_range_m": [1.0, -3.0]}), "z_min not above z_max"),
        (_changed(grid={**GRID, "agent_id": "c"}), "agent of one of the planes"),
    ],
)
def test_the_reader_refuses_an_index_that_does_not_follow_the_format(
    data: bytes, message: str
) -> None:
    with pytest.raises(FeatureError, match=message):
        parse_frame_index(data)


def test_the_reader_takes_a_grid_at_the_edge_of_what_it_checks() -> None:
    # A quaternion within the tolerance of the box checks (1e-6), a flat z range, and a
    # rectangle whose edges are not along the axes.
    within = {**POSE, "qw": 1.0 + 5e-7}
    turned = {"col_edge_xy_m": [3.0, 4.0], "row_edge_xy_m": [4.0, -3.0], "z_range_m": [0.5, 0.5]}
    index = parse_frame_index(_changed(grid={**GRID, **turned, "world_from_body": within}))
    assert index.grid["world_from_body"] == within and index.grid["z_range_m"] == [0.5, 0.5]


def test_the_reader_refuses_planes_of_another_size_or_content() -> None:
    index_bytes, planes_bytes = _documents()
    index = parse_frame_index(index_bytes)
    with pytest.raises(FeatureError, match="17 bytes"):
        read_planes(index, planes_bytes[:-1])
    with pytest.raises(FeatureError, match="planes_sha256"):
        read_planes(index, bytes(18))


# -- the parent's store, with the capturing child --------------------------------------------


def _env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp")}


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path, Scene]:
    scene = replace(cooperative_scene(), scene_id="coop")
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / "coop")
    return scenes, tmp_path / "predictions", scene


def _run(
    roots: tuple[Path, Path, Scene], run_id: str = "r1", manifest: Path = FEATURES, **kwargs: Any
) -> BatchReport:
    scenes, out, _ = roots
    return run_batch(
        load_manifest(manifest),
        scenes,
        out,
        run_id,
        RunOptions(**kwargs),
        created_utc=CREATED,
        parent_env=_env(),
    )


def _provenance(out: Path, run_id: str = "r1") -> dict[str, Any]:
    provenance = read_run_meta(out, run_id).provenance
    assert provenance is not None
    return dict(provenance)


def _block(out: Path, run_id: str = "r1") -> dict[str, Any]:
    return cast(dict[str, Any], _provenance(out, run_id)["feature_capture"])


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files(directory: Path) -> list[str]:
    return sorted(str(p.relative_to(directory)) for p in directory.rglob("*") if not p.is_dir())


def test_capture_stores_each_frame_beside_the_boxes_and_lists_it_in_run_json(
    roots: tuple[Path, Path, Scene],
) -> None:
    _, out, scene = roots
    report = _run(roots, capture_features=True)
    assert report.status == "complete" and report.exit_code == 0
    times = pose_times(scene)
    folder = out / "r1" / "coop" / "features"
    expected = [f"{t}.features.{kind}" for t in times for kind in ("bin", "json")]
    assert sorted(p.name for p in folder.iterdir()) == sorted([*expected, "index.json"])

    stored_bytes = 0
    for time_us in times:
        index = parse_frame_index((folder / f"{time_us}.features.json").read_bytes())
        planes = read_planes(index, (folder / index.planes_file).read_bytes())
        present = [a.agent_id for a in scene.agents if time_us in scene.pose_times(a.agent_id)]
        assert [p.agent_id for p in index.planes] == [*present, None]
        assert (index.scene_id, index.time_us) == ("coop", time_us)
        assert all(plane.shape == (3, 4) for plane in planes)
        assert index.grid["agent_id"] == present[0]
        both = [folder / f"{time_us}.features.json", folder / index.planes_file]
        stored_bytes += sum(path.stat().st_size for path in both)

    block = _block(out)
    assert block["format"] == "coperceive-features" and block["format_version"] == 1
    assert block["status"] == "complete" and block["reason"] is None
    assert block["max_bytes"] == DEFAULT_MAX_BYTES == 268435456
    assert block["frames"] == len(times) and block["bytes"] == stored_bytes
    entry = block["scenes"]["coop"]
    scene_index = folder / "index.json"
    assert entry == {
        "index": "coop/features/index.json",
        "index_bytes": scene_index.stat().st_size,
        "index_sha256": _sha256(scene_index),
        "frames": len(times),
        "bytes": stored_bytes,
        "status": "complete",
        "reason": None,
    }
    listing = cast(dict[str, Any], json.loads(scene_index.read_text(encoding="utf-8")))
    assert listing["format"] == "coperceive-feature-index" and listing["format_version"] == 1
    assert [frame["time_us"] for frame in listing["frames"]] == list(times)
    for frame in listing["frames"]:
        assert frame["index_sha256"] == _sha256(folder / frame["index"])
        assert frame["planes_sha256"] == _sha256(folder / frame["planes"])
        sizes = (folder / frame["index"]).stat().st_size + (folder / frame["planes"]).stat().st_size
        assert frame["bytes"] == sizes

    # The child's copies are gone, so the result cache holds boxes and no feature file.
    assert not (out / ".work" / "r1" / "artifacts").exists()
    cached = [path for path in (out / "r1" / "cache").rglob("*") if path.is_file()]
    assert [path.name for path in cached] == ["result.json"]
    assert ".features." not in cached[0].read_text(encoding="utf-8")
    assert report.features == f"feature capture complete: {len(times)} frames, {stored_bytes} bytes"
    assert len(read_boxes(out, "r1", "coop")) == len(times)


def test_the_boxes_are_the_same_with_and_without_capture(roots: tuple[Path, Path, Scene]) -> None:
    _, out, _ = roots
    _run(roots, run_id="plain")
    _run(roots, run_id="captured", capture_features=True)
    plain = read_boxes(out, "plain", "coop")
    assert plain == read_boxes(out, "captured", "coop") and len(plain) > 0


def _frame_sizes(out: Path, run_id: str, scene_id: str = "coop") -> list[int]:
    path = out / run_id / scene_id / "features" / "index.json"
    listing = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    return [int(frame["bytes"]) for frame in listing["frames"]]


@pytest.mark.parametrize("misbehave", ["", "overspend"])
def test_the_budget_stops_capture_at_a_frame_boundary_and_the_run_goes_on(
    roots: tuple[Path, Path, Scene], misbehave: str
) -> None:
    """The child stops by itself; a child that ignores the budget is stopped by the parent."""
    _, out, scene = roots
    _run(roots, run_id="all", capture_features=True)
    sizes = _frame_sizes(out, "all")
    budget = sizes[0] + sizes[1] + sizes[2] - 1  # the third frame does not fit by one byte
    report = _run(
        roots, capture_features=True, capture_max_bytes=budget, options={"misbehave": misbehave}
    )
    times = pose_times(scene)
    assert report.status == "complete" and report.exit_code == 0
    assert len(read_boxes(out, "r1", "coop")) == len(times)  # every frame still has its boxes
    folder = out / "r1" / "coop" / "features"
    kept = [f"{t}.features.{kind}" for t in times[:2] for kind in ("bin", "json")]
    assert sorted(p.name for p in folder.iterdir()) == sorted([*kept, "index.json"])
    block = _block(out)
    assert block["status"] == "partial" and block["max_bytes"] == budget
    assert str(block["reason"]).startswith("byte budget reached: ")
    assert block["frames"] == 2 and block["bytes"] == sizes[0] + sizes[1] <= budget
    entry = block["scenes"]["coop"]  # the scene says the same: it has not all of its frames
    assert (entry["status"], entry["reason"], entry["frames"]) == ("partial", block["reason"], 2)
    assert report.features is not None
    assert report.features.startswith("feature capture partial: 2 frames, ")
    # What the user can do: a larger budget alone would skip the scene, which is complete now.
    advice = " To keep more, raise --capture-max-bytes and run the scenes again with --force."
    assert report.features.endswith(advice)
    assert not (out / ".work" / "r1" / "artifacts").exists()


def test_a_budget_below_the_first_frame_stores_nothing(roots: tuple[Path, Path, Scene]) -> None:
    _, out, _ = roots
    report = _run(roots, capture_features=True, capture_max_bytes=10)
    assert report.status == "complete"
    assert not (out / "r1" / "coop" / "features").exists()
    block = _block(out)
    assert block["status"] == "partial" and block["frames"] == 0 and block["bytes"] == 0
    assert str(block["reason"]).startswith("byte budget reached: ")
    assert block["scenes"] == {"coop": {**NO_FEATURES, "reason": block["reason"]}}
    # The same command again runs nothing: run.json still says partial, and why.
    again = _run(roots, capture_features=True, capture_max_bytes=10)
    assert again.skipped == ("coop",) and _block(out) == block
    assert again.features is not None and again.features.startswith("feature capture partial: ")


def _two_scenes(tmp_path: Path) -> tuple[Path, Path, Scene]:
    scenes, out = tmp_path / "scenes", tmp_path / "predictions"
    for scene_id in ("a", "b"):
        write_scene(replace(cooperative_scene(), scene_id=scene_id), scenes / scene_id)
    return scenes, out, cooperative_scene()


def test_the_budget_is_one_for_the_run_across_scenes(tmp_path: Path) -> None:
    roots = _two_scenes(tmp_path)
    _, out, _ = roots
    _run(roots, run_id="all", capture_features=True)
    first, second = _frame_sizes(out, "all", "a"), _frame_sizes(out, "all", "b")
    _run(roots, capture_features=True, capture_max_bytes=sum(first) + second[0])
    block = _block(out)
    assert block["status"] == "partial"
    assert {key: entry["frames"] for key, entry in block["scenes"].items()} == {
        "a": len(first),
        "b": 1,
    }
    assert block["bytes"] == sum(first) + second[0]


def test_the_budget_and_the_listing_cover_scenes_of_earlier_invocations(tmp_path: Path) -> None:
    roots = _two_scenes(tmp_path)
    _, out, _ = roots
    _run(roots, run_id="all", capture_features=True)
    first, second = _frame_sizes(out, "all", "a"), _frame_sizes(out, "all", "b")
    budget = sum(first) + second[0]  # what scene a stores, and one frame more

    _run(roots, capture_features=True, capture_max_bytes=budget, scene_ids=("a",))
    alone = _block(out)
    assert alone["status"] == "complete" and list(alone["scenes"]) == ["a"]
    assert alone["bytes"] == sum(first)

    # A second invocation that selects only the other scene, and fails in it: scene a stays
    # listed as it was.
    failing = {"misbehave": "fail"}
    failed = _run(roots, capture_features=True, scene_ids=("b",), options=failing, force=True)
    assert failed.failed == ("b",)
    block = _block(out)
    assert block["scenes"] == alone["scenes"] and block["bytes"] == alone["bytes"]
    assert block["status"] == "complete" and not (out / "r1" / "b").exists()

    # A third one that completes it: the budget left is the run's, not a fresh one.
    again: dict[str, Any] = {"capture_max_bytes": budget, "scene_ids": ("b",), "force": True}
    report = _run(roots, capture_features=True, **again)
    assert report.completed == ("b",)
    block = _block(out)
    assert block["scenes"]["a"] == alone["scenes"]["a"]
    assert {key: entry["frames"] for key, entry in block["scenes"].items()} == {
        "a": len(first),
        "b": 1,
    }
    assert block["bytes"] == sum(first) + second[0] <= block["max_bytes"] == budget
    assert block["status"] == "partial"
    assert str(block["reason"]).startswith("byte budget reached: ")
    assert _frame_sizes(out, "r1", "a") == first and _frame_sizes(out, "r1", "b") == second[:1]
    stored = sum(path.stat().st_size for path in (out / "r1").glob("*/features/*.features.*"))
    assert stored == block["bytes"]  # what is on disk for the whole run is within the budget


def test_stored_features_stay_listed_when_another_scene_runs_without_the_option(
    tmp_path: Path,
) -> None:
    roots = _two_scenes(tmp_path)
    _, out, _ = roots
    _run(roots, capture_features=True, scene_ids=("a",))
    first = _block(out)
    report = _run(roots, scene_ids=("b",))
    assert report.completed == ("b",) and report.features is None
    assert _block(out) == first and list(first["scenes"]) == ["a"]
    assert (out / "r1" / "a" / "features" / "index.json").is_file()
    assert _files(out / "r1" / "b") == ["boxes.parquet"]  # not asked for: no entry, no folder


def test_a_partial_capture_stays_partial_when_the_command_is_run_again(
    roots: tuple[Path, Path, Scene],
) -> None:
    _, out, _ = roots
    _run(roots, run_id="all", capture_features=True)
    sizes = _frame_sizes(out, "all")
    budget = sizes[0] + sizes[1]
    _run(roots, capture_features=True, capture_max_bytes=budget)
    first = _block(out)
    assert first["status"] == "partial" and first["frames"] == 2
    assert str(first["reason"]).startswith("byte budget reached: ")

    again = _run(roots, capture_features=True, capture_max_bytes=budget)
    assert again.skipped == ("coop",) and again.completed == ()
    assert _block(out) == first  # not "complete": the kept scene holds two of its frames
    assert again.features is not None
    assert again.features.startswith("feature capture partial: 2 frames, ")


def test_a_later_whole_scene_does_not_hide_an_earlier_partial_one(tmp_path: Path) -> None:
    roots = _two_scenes(tmp_path)
    _, out, _ = roots
    _run(roots, run_id="all", capture_features=True)
    first, second = _frame_sizes(out, "all", "a"), _frame_sizes(out, "all", "b")

    _run(roots, capture_features=True, capture_max_bytes=first[0], scene_ids=("a",))
    reason = _block(out)["reason"]
    assert str(reason).startswith("byte budget reached: ")
    _run(roots, capture_features=True, scene_ids=("b",))  # the default budget: all of scene b
    block = _block(out)
    assert block["status"] == "partial" and block["reason"] == reason  # the first reason stays
    states = {key: (e["status"], e["reason"], e["frames"]) for key, e in block["scenes"].items()}
    assert states == {"a": ("partial", reason, 1), "b": ("complete", None, len(second))}

    # Written again with room for all of it, scene a is complete, and so is the run.
    _run(roots, capture_features=True, scene_ids=("a",), force=True)
    block = _block(out)
    assert block["status"] == "complete" and block["reason"] is None
    assert block["scenes"]["a"]["frames"] == len(first)
    assert block["bytes"] == sum(first) + sum(second)


def test_a_plugin_without_capture_is_reported_and_the_run_completes(
    roots: tuple[Path, Path, Scene],
) -> None:
    _, out, scene = roots
    report = _run(roots, manifest=PLAIN, capture_features=True)
    assert report.status == "complete"
    assert len(read_boxes(out, "r1", "coop")) >= len(pose_times(scene))
    block = _block(out)
    reason = "the plugin does not support feature capture"
    assert block["status"] == "unavailable" and block["reason"] == reason
    assert block["scenes"] == {"coop": {**NO_FEATURES, "status": "unavailable", "reason": reason}}
    assert report.features == f"feature capture not available for this model: {reason}"
    assert not (out / "r1" / "coop" / "features").exists()
    again = _run(roots, manifest=PLAIN, capture_features=True)  # nothing runs: still the same
    assert again.skipped == ("coop",) and _block(out) == block
    assert again.features == report.features


def test_a_model_that_declares_an_artefact_named_features_is_refused(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    """``artifacts/<model>/features`` is the folder capture uses in the work directory."""
    _, out, _ = roots
    text = FEATURES.read_text(encoding="utf-8")
    assert "      categories: [car]\n" in text
    declared = text.replace("[car]\n", "[car]\n      artifacts: [features]\n")
    manifest = tmp_path / "plugin" / "model.yaml"
    manifest.parent.mkdir()
    manifest.write_text(declared, encoding="utf-8")
    with pytest.raises(BatchError, match="declares an artefact named 'features'"):
        _run(roots, manifest=manifest, capture_features=True)
    assert not out.exists()


def test_a_scene_that_fails_keeps_no_features(roots: tuple[Path, Path, Scene]) -> None:
    _, out, _ = roots
    report = _run(roots, capture_features=True, options={"misbehave": "fail"})
    assert report.status == "partial" and report.failed == ("coop",)
    assert not (out / "r1" / "coop").exists()
    block = _block(out)
    assert block["scenes"] == {} and block["bytes"] == 0
    assert not (out / ".work" / "r1" / "artifacts").exists()


# -- a run without the option ----------------------------------------------------------------

AGENTS = (AgentRef("vehicle", "vehicle"),)
PLAIN_CONFIGURE = Configure(
    model="m",
    scene_id="coop",
    agents=AGENTS,
    source="single",
    options={"k": 1},
    work_dir="/w",
    scene_dir="/s",
    raw_root=None,
    artifacts={},
    device="cpu",
    sensors=(),
    samples=(0, 100),
)
CONFIGURE_KEYS = [
    "type",
    "protocol",
    "model",
    "scene_id",
    "agents",
    "source",
    "options",
    "work_dir",
    "scene_dir",
    "device",
    "sensors",
    "samples",
]
PROVENANCE_KEYS = [
    "checkpoint",
    "plugin",
    "plugin_version",
    "model",
    "manifest_sha256",
    "environment",
    "git_commit",
    "coperceive_version",
    "coperceive_commit",
    "coperceive_changed",
    "host",
    "gpu",
    "started_utc",
    "ended_utc",
    "status",
    "completed_scenes",
    "reason",
    "options",
    "cache_hits",
    "frames_run",
    "boxes_written",
    "timings",
    "dependencies",
    "slurm_job_id",
    "agents",
    "source",
]


def test_messages_without_capture_are_the_lines_they_were() -> None:
    assert encode(PLAIN_CONFIGURE) == (
        b'{"type":"configure","protocol":1,"model":"m","scene_id":"coop",'
        b'"agents":[{"agent_id":"vehicle","agent_type":"vehicle"}],"source":"single",'
        b'"options":{"k":1},"work_dir":"/w","scene_dir":"/s","device":"cpu","sensors":[],'
        b'"samples":[0,100]}\n'
    )
    assert encode(Configured(scene_id="coop")) == (
        b'{"type":"configured","protocol":1,"scene_id":"coop"}\n'
    )
    assert encode(Result(id=3, boxes=(), artifacts=("marker",))) == (
        b'{"type":"result","protocol":1,"id":3,"boxes":[],"artifacts":["marker"]}\n'
    )
    # A message without the key decodes to "no capture", so an old cache line still reads.
    for message in (PLAIN_CONFIGURE, Configured(scene_id="coop"), Result(3, (), ())):
        assert cast(Any, decode(encode(message))).capture is None


def test_messages_carry_capture_only_when_it_is_set() -> None:
    request = {"features": {"max_bytes": 1000}}
    asked = replace(PLAIN_CONFIGURE, capture=request)
    assert b',"capture":{"features":{"max_bytes":1000}}}\n' in encode(asked)
    assert decode(encode(asked)) == asked
    state = {"features": {"state": "budget", "reason": "full"}}
    for message in (Configured(scene_id="coop", capture=state), Result(3, (), (), capture=state)):
        assert decode(encode(message)) == message
    with pytest.raises(ProtocolError, match="capture: expected an object"):
        decode(b'{"type":"configured","protocol":1,"scene_id":"coop","capture":"yes"}\n')


@pytest.mark.parametrize("manifest", [PLAIN, FEATURES])
def test_a_run_without_the_option_writes_what_it_wrote_before(
    roots: tuple[Path, Path, Scene], manifest: Path
) -> None:
    _, out, _ = roots
    report = _run(roots, manifest=manifest)
    assert report.features is None
    assert list(_provenance(out)) == PROVENANCE_KEYS  # no feature_capture key, same order
    assert _files(out / "r1" / "coop") == ["boxes.parquet"]
    assert not (out / ".work" / "r1" / "artifacts").exists()
    log = (out / ".work" / "r1" / "parent.log").read_text(encoding="utf-8")
    assert '"capture"' not in log and ".features." not in log
    sent = [json.loads(line[2:]) for line in log.splitlines() if line.startswith('> {"type":"conf')]
    assert [list(message) for message in sent] == [CONFIGURE_KEYS]
    if manifest == FEATURES:  # the capturing child itself adds nothing unless asked
        answers = [json.loads(line[2:]) for line in log.splitlines() if line.startswith("< ")]
        results = [answer for answer in answers if answer["type"] == "result"]
        assert results and all(sorted(r) == ["boxes", "id", "protocol", "type"] for r in results)
        configured = [answer for answer in answers if answer["type"] == "configured"]
        assert [sorted(c) for c in configured] == [["protocol", "scene_id", "type"]]


def test_stored_features_stay_listed_until_their_scene_is_written_again(
    roots: tuple[Path, Path, Scene],
) -> None:
    _, out, _ = roots
    _run(roots, capture_features=True)
    first = _block(out)
    folder = out / "r1" / "coop" / "features"

    again = _run(roots)  # the scene is complete: skipped, with or without the option
    assert again.skipped == ("coop",) and again.features is None
    assert _block(out) == first and folder.is_dir()

    (folder / "index.json").write_text("{}", encoding="utf-8")  # no longer the recorded file
    _run(roots)
    assert "feature_capture" not in _provenance(out)

    _run(roots, force=True)  # written again without the option: its old features go
    assert not folder.exists() and "feature_capture" not in _provenance(out)
    assert _files(out / "r1" / "coop") == ["boxes.parquet"]


# -- what the parent refuses from a child ----------------------------------------------------


def _store(tmp_path: Path, max_bytes: int = 1_000_000) -> tuple[FeatureStore, Path, Path]:
    """A store with scene ``coop`` open; its run folder; the folder the child writes into."""
    run_dir, work = tmp_path / "predictions" / "r1", tmp_path / "work"
    store = FeatureStore(run_dir, work, "m", requested=True, max_bytes=max_bytes, stored=None)
    store.begin_scene("coop")
    return store, run_dir, work / "artifacts" / "m" / "features" / "coop"


def _child_writes(folder: Path, time_us: int = 100) -> list[str]:
    index, planes = _documents(time_us)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{time_us}.features.bin").write_bytes(planes)
    (folder / f"{time_us}.features.json").write_bytes(index)
    return [f"{time_us}.features.bin", f"{time_us}.features.json"]


def _nothing_stored(store: FeatureStore, run_dir: Path, reason: str) -> None:
    assert store.status == "partial" and reason in str(store.reason)
    assert store.request() is None  # capture has ended for the rest of the run
    assert not run_dir.exists() or _files(run_dir) == []


def test_the_store_takes_a_frame_named_for_its_own_time(tmp_path: Path) -> None:
    store, run_dir, folder = _store(tmp_path)
    names = _child_writes(folder)
    store.accept(100, ["marker", *names])  # other artefact names are not feature files
    assert store.status == "complete"
    assert _files(run_dir) == ["coop/features/100.features.bin", "coop/features/100.features.json"]
    assert (run_dir / "coop" / "features" / names[0]).read_bytes() == _documents()[1]
    store.finish_scene()
    assert not (tmp_path / "work" / "artifacts").exists()  # the child's copies are removed
    block = store.provenance()
    assert block is not None and block["frames"] == 1


@pytest.mark.parametrize(
    "names",
    [
        ["../100.features.bin", "../100.features.json"],
        ["../../../../outside.features.json"],
        ["sub/100.features.bin", "sub/100.features.json"],
        ["coop\\100.features.bin", "100.features.json"],
        ["200.features.bin", "200.features.json"],
        ["100.features.bin"],
        ["100.features.bin", "100.features.json", "100.features.json"],
        ["x/" * (1 << 19) + "100.features.json"],  # one name of a mebibyte
        [f"{number}.features.bin" for number in range(10_000)],
    ],
)
def test_the_store_refuses_any_other_feature_file_name(tmp_path: Path, names: list[str]) -> None:
    store, run_dir, folder = _store(tmp_path)
    _child_writes(folder)
    _child_writes(folder, 200)
    outside = tmp_path / "outside.features.json"
    outside.write_bytes(_documents()[0])
    store.accept(100, names)
    _nothing_stored(store, run_dir, f"reported {len(names)} feature file name(s) that are not")
    _names_no_name(store, tmp_path)
    assert outside.read_bytes() == _documents()[0]


def _names_no_name(store: FeatureStore, tmp_path: Path) -> None:
    """The reason goes into run.json: it is short and quotes nothing the child reported."""
    reason = str(store.reason)
    assert len(reason) < 120
    assert str(tmp_path) not in reason and "features." not in reason
    assert not any(mark in reason for mark in ("/", "\\", ".."))


def test_the_store_refuses_an_absolute_name(tmp_path: Path) -> None:
    store, run_dir, folder = _store(tmp_path)
    names = _child_writes(folder)
    store.accept(100, [str(folder / name) for name in names])
    _nothing_stored(store, run_dir, "reported 2 feature file name(s) that are not")
    _names_no_name(store, tmp_path)


@pytest.mark.parametrize("which", [0, 1])
def test_the_store_refuses_a_file_that_is_a_link(tmp_path: Path, which: int) -> None:
    store, run_dir, folder = _store(tmp_path)
    names = _child_writes(folder)
    target = tmp_path / "elsewhere.bin"
    target.write_bytes((folder / names[which]).read_bytes())
    (folder / names[which]).unlink()
    (folder / names[which]).symlink_to(target)
    store.accept(100, names)
    _nothing_stored(store, run_dir, "is a link")


@pytest.mark.parametrize("which", [0, 1])
def test_the_store_refuses_a_pipe_without_waiting_on_it(tmp_path: Path, which: int) -> None:
    store, run_dir, folder = _store(tmp_path)
    names = _child_writes(folder)
    (folder / names[which]).unlink()
    os.mkfifo(folder / names[which])
    store.accept(100, names)  # returns: a pipe is refused before anything is opened
    _nothing_stored(store, run_dir, f"{names[which]} is not a regular file")
    store.abandon_scene()
    assert not (tmp_path / "work" / "artifacts").exists()  # and it is removed with the rest


def test_the_store_refuses_numbers_too_large_for_a_float(tmp_path: Path) -> None:
    changes: dict[str, dict[str, object]] = {
        "scale": {"planes": [_plane(scale=10**400), FUSED]},
        "pose": {"grid": {**GRID, "world_from_body": {**POSE, "qw": 10**400}}},
    }
    for case, change in changes.items():
        store, run_dir, folder = _store(tmp_path / case)
        names = _child_writes(folder)
        (folder / names[1]).write_bytes(_changed(**change))
        store.accept(100, names)
        _nothing_stored(store, run_dir, "must be a finite number")


def test_the_store_refuses_a_folder_that_is_a_link_to_itself(tmp_path: Path) -> None:
    store, run_dir, folder = _store(tmp_path)
    folder.parent.mkdir(parents=True)
    folder.symlink_to(folder, target_is_directory=True)
    store.accept(100, ["100.features.bin", "100.features.json"])
    _nothing_stored(store, run_dir, "were refused")
    assert str(tmp_path) not in str(store.reason)
    store.abandon_scene()
    assert not (tmp_path / "work" / "artifacts").exists()  # the link is removed, not followed


def test_the_store_refuses_a_folder_reached_through_a_link(tmp_path: Path) -> None:
    store, run_dir, folder = _store(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    names = _child_writes(elsewhere)
    folder.parent.mkdir(parents=True)
    folder.symlink_to(elsewhere, target_is_directory=True)
    store.accept(100, names)
    _nothing_stored(store, run_dir, "reached through a link")
    store.abandon_scene()
    assert sorted(p.name for p in elsewhere.iterdir()) == sorted(names)  # the target is untouched


def test_the_store_refuses_what_is_not_a_frame_of_the_format(tmp_path: Path) -> None:
    for case in ("directory", "huge", "content", "time", "missing"):
        store, run_dir, folder = _store(tmp_path / case)
        names = _child_writes(folder)
        if case == "directory":
            (folder / names[0]).unlink()
            (folder / names[0]).mkdir()
        elif case == "huge":
            (folder / names[1]).write_bytes(b" " * (MAX_INDEX_BYTES + 1))
        elif case == "content":
            (folder / names[0]).write_bytes(bytes(18))
        elif case == "time":
            (folder / names[1]).write_bytes(_documents(300)[0])
        else:
            (folder / names[0]).unlink()
        store.accept(100, names)
        _nothing_stored(store, run_dir, "were refused")
        assert str(tmp_path) not in str(store.reason)  # the reason names no folder of this machine


def test_the_store_does_not_write_through_a_link_in_the_run_folder(tmp_path: Path) -> None:
    store, run_dir, folder = _store(tmp_path)
    names = _child_writes(folder)
    outside = tmp_path / "outside"
    outside.mkdir()
    (run_dir / "coop").mkdir(parents=True)
    (run_dir / "coop" / "features").symlink_to(outside, target_is_directory=True)
    store.accept(100, names)
    assert store.status == "partial" and "were refused" in str(store.reason)
    assert list(outside.iterdir()) == []


def test_discarding_a_scene_removes_its_features_and_never_a_link_target(tmp_path: Path) -> None:
    run_dir, outside = tmp_path / "r1", tmp_path / "outside"
    (run_dir / "a" / "features").mkdir(parents=True)
    (run_dir / "a" / "features" / "1.features.bin").write_bytes(b"x")
    (run_dir / "a" / "boxes.parquet").write_bytes(b"kept")
    discard_scene(run_dir, "a")
    assert _files(run_dir) == ["a/boxes.parquet"]
    outside.mkdir()
    (outside / "keep.txt").write_text("kept", encoding="utf-8")
    (run_dir / "a" / "features").symlink_to(outside, target_is_directory=True)
    discard_scene(run_dir, "a")
    assert not (run_dir / "a" / "features").exists() and (outside / "keep.txt").is_file()
    discard_scene(run_dir, "never-written")  # nothing to do is not an error


def test_discarding_a_scene_never_removes_through_a_scene_folder_that_is_a_link(
    tmp_path: Path,
) -> None:
    run_dir, outside = tmp_path / "r1", tmp_path / "outside"
    (outside / "features").mkdir(parents=True)
    (outside / "features" / "keep.bin").write_bytes(b"kept")
    (run_dir / "b" / "features").mkdir(parents=True)
    (run_dir / "b" / "features" / "1.features.bin").write_bytes(b"scene b")
    (run_dir / "a").symlink_to(outside, target_is_directory=True)
    (run_dir / "c").symlink_to(run_dir / "b", target_is_directory=True)
    discard_scene(run_dir, "a")  # the link leads outside the run folder
    discard_scene(run_dir, "c")  # the link leads to another scene's folder
    assert (outside / "features" / "keep.bin").read_bytes() == b"kept"
    assert (run_dir / "b" / "features" / "1.features.bin").read_bytes() == b"scene b"
    assert (run_dir / "a").is_symlink() and (run_dir / "c").is_symlink()


def test_the_store_does_not_write_through_a_scene_folder_that_is_a_link(tmp_path: Path) -> None:
    store, run_dir, folder = _store(tmp_path)
    names = _child_writes(folder)
    (run_dir / "other").mkdir(parents=True)
    (run_dir / "coop").symlink_to(run_dir / "other", target_is_directory=True)
    store.accept(100, names)
    assert store.status == "partial" and "is a link" in str(store.reason)
    assert list((run_dir / "other").iterdir()) == []


@pytest.mark.parametrize(
    ("misbehave", "reason"),
    [
        ("escape", "reported 2 feature file name(s)"),
        ("link", "is a link"),
        ("pipe", "is not a regular file"),
        ("number", "must be a finite number"),
        ("loop", "were refused"),
    ],
)
def test_a_child_cannot_make_the_parent_write_or_read_outside(
    roots: tuple[Path, Path, Scene], misbehave: str, reason: str
) -> None:
    scenes, out, scene = roots
    before = _files(scenes)
    report = _run(roots, capture_features=True, options={"misbehave": misbehave})
    assert report.status == "complete" and report.exit_code == 0  # the run itself completes
    assert len(read_boxes(out, "r1", "coop")) == len(pose_times(scene))
    block = _block(out)
    assert block["status"] == "partial" and reason in block["reason"]
    assert block["scenes"] == {"coop": {**NO_FEATURES, "reason": block["reason"]}}
    assert len(block["reason"]) < 200 and str(out.parent) not in block["reason"]
    # Only the run's own files exist under the predictions root; the scenes are untouched.
    assert _files(out / "r1" / "coop") == ["boxes.parquet"]
    assert _files(scenes) == before
    strays = [name for name in _files(out) if "features" in name and not name.startswith(".work")]
    assert strays == []


# -- the command -----------------------------------------------------------------------------


def _command(roots: tuple[Path, Path, Scene], *extra: str) -> list[str]:
    scenes, out, _ = roots
    return [
        *("model", "run", "--manifest", str(FEATURES), "--scenes", str(scenes)),
        *("--out", str(out), "--run-id", "r1", *extra),
    ]


def test_the_command_captures_and_says_what_it_kept(
    roots: tuple[Path, Path, Scene], capsys: pytest.CaptureFixture[str]
) -> None:
    _, out, scene = roots
    main(_command(roots, "--capture-features", "--capture-max-bytes", "500000"))
    text = capsys.readouterr().out
    block = _block(out)
    assert block["max_bytes"] == 500000 and block["frames"] == len(pose_times(scene))
    assert f"feature capture complete: {block['frames']} frames, {block['bytes']} bytes" in text


def test_a_run_in_which_no_scene_completed_says_that_no_scene_was_captured(
    roots: tuple[Path, Path, Scene],
) -> None:
    said = "feature capture: no scene was captured, because no scene ran to its end"
    report = _run(roots, capture_features=True, options={"misbehave": "fail"})
    assert report.completed == () and _block(roots[1])["scenes"] == {}
    assert report.features == said
    stopped: dict[str, object] = {"status": "partial", "reason": "capture stopped: why"}
    empty: dict[str, object] = {"scenes": {}, "frames": 0, "bytes": 0}
    assert describe({**stopped, **empty}) == f"{said} (capture stopped: why)"


def test_a_run_that_only_skipped_finished_scenes_says_so_and_not_that_they_failed(
    roots: tuple[Path, Path, Scene],
) -> None:
    _run(roots)  # finished without the option, so without maps
    again = _run(roots, capture_features=True)
    assert again.skipped == ("coop",) and again.failed == ()
    assert _block(roots[1])["scenes"] == {}
    assert again.features == (
        "feature capture: no scene was captured, because every selected scene already had its "
        "boxes; run them again with --force"
    )


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--capture-max-bytes", "100"), "--capture-max-bytes needs --capture-features"),
        (("--capture-features", "--capture-max-bytes", "0"), "bytes above 0"),
    ],
)
def test_the_command_refuses_options_it_cannot_honour(
    roots: tuple[Path, Path, Scene],
    capsys: pytest.CaptureFixture[str],
    extra: tuple[str, ...],
    message: str,
) -> None:
    _, out, _ = roots
    with pytest.raises(SystemExit) as stopped:
        main(_command(roots, *extra))
    assert stopped.value.code == 1
    assert message in capsys.readouterr().err
    assert not out.exists()


def _planned(roots: tuple[Path, Path, Scene], tmp_path: Path, *extra: str) -> str:
    """The job script ``model run --slurm`` writes for ``extra``; nothing is submitted."""
    args = run_arguments(
        _command(roots, *extra, "--slurm", "--slurm-partition", "cpu-a")[2:]
        + ["--slurm-scratch-template", "/scratch/$USER/$SLURM_JOB_ID"]
        + ["--slurm-logs", str(tmp_path / "logs"), "--slurm-results", str(tmp_path / "res")]
    )
    manifest, options = prepare_run(args)
    return plan_slurm(args, manifest, options).plan.script


def test_a_planned_job_passes_feature_capture_to_its_run_line(
    roots: tuple[Path, Path, Scene], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The planner that model run --slurm and the experiment commands share writes it.
    _, out, _ = roots
    plain = _planned(roots, tmp_path)
    assert "--capture-features" not in plain and "--capture-max-bytes" not in plain
    script = _planned(roots, tmp_path, "--capture-features", "--capture-max-bytes", "500000")
    (line,) = [line for line in script.splitlines() if " -m coperceive model run " in line]
    assert line.endswith(" --capture-features --capture-max-bytes 500000"), line
    default = _planned(roots, tmp_path, "--capture-features")
    (line,) = [line for line in default.splitlines() if " -m coperceive model run " in line]
    assert line.endswith(" --capture-features"), line
    # A budget without the option is refused when the job is planned, as model run does.
    with pytest.raises(SlurmError, match="--capture-max-bytes needs --capture-features"):
        _planned(roots, tmp_path, "--capture-max-bytes", "100")
    assert not (out / "r1").exists()  # planning runs nothing
    # An experiment has no capture field, and neither experiment plan nor the two commands
    # that write a job array (an experiment grid, a robustness sweep) has such an option.
    for command in (
        ["experiment", "plan", "experiment.json"],
        ["experiment", "grid", "grid.json"],
        ["robustness", "sweep", "sweep.json", "--scenes", "scenes", "--out", "runs"],
    ):
        with pytest.raises(SystemExit) as stopped:
            main([*command, "--capture-features"])
        assert stopped.value.code == 2
        assert "unrecognized arguments: --capture-features" in capsys.readouterr().err


@pytest.mark.parametrize("captured", [False, True])
def test_a_finished_run_id_is_planned_again_with_and_without_feature_capture(
    roots: tuple[Path, Path, Scene],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    captured: bool,
) -> None:
    """The boxes are the same either way, so capture is no other setting of the run id: the
    planner's check of the finished scenes refuses nothing and warns of nothing."""
    _, out, _ = roots
    _run(roots, capture_features=captured)
    record = (out / "r1" / "run.json").read_bytes()
    for extra in ((), ("--capture-features",)):
        script = _planned(roots, tmp_path, *extra)
        (line,) = [line for line in script.splitlines() if " -m coperceive model run " in line]
        assert line.endswith(" --capture-features") == bool(extra), line
    assert "does not record" not in capsys.readouterr().err
    assert (out / "r1" / "run.json").read_bytes() == record
