# SPDX-License-Identifier: Apache-2.0
"""Batch mode over the cooperative fixture with the fake plugin (ADR 0011 decision 3)."""

from __future__ import annotations

import os
import re
import signal
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pyarrow.parquet as pq
import pytest
import yaml
from coperceive.cli import main
from coperceive.evaluation.config import DEFAULT_CONFIG
from coperceive.evaluation.evaluate import evaluate_run, read_metrics, scene_output_dir
from coperceive.evaluation.predictions import (
    PredictionBox,
    read_boxes,
    read_run_meta,
    write_run,
)
from coperceive.evaluation.report import aggregate, collect
from coperceive.model import AgentType, Scene
from coperceive.models import batch
from coperceive.models.batch import RunOptions, run_batch
from coperceive.models.inputs import build_frame
from coperceive.models.spec import EgoRule, ModelSpecError, load_manifest, select_model
from coperceive.scene_fingerprint import scene_fingerprint
from coperceive.store import write_scene
from coperceive.viewdata import pose_times

from tests.budget_fixture import scene as budget_scene
from tests.cooperative import cooperative_scene
from tests.eval_fixture import get_record
from tests.fake_model_plugin import MANIFEST as FAKE

CREATED = "2026-10-18T12:00:00Z"


def _env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp")}


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path, Scene]:
    scene = replace(cooperative_scene(), scene_id="coop")
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / "coop")
    return scenes, tmp_path / "predictions", scene


def _run(
    roots: tuple[Path, Path, Scene], run_id: str = "r1", **kwargs: object
) -> tuple[Path, Path]:
    scenes, out, _ = roots
    options = RunOptions(**kwargs)  # type: ignore[arg-type]
    report = run_batch(
        load_manifest(FAKE), scenes, out, run_id, options, created_utc=CREATED, parent_env=_env()
    )
    _run.last = report  # type: ignore[attr-defined]
    return scenes, out


def test_batch_writes_a_complete_run(roots: tuple[Path, Path, Scene]) -> None:
    scenes, out, scene = roots
    report = run_batch(
        load_manifest(FAKE), scenes, out, "r1", RunOptions(), created_utc=CREATED, parent_env=_env()
    )
    assert report.status == "complete" and report.reason is None
    assert report.completed == ("coop",) and report.failed == () and report.skipped == ()
    assert report.frames_run == len(pose_times(scene))
    assert report.exit_code == 0
    meta = read_run_meta(out, "r1")
    assert meta.model == "fake default 0.0.1"
    assert meta.notes is not None and meta.notes.startswith("fixture, no licence")
    provenance = meta.provenance
    assert provenance is not None
    assert provenance["plugin"] == "fake" and provenance["status"] == "complete"
    assert re.fullmatch(r"[0-9a-f]{64}", str(provenance["manifest_sha256"]))
    environment = cast(Mapping[str, str], provenance["environment"])
    assert re.fullmatch(r"[0-9a-f]{32}", environment["checkpoint_md5"])
    assert provenance["completed_scenes"] == ["coop"]
    assert provenance["frames_run"] == report.frames_run and provenance["cache_hits"] == 0
    # The job's post-run check reads it: boxes.parquet is required only when boxes were written.
    assert provenance["boxes_written"] == report.boxes
    assert provenance["gpu"] is None
    timings = cast(Mapping[str, float], provenance["timings"])
    assert timings["wall_s"] > 0 and timings["staging_s"] == 0
    assert (out / "r1" / ".." / ".work" / "r1" / "parent.log").resolve().is_file()


def test_a_run_records_the_evaluation_protocol_it_was_made_for(
    roots: tuple[Path, Path, Scene],
) -> None:
    """model run --protocol writes the intended eval protocol into run.json provenance;
    a run that did not choose one records nothing (eval run keeps its own default)."""
    _, out = _run(roots, eval_protocol="legacy")
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None and provenance["eval_protocol"] == "legacy"

    _, out = _run(roots, run_id="r2")
    provenance = read_run_meta(out, "r2").provenance
    assert provenance is not None and "eval_protocol" not in provenance


def test_rows_are_time_major_and_single(roots: tuple[Path, Path, Scene]) -> None:
    _, out = _run(roots)
    _, _, scene = roots
    rows = read_boxes(out, "r1", "coop")
    expected = [
        (time_us, agent.agent_id)
        for time_us in pose_times(scene)
        for agent in scene.agents
        if time_us in scene.pose_times(agent.agent_id)
    ]
    assert [(row.time_us, row.agent_id) for row in rows] == expected
    assert {row.source for row in rows} == {"single"}
    assert {row.category for row in rows} == {"car"}


def test_rerun_skips_a_complete_scene(roots: tuple[Path, Path, Scene]) -> None:
    _run(roots)
    _run(roots)
    report = _run.last  # type: ignore[attr-defined]
    assert report.skipped == ("coop",) and report.completed == ()
    assert report.frames_run == 0 and report.status == "complete"


def test_box_for_an_unrequested_agent_fails_the_scene(roots: tuple[Path, Path, Scene]) -> None:
    _, out = _run(roots, options={"misbehave": "bad-agent"})
    report = _run.last  # type: ignore[attr-defined]
    assert report.failed == ("coop",) and report.completed == ()
    assert not (out / "r1" / "coop" / "boxes.parquet").exists()
    assert report.status == "partial"
    assert report.reason is not None and report.reason.startswith("plugin_error")
    assert report.exit_code == 3
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None and provenance["status"] == "partial"


def test_resume_refuses_a_different_manifest_without_force(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    scenes, out, _ = roots
    manifest = load_manifest(FAKE)
    run_batch(manifest, scenes, out, "r1", RunOptions(), created_utc=CREATED, parent_env=_env())
    payload = cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))
    payload["notes"] = "edited copy: a different manifest digest, the same worker"
    copy = tmp_path / "plugin" / "model.yaml"
    copy.parent.mkdir()
    copy.write_text(yaml.safe_dump(payload), encoding="utf-8")
    (copy.parent / "worker.py").write_bytes((FAKE.parent / "worker.py").read_bytes())
    other = load_manifest(copy)
    with pytest.raises(ModelSpecError, match="manifest_sha256"):
        run_batch(other, scenes, out, "r1", RunOptions(), created_utc=CREATED, parent_env=_env())
    report = run_batch(
        other, scenes, out, "r1", RunOptions(force=True), created_utc=CREATED, parent_env=_env()
    )
    assert report.completed == ("coop",)


def test_run_timeout_marks_partial(roots: tuple[Path, Path, Scene]) -> None:
    _, out = _run(roots, options={"misbehave": "sleep"}, run_timeout_s=0.5)
    report = _run.last  # type: ignore[attr-defined]
    assert report.status == "partial"
    assert report.reason is not None and report.reason.startswith("timeout")
    assert report.exit_code == 4
    assert not (out / "r1" / "coop" / "boxes.parquet").exists()
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None and provenance["status"] == "partial"
    assert str(provenance["reason"]).startswith("timeout")


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The provenance of every ``run.json`` a run writes, in order."""
    seen: list[dict[str, Any]] = []
    original = batch.write_run

    def recording(root: Path, run_id: str, meta: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(dict(meta.provenance))
        return original(root, run_id, meta, *args, **kwargs)

    monkeypatch.setattr(batch, "write_run", recording)
    return seen


def test_run_json_says_partial_until_the_run_has_ended(
    roots: tuple[Path, Path, Scene], writes: list[dict[str, Any]]
) -> None:
    """A process that is killed after its first scene leaves the record of that moment."""
    scenes, _, scene = roots
    write_scene(replace(scene, scene_id="coop2"), scenes / "coop2")
    _run(roots)
    assert [written["status"] for written in writes] == ["partial", "partial", "complete"]
    assert writes[0]["reason"].startswith("cancelled: the run has not ended")
    assert writes[-1]["reason"] is None


def test_a_stop_keeps_the_finished_scenes_and_the_same_run_goes_on(
    roots: tuple[Path, Path, Scene], monkeypatch: pytest.MonkeyPatch
) -> None:
    scenes, out, scene = roots
    write_scene(replace(scene, scene_id="coop2"), scenes / "coop2")
    stops: list[int] = []
    original = batch.write_run

    def stopping(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("scene_ids"):
            stops.append(signal.SIGTERM)  # as noted_stops does, while the scene is written
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(batch, "write_run", stopping)
        report = run_batch(
            load_manifest(FAKE),
            scenes,
            out,
            "r1",
            RunOptions(),
            created_utc=CREATED,
            parent_env=_env(),
            stops=stops,
        )
    assert report.completed == ("coop",) and report.failed == ("coop2",)
    assert (report.status, report.exit_code, report.stopped) == ("partial", 4, True)
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None and provenance["completed_scenes"] == ["coop"]
    assert str(provenance["reason"]).startswith("cancelled: the run was asked to stop")
    _run(roots)
    again = _run.last  # type: ignore[attr-defined]
    assert again.skipped == ("coop",) and again.completed == ("coop2",)


def test_frame_timeout_fails_the_scene_and_the_run_goes_on(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    scenes, out, scene = roots
    write_scene(replace(scene, scene_id="coop2"), scenes / "coop2")
    options = RunOptions(options={"misbehave": "sleep"}, frame_timeout_s=0.5, scene_ids=("coop",))
    report = run_batch(
        load_manifest(FAKE), scenes, out, "r1", options, created_utc=CREATED, parent_env=_env()
    )
    assert report.failed == ("coop",) and report.status == "partial"
    assert report.reason is not None and report.reason.startswith("timeout: frame")
    assert report.exit_code == 4


def test_build_frame_extracts_sweeps(roots: tuple[Path, Path, Scene], tmp_path: Path) -> None:
    scenes, _, scene = roots
    spec = select_model(load_manifest(FAKE), "default")
    frame, files = build_frame(
        scene,
        scenes / "coop",
        spec,
        frame_id=7,
        time_us=100_000,
        agent_ids=("vehicle", "uav", "mast"),
        work_dir=tmp_path / "work",
        media_roots=(),
        raw_root=None,
    )
    assert frame.id == 7 and set(frame.poses) >= {"vehicle"}
    assert len(frame.points) == 1
    sweep = frame.points[0]
    assert sweep.layout == "xyzi_f32le" and sweep.agent_id == "vehicle"
    assert Path(sweep.path).stat().st_size == sweep.count * 16
    assert Path(sweep.path).is_relative_to(tmp_path / "work" / "inputs" / "7")
    assert frame.images == ()  # the fixture's image row has no file
    assert [f.relative for f in files] == ["points.bin"]


def _partial_run(roots: tuple[Path, Path, Scene], run_id: str, partial: bool) -> None:
    """A hand-written run over ``coop`` only, with a second scene directory present."""
    scenes, out, scene = roots
    if not (scenes / "coop2").is_dir():
        write_scene(replace(scene, scene_id="coop2"), scenes / "coop2")
    manifest = load_manifest(FAKE)
    report = run_batch(
        manifest,
        scenes,
        out,
        run_id,
        RunOptions(scene_ids=("coop",)),
        created_utc=CREATED,
        parent_env=_env(),
    )
    assert report.completed == ("coop",)
    meta = read_run_meta(out, run_id)
    assert meta.provenance is not None
    status = "partial" if partial else "complete"
    write_run(
        out, run_id, replace(meta, provenance={**meta.provenance, "status": status}), [], force=True
    )


def test_partial_run_is_marked_in_metrics_and_report(
    roots: tuple[Path, Path, Scene], capsys: pytest.CaptureFixture[str]
) -> None:
    scenes, out, _ = roots
    _partial_run(roots, "part", partial=True)
    _partial_run(roots, "full", partial=False)
    for run_id in ("part", "full"):
        evaluate_run(scenes, out, run_id, DEFAULT_CONFIG, created_utc=CREATED)
    partial = read_metrics(scene_output_dir(out, "part", "coop"))
    assert partial["run_status"] == "partial" and partial["missing_scenes"] == ["coop2"]
    full = read_metrics(scene_output_dir(out, "full", "coop"))
    assert full["run_status"] == "complete" and "missing_scenes" not in full
    main(["eval", "report", "part", "--root", str(scenes), "--predictions", str(out)])
    text = capsys.readouterr().out
    assert text.startswith("partial: 1 of 2 scenes\n")
    main(["eval", "report", "full", "--root", str(scenes), "--predictions", str(out)])
    assert "partial:" not in capsys.readouterr().out
    main(["eval", "compare", "full", "part", "--root", str(scenes), "--predictions", str(out)])
    text = capsys.readouterr().out
    assert "part: partial: 1 of 2 scenes" in text and "full: partial" not in text


def _totals(out: Path, run_id: str) -> list[dict[str, object]]:
    metrics = read_metrics(scene_output_dir(out, run_id, "coop"))
    outputs = cast(list[dict[str, object]], metrics["outputs"])
    return [cast(dict[str, object], item["totals"]) for item in outputs]


def test_known_answer_model_matches_every_gt_box_at_offset_zero(
    roots: tuple[Path, Path, Scene],
) -> None:
    scenes, out, _ = roots
    report = run_batch(
        load_manifest(FAKE),
        scenes,
        out,
        "ka0",
        RunOptions(model="known-answer"),
        created_utc=CREATED,
        parent_env=_env(),
    )
    assert report.status == "complete" and report.boxes > 0
    evaluate_run(scenes, out, "ka0", DEFAULT_CONFIG, created_utc=CREATED)
    totals = _totals(out, "ka0")
    assert totals, "no outputs evaluated"
    for total in totals:
        assert total["gt"] == total["tp"] and total["fp"] == 0 and total["miss"] == 0, total
        assert cast(int, total["gt"]) > 0


def test_known_answer_model_reproduces_its_fixture_boxes_exactly(
    roots: tuple[Path, Path, Scene],
) -> None:
    """At offset 0 the written rows are the ground truth, value for value."""
    scenes, out, scene = roots
    run_batch(
        load_manifest(FAKE),
        scenes,
        out,
        "ka0",
        RunOptions(model="known-answer"),
        created_utc=CREATED,
        parent_env=_env(),
    )
    rows = read_boxes(out, "ka0", "coop")
    written = {
        (
            r.agent_id,
            r.time_us,
            r.track_id,
            r.category,
            r.center,
            r.size_lwh,
            r.box_from_rpy,
            r.frame,
        )
        for r in rows
    }
    expected = {
        (
            a.agent_id,
            a.time_us,
            a.track_id,
            a.category,
            a.center,
            a.size_lwh,
            a.box_from_rpy,
            a.frame,
        )
        for a in scene.annotations
    }
    assert written == expected
    assert len(rows) == len(scene.annotations)


def test_known_answer_model_misses_everything_beyond_the_threshold(
    roots: tuple[Path, Path, Scene],
) -> None:
    scenes, out, _ = roots
    run_batch(
        load_manifest(FAKE),
        scenes,
        out,
        "ka10",
        RunOptions(model="known-answer", options={"offset_m": "10"}),
        created_utc=CREATED,
        parent_env=_env(),
    )
    evaluate_run(scenes, out, "ka10", DEFAULT_CONFIG, created_utc=CREATED)
    for total in _totals(out, "ka10"):
        assert total["tp"] == 0 and total["fp"] == total["gt"] and total["miss"] == total["gt"], (
            total
        )


def test_a_finished_scene_with_no_box_still_gets_a_prediction_file(tmp_path: Path) -> None:
    """A model that finds nothing in a scene still covers it (docs/eval-spec.md A.0).

    The known-answer model returns the requested agent's ground truth; in scene
    "quiet" the mast has none, so the model returns no box there. Before, no
    boxes.parquet was written for that scene and eval run skipped it.
    """
    from coperceive.diagnostics import shared_objects

    scene = replace(cooperative_scene(), scene_id="busy")
    quiet_annotations = tuple(a for a in scene.annotations if a.agent_id != "mast")
    quiet = replace(
        scene,
        scene_id="quiet",
        annotations=quiet_annotations,
        objects=shared_objects(quiet_annotations),
    )
    scenes = tmp_path / "scenes"
    write_scene(scene, scenes / "busy")
    write_scene(quiet, scenes / "quiet")
    out = tmp_path / "predictions"
    report = run_batch(
        load_manifest(FAKE),
        scenes,
        out,
        "quiet-run",
        RunOptions(model="known-answer", agent_ids=("mast",)),
        created_utc=CREATED,
        parent_env=_env(),
    )
    assert report.completed == ("busy", "quiet")
    quiet_boxes = out / "quiet-run" / "quiet" / "boxes.parquet"
    assert quiet_boxes.is_file()
    assert pq.read_table(quiet_boxes).num_rows == 0
    evaluated = evaluate_run(scenes, out, "quiet-run", DEFAULT_CONFIG, created_utc=CREATED)
    assert evaluated.evaluated == ("busy", "quiet") and evaluated.skipped == ()


SINGLE_LINE = """                    "source": "single",
                    "category": category,
"""
AGENTS_LINE = '        agents = {str(a.get("agent_id")) for a in self.config.get("agents", [])}\n'


def _fused_plugin(tmp_path: Path) -> Path:
    """A copy of the fake plugin whose known-answer model is a fused one: its boxes are the
    ego's, the first vehicle's, and it finds nothing in a scene named quiet-*."""
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    payload = cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))
    model = payload["models"]["known-answer"]
    model["inputs"]["ego"] = {"first_of_type": "vehicle"}
    model["outputs"]["sources"] = {"fused": "the ego and the others"}
    payload["models"] = {"known-answer": model}
    (plugin / "model.yaml").write_text(yaml.safe_dump(payload), encoding="utf-8")
    source = (FAKE.parent / "worker.py").read_text(encoding="utf-8")
    assert source.count(SINGLE_LINE) == source.count(AGENTS_LINE) == 1
    source = source.replace(SINGLE_LINE, SINGLE_LINE.replace("single", "fused"))
    ego = """        quiet = str(self.config["scene_id"]).startswith("quiet")
        cars = [a["agent_id"] for a in self.config["agents"] if a["agent_type"] == "vehicle"]
        agents = [] if quiet else cars[:1]
"""
    (plugin / "worker.py").write_text(source.replace(AGENTS_LINE, ego), encoding="utf-8")
    return plugin / "model.yaml"


def _ego_scenes(scenes: Path, egos: Mapping[str, str], helper: bool) -> None:
    """One scene per ego with one car, which only the ego annotates. With ``helper`` a
    roadside unit comes first and the ego of the other scenes drives along."""
    for scene_id, ego in egos.items():
        others = [agent_id for agent_id in egos.values() if agent_id != ego] if helper else []
        names = [*(["rsu"] if helper else []), ego, *others]
        plain = budget_scene("two", poses={"ego": (0,), **dict.fromkeys(names, (0,))})
        cars = tuple(replace(car, agent_id=ego) for car in plain.annotations)
        write_scene(
            replace(
                plain,
                scene_id=scene_id,
                agents=tuple(agent for agent in plain.agents if agent.agent_id != "ego"),
                sensors=tuple(sensor for sensor in plain.sensors if sensor.agent_id != "ego"),
                annotations=cars,
                objects=(),
                point_clouds=(),
            ),
            scenes / scene_id,
        )


@pytest.mark.parametrize("helper", [False, True], ids=["ego-alone", "egos-swap-roles"])
@pytest.mark.parametrize(
    ("egos", "found"),
    [({"busy": "cav-1", "quiet-1": "cav-2"}, 1), ({"quiet-1": "cav-1", "quiet-2": "cav-2"}, 0)],
    ids=["one-empty", "no-box-anywhere"],
)
def test_a_fused_run_counts_the_ego_of_every_scene_it_finished(
    tmp_path: Path, egos: dict[str, str], found: int, helper: bool
) -> None:
    """A fused model's boxes carry the scene's own ego, so an ego without a box is named only
    by the record. Before, its scene had no output, or took the other scene's ego, which is
    a helper here: recall 1.0 for a model that found one of two cars."""
    scenes, out = tmp_path / "scenes", tmp_path / "predictions"
    _ego_scenes(scenes, egos, helper)
    report = run_batch(
        load_manifest(_fused_plugin(tmp_path)),
        scenes,
        out,
        "r1",
        RunOptions(),
        created_utc=CREATED,
        parent_env=_env(),
    )
    assert report.completed == tuple(egos) and report.boxes == found
    evaluated = evaluate_run(scenes, out, "r1", DEFAULT_CONFIG, created_utc=CREATED)
    assert evaluated.evaluated == tuple(egos) and evaluated.errors == ()
    rows = collect(scenes, out, "r1")
    assert [row.key for row in rows] == [(name, ego, "fused") for name, ego in egos.items()]
    total = aggregate(rows, DEFAULT_CONFIG.thresholds)
    assert (total["gt"], total["tp"], total["miss"]) == (2, found, 2 - found)
    assert total["recall"] == found / 2 and total["mAP@0.5 all"] == pytest.approx(found / 2)
    for scene_id, ego in egos.items():
        prepared = scene_fingerprint(scenes / scene_id)
        assert get_record(out, "r1", scene_id) == {"outputs": [[ego, "fused"]], "scene": prepared}


def test_a_cached_scene_records_the_same_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenes, out = tmp_path / "scenes", tmp_path / "predictions"
    _ego_scenes(scenes, {"quiet-1": "cav-1"}, helper=True)
    roots = (scenes, out, cooperative_scene())
    manifest = _fused_plugin(tmp_path)
    _run_manifest(manifest, roots)
    path = out / "r1" / "quiet-1" / "boxes.parquet"
    first = path.read_bytes()
    prepared = scene_fingerprint(scenes / "quiet-1")
    assert get_record(out, "r1", "quiet-1") == {
        "outputs": [["cav-1", "fused"]],
        "scene": prepared,
    }
    _no_child(monkeypatch)
    _run_manifest(manifest, roots, force=True)
    report = _run.last  # type: ignore[attr-defined]
    assert report.cache_hits == 1 and report.frames_run == 0
    assert path.read_bytes() == first


def test_a_per_agent_run_records_the_agents_with_the_models_input(
    roots: tuple[Path, Path, Scene],
) -> None:
    """The fixture's uav has a radar and its mast no sensor: a camera and LiDAR model is asked
    for the vehicle. ``--agents`` narrows that down, to nothing for the mast alone."""
    scenes, out = _run(roots)
    scene = scene_fingerprint(scenes / "coop")
    assert get_record(out, "r1", "coop") == {"outputs": [["vehicle", "single"]], "scene": scene}
    _, out = _run(roots, "r2", agent_ids=("uav", "vehicle"))
    assert get_record(out, "r2", "coop") == {"outputs": [["vehicle", "single"]], "scene": scene}
    _, out = _run(roots, "r3", agent_ids=("mast",))
    assert get_record(out, "r3", "coop") == {"outputs": [], "scene": scene}


def test_the_asked_outputs_follow_the_manifest(roots: tuple[Path, Path, Scene]) -> None:
    """The rule itself: one source, the one asked for, and the one ego rule for ``fused``."""
    from coperceive.models.batch import asked_outputs

    scene = roots[2]
    every = ("vehicle", "uav", "mast")
    spec = select_model(load_manifest(FAKE), "default")
    boxes = [replace(box, source="fused") for box in _rows_of(roots)]

    def fused(
        rule: EgoRule | None, agent_ids: tuple[str, ...], ego: str = "", rows: int = 0
    ) -> tuple[str, ...] | None:
        ruled = replace(spec, inputs=replace(spec.inputs, ego=rule))
        asked = asked_outputs(scene, ruled, agent_ids, "fused", {"ego": ego}, boxes[:rows])
        assert asked is None or {source for _, source in asked} <= {"fused"}
        return None if asked is None else tuple(agent_id for agent_id, _ in asked)

    first_uav = EgoRule(option="ego", first_of_type="uav")
    assert fused(None, every) == ("vehicle",)
    assert fused(None, ("uav", "mast")) == ("uav",)
    assert fused(first_uav, every) == ("uav",)
    assert fused(first_uav, every, ego="mast") == ("mast",)
    assert boxes[0].agent_id == "vehicle"
    assert fused(first_uav, every, rows=1) == ("uav", "vehicle")
    # No agent of the type: only the boxes can say whose output it is.
    assert fused(first_uav, ("vehicle", "mast"), rows=1) == ("vehicle",)
    assert fused(first_uav, ("vehicle", "mast")) is None
    assert fused(None, ()) == ()
    # A model that reports boxes for vehicles only: never the drone listed before the vehicle.
    for_vehicles = replace(spec, outputs=replace(spec.outputs, agent=AgentType.VEHICLE.value))
    for agent_ids, asked in (
        (("uav", "vehicle"), (("vehicle", "fused"),)),
        (("uav", "mast"), ()),
    ):
        assert asked_outputs(scene, for_vehicles, agent_ids, "fused", {}, ()) == asked

    def single(**inputs: Any) -> tuple[tuple[str, str], ...] | None:
        changed = replace(spec, inputs=replace(spec.inputs, **inputs))
        return asked_outputs(scene, changed, every, "single", {}, ())

    assert single(modalities=("camera", "radar")) == (("vehicle", "single"), ("uav", "single"))
    assert single(modalities=("camera", "radar"), agents=("uav",)) == (("uav", "single"),)
    drones = replace(spec, outputs=replace(spec.outputs, agent=AgentType.UAV.value))
    radar = replace(drones, inputs=replace(spec.inputs, modalities=("camera", "radar")))
    assert asked_outputs(scene, radar, every, "single", {}, ()) == (("uav", "single"),)


def _rows_of(roots: tuple[Path, Path, Scene]) -> tuple[PredictionBox, ...]:
    _, out = _run(roots)
    return read_boxes(out, "r1", "coop")


def test_scrambled_labels_collapse_ap_while_known_answer_scores_perfectly(
    roots: tuple[Path, Path, Scene],
) -> None:
    """Eval catches scrambled class labels: identical boxes with rotated categories collapse
    AP from 1.0 to 0.0 and turn every true positive into a false positive + miss."""
    scenes, out, _ = roots
    manifest = load_manifest(FAKE)
    run_batch(
        manifest,
        scenes,
        out,
        "ka-exact",
        RunOptions(model="known-answer"),
        created_utc=CREATED,
        parent_env=_env(),
    )
    run_batch(
        manifest,
        scenes,
        out,
        "ka-scrambled",
        RunOptions(model="known-answer", options={"scramble_labels": "true"}),
        created_utc=CREATED,
        parent_env=_env(),
    )
    for run_id in ("ka-exact", "ka-scrambled"):
        evaluate_run(scenes, out, run_id, DEFAULT_CONFIG, created_utc=CREATED)
    exact_metrics = read_metrics(scene_output_dir(out, "ka-exact", "coop"))
    scrambled_metrics = read_metrics(scene_output_dir(out, "ka-scrambled", "coop"))
    for item in cast(list[dict[str, Any]], exact_metrics["outputs"]):
        totals = cast(dict[str, int], item["totals"])
        assert totals["tp"] == totals["gt"] and totals["fp"] == 0 and totals["miss"] == 0
        for thresh in cast(dict[str, dict[str, Any]], item["ap"]).values():
            assert thresh["mean"] == pytest.approx(1.0)
    for item in cast(list[dict[str, Any]], scrambled_metrics["outputs"]):
        totals = cast(dict[str, int], item["totals"])
        assert totals["tp"] == 0 and totals["fp"] == totals["gt"] and totals["miss"] == totals["gt"]
        for thresh in cast(dict[str, dict[str, Any]], item["ap"]).values():
            assert thresh["mean"] == pytest.approx(0.0)


def test_progress_before_configured_is_tolerated(roots: tuple[Path, Path, Scene]) -> None:
    """A model may report its start-up (the Griffin toolkit run) before it says configured."""
    _, out = _run(roots, options={"misbehave": "progress-first"})
    report = _run.last  # type: ignore[attr-defined]
    assert report.status == "complete" and report.completed == ("coop",)
    assert (out / "r1" / "coop" / "boxes.parquet").is_file()


def test_provenance_splits_staging_conversion_and_inference(
    roots: tuple[Path, Path, Scene],
) -> None:
    """The child reports conversion_s and inference_s; per_sample_s is inference only; the
    parent writes staging_s from the rsync wall time the Slurm job passes."""
    _, out = _run(roots, options={"misbehave": "timings"}, staging_seconds=41.5)
    report = _run.last  # type: ignore[attr-defined]
    assert report.status == "complete" and report.frames_run == 7
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None
    timings = cast(Mapping[str, float], provenance["timings"])
    assert timings["staging_s"] == 41.5
    assert timings["conversion_s"] == 2.0 and timings["inference_s"] == 7.0
    assert timings["per_sample_s"] == pytest.approx(7.0 / 7)  # inference over frames, not wall
    assert timings["wall_s"] > 0


def test_a_child_that_reports_nothing_has_no_split(roots: tuple[Path, Path, Scene]) -> None:
    _, out = _run(roots)
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None
    timings = cast(Mapping[str, float], provenance["timings"])
    assert "inference_s" not in timings and timings["staging_s"] == 0.0


TRAINED = {"async": True, "async_mode": "sim", "async_overhead": 100, "loc_err": True}
CONFIGURED_LINE = (
    'configured: dict[str, Any] = {"type": "configured", "scene_id": message.get("scene_id")}'
)


def _noise_plugin(tmp_path: Path, trained: object, manifest: str = "model.yaml") -> Path:
    """A copy of the fake plugin whose configured also says eval_noise "none" and
    trained_with_noise ``trained`` (with model.yaml, worker.py is its checkpoint)."""
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / manifest).write_bytes((FAKE.parent / manifest).read_bytes())
    source = (FAKE.parent / "worker.py").read_text(encoding="utf-8")
    assert source.count(CONFIGURED_LINE) == 1
    extra = f'"eval_noise": "none", "trained_with_noise": {trained!r}, '
    patched = CONFIGURED_LINE.replace('"type": "configured", ', '"type": "configured", ' + extra)
    (plugin / "worker.py").write_text(source.replace(CONFIGURED_LINE, patched), encoding="utf-8")
    return plugin / manifest


def _run_manifest(
    manifest_path: Path, roots: tuple[Path, Path, Scene], **kwargs: object
) -> dict[str, object]:
    scenes, out, _ = roots
    options = RunOptions(**kwargs)  # type: ignore[arg-type]
    report = run_batch(
        load_manifest(manifest_path),
        scenes,
        out,
        "r1",
        options,
        created_utc=CREATED,
        parent_env=_env(),
    )
    _run.last = report  # type: ignore[attr-defined]
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None
    return dict(provenance)


def _no_child(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("a cached run must not start a plugin process")

    monkeypatch.setattr("coperceive.models.batch.PluginProcess.start", refuse)


def test_a_child_that_reports_no_noise_records_none(roots: tuple[Path, Path, Scene]) -> None:
    _, out = _run(roots)
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None
    assert "eval_noise" not in provenance and "trained_with_noise" not in provenance


def test_reported_noise_is_recorded_in_provenance(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    provenance = _run_manifest(_noise_plugin(tmp_path, TRAINED), roots)
    assert provenance["eval_noise"] == "none"
    assert provenance["trained_with_noise"] == TRAINED


def test_reported_null_trained_with_noise_is_recorded_as_null(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    provenance = _run_manifest(_noise_plugin(tmp_path, None), roots)
    assert provenance["eval_noise"] == "none"
    assert "trained_with_noise" in provenance and provenance["trained_with_noise"] is None


def test_noise_reported_before_a_scene_fails_is_still_recorded(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    """configured came, then the scene failed: the run is partial but keeps what was said."""
    provenance = _run_manifest(
        _noise_plugin(tmp_path, TRAINED), roots, options={"misbehave": "bad-agent"}
    )
    report = _run.last  # type: ignore[attr-defined]
    assert report.failed == ("coop",) and report.status == "partial"
    assert provenance["status"] == "partial"
    assert provenance["eval_noise"] == "none"
    assert provenance["trained_with_noise"] == TRAINED


@pytest.mark.parametrize("trained", [TRAINED, None])
def test_a_cached_rerun_keeps_the_reported_noise(
    roots: tuple[Path, Path, Scene],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    trained: object,
) -> None:
    manifest_path = _noise_plugin(tmp_path, trained)
    first = _run_manifest(manifest_path, roots)
    assert first["trained_with_noise"] == trained
    _no_child(monkeypatch)
    second = _run_manifest(manifest_path, roots, force=True)
    report = _run.last  # type: ignore[attr-defined]
    assert report.cache_hits == 1 and report.frames_run == 0
    assert second["eval_noise"] == "none"
    assert "trained_with_noise" in second and second["trained_with_noise"] == trained


def test_a_cached_rerun_of_a_run_that_never_reported_stays_without_noise(
    roots: tuple[Path, Path, Scene], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, out = _run(roots)
    _no_child(monkeypatch)
    _run(roots, force=True)
    assert _run.last.cache_hits == 1  # type: ignore[attr-defined]
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None
    assert "eval_noise" not in provenance and "trained_with_noise" not in provenance


def test_noise_is_not_restored_when_the_checkpoint_md5_differs(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    """New checkpoint bytes: the stored values belong to another checkpoint. A child that
    does not report them leaves them out; a skipped rerun does not carry them over."""
    manifest_path = _noise_plugin(tmp_path, TRAINED)
    first = _run_manifest(manifest_path, roots)
    assert first["trained_with_noise"] == TRAINED
    worker = manifest_path.parent / "worker.py"
    worker.write_bytes((FAKE.parent / "worker.py").read_bytes())  # reports no noise
    second = _run_manifest(manifest_path, roots, force=True)
    report = _run.last  # type: ignore[attr-defined]
    assert report.cache_hits == 0 and report.frames_run > 0
    checkpoint = cast(Mapping[str, object], second["checkpoint"])
    assert checkpoint["md5"] != cast(Mapping[str, object], first["checkpoint"])["md5"]
    assert "eval_noise" not in second and "trained_with_noise" not in second


def test_noise_is_not_restored_for_a_skipped_scene_after_the_checkpoint_changed(
    roots: tuple[Path, Path, Scene], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest_path = _noise_plugin(tmp_path, TRAINED)
    _run_manifest(manifest_path, roots)
    worker = manifest_path.parent / "worker.py"
    worker.write_bytes(worker.read_bytes() + b"\n# a new checkpoint\n")
    _no_child(monkeypatch)
    second = _run_manifest(manifest_path, roots)  # no --force: the scene is skipped
    assert _run.last.skipped == ("coop",)  # type: ignore[attr-defined]
    assert "eval_noise" not in second and "trained_with_noise" not in second


def test_a_child_on_another_checkpoint_drops_the_restored_noise(
    roots: tuple[Path, Path, Scene], tmp_path: Path
) -> None:
    """The stored checkpoint still verifies, so its values are restored at start; but the
    child then hashes a different checkpoint and reports nothing, so none are kept."""
    manifest_path = _noise_plugin(tmp_path, TRAINED, manifest="model-checkpoint.yaml")
    first_ckpt, second_ckpt = tmp_path / "a.pth", tmp_path / "b.pth"
    first_ckpt.write_bytes(b"weights a\n")
    second_ckpt.write_bytes(b"weights b\n")
    first = _run_manifest(manifest_path, roots, options={"checkpoint": str(first_ckpt)})
    assert first["eval_noise"] == "none" and first["trained_with_noise"] == TRAINED
    worker = manifest_path.parent / "worker.py"
    worker.write_bytes((FAKE.parent / "worker.py").read_bytes())  # reports no noise
    second = _run_manifest(
        manifest_path, roots, options={"checkpoint": str(second_ckpt)}, force=True
    )
    assert _run.last.frames_run > 0  # type: ignore[attr-defined]
    assert cast(Mapping[str, object], second["checkpoint"])["path"] == str(second_ckpt)
    assert "eval_noise" not in second and "trained_with_noise" not in second
