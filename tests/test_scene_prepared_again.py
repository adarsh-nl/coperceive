# SPDX-License-Identifier: Apache-2.0
"""A scene that is prepared again with other values is another scene: stored boxes, cached
results and scores of the earlier one are not taken for it (docs/spec/predictions.md, The
recorded scene)."""

from __future__ import annotations

import json
import os
import shutil
import struct
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pyarrow.parquet as pq
import pytest
from coperceive.cli import main
from coperceive.evaluation.predictions import PredictionError, read_boxes, read_run_meta, write_run
from coperceive.evaluation.schemautil import validate_schema
from coperceive.model import Scene
from coperceive.models import batch
from coperceive.models.batch import BatchError, BatchReport, RunOptions, run_batch
from coperceive.models.spec import load_manifest
from coperceive.se3 import SE3
from coperceive.store import read_scene, write_scene

from tests.cooperative import cooperative_scene
from tests.eval_fixture import get_record, set_record
from tests.fake_model_plugin import MANIFEST as FAKE

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "docs/spec/compare.schema.json").read_text(encoding="utf-8"))
CREATED = "2026-12-30T12:00:00Z"


@pytest.fixture
def scenes(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), root / "coop")
    return root


def _out(scenes: Path) -> Path:
    return scenes.parent / "predictions"


def _intensity(scene: Scene) -> Scene:
    """The one LiDAR point of the scene with another intensity (0.75 before)."""
    (cloud,) = scene.point_clouds
    return replace(
        scene,
        point_clouds=(replace(cloud, xyz_i_f32=struct.pack("<4f", 1.25, -0.5, 0.25, 0.5)),),
    )


def _pose(scene: Scene) -> Scene:
    first, *others = scene.agents
    moved = replace(first.poses[0], world_from_body=SE3.identity().translation(0.0, 1e-12, 0.0))
    return replace(scene, agents=(replace(first, poses=(moved, *first.poses[1:])), *others))


def _label(scene: Scene) -> Scene:
    first, *others = scene.annotations
    return replace(scene, annotations=(replace(first, size_lwh=(4.0, 2.0, 1.25)), *others))


def _prepare_again(
    scenes: Path, change: Callable[[Scene], Scene] = _intensity, name: str = "coop"
) -> None:
    write_scene(change(read_scene(scenes / name)), scenes / name)


def _run(scenes: Path, run_id: str = "a", manifest: Path = FAKE, **options: Any) -> BatchReport:
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(scenes.parent)}
    return run_batch(
        load_manifest(manifest),
        scenes,
        _out(scenes),
        run_id,
        RunOptions(**options),
        created_utc=CREATED,
        parent_env=env,
    )


def _count_starts(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    starts: list[int] = []
    original = batch.PluginProcess.start

    def counting(*args: Any, **kwargs: Any) -> Any:
        starts.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(batch.PluginProcess, "start", counting)
    return starts


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The scene folders whose content is read for a fingerprint, one entry per read."""
    from coperceive import scene_fingerprint as module

    reads: list[Path] = []
    original = module.scene_fingerprint

    def counting(scene_dir: Path) -> dict[str, str]:
        reads.append(scene_dir)
        return original(scene_dir)

    monkeypatch.setattr(module, "scene_fingerprint", counting)
    return reads


def _files(root: Path) -> dict[str, bytes]:
    paths = sorted(path for path in root.rglob("*") if path.is_file())
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in paths}


def _eval(scenes: Path, run_id: str) -> None:
    main(["eval", "run", run_id, "--root", str(scenes), "--predictions", str(_out(scenes))])


def _metrics(scenes: Path, run_id: str) -> dict[str, Any]:
    path = _out(scenes) / run_id / "coop" / "metrics.json"
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def _warnings(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("warning:")]


def _argv(scenes: Path, *more: str) -> list[str]:
    argv = ["model", "run", "--manifest", str(FAKE), "--model", "default"]
    return [*argv, "--scenes", str(scenes), "--out", str(_out(scenes)), "--run-id", "a", *more]


def _refused(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 1
    return capsys.readouterr().err


def _without_scene(scenes: Path, run_id: str = "a") -> None:
    """As an earlier coperceive left the run: the scene is in no record of it."""
    outputs = {"outputs": get_record(_out(scenes), run_id, "coop")["outputs"]}
    set_record(_out(scenes), run_id, "coop", outputs)
    for path in (_out(scenes) / run_id).glob("cache/*/*/*/*/result.json"):
        entry = json.loads(path.read_text(encoding="utf-8"))
        del entry["scene"]
        path.write_text(json.dumps(entry), encoding="utf-8")


# --- the whole way ----------------------------------------------------------------------------


def test_a_scene_prepared_again_gets_new_boxes_and_a_comparison_says_so(
    scenes: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    starts = _count_starts(monkeypatch)
    first = _run(scenes, "a")
    _eval(scenes, "a")
    _prepare_again(scenes)

    files = _files(_out(scenes))
    with pytest.raises(BatchError) as refused:
        _run(scenes, "a")
    assert str(refused.value) == (
        "run 'a' has finished scenes that were prepared again with other sensor data, poses, "
        "calibration or manifest entries after this run computed them: coop. Use --force to "
        "compute these scenes again, or choose another --run-id"
    )
    assert _files(_out(scenes)) == files and len(starts) == 1

    assert _run(scenes, "b").completed == ("coop",)
    _eval(scenes, "b")
    capsys.readouterr()
    compare = ["eval", "compare", "a", "b", "--root", str(scenes)]
    compare += ["--predictions", str(_out(scenes))]
    document = scenes.parent / "compare.json"
    main([*compare, "--json", str(document)])
    scored, computed = _warnings(capsys.readouterr().out)
    assert "runs 'a' and 'b' were scored on different preparations of scene 'coop'" in scored
    assert "eval run" not in scored  # it refuses the boxes of run a
    assert "computed their boxes from different preparations of scene 'coop'" in computed
    written = json.loads(document.read_text(encoding="utf-8"))
    entry = {"kind": "scene_preparation_differs", "runs": ["a", "b"]}
    assert written["warnings"] == [
        {**entry, "difference": "scored_on", "message": scored},
        {**entry, "difference": "boxes_from", "message": computed},
    ]
    validate_schema(written, SCHEMA)
    boxes = scenes.parent / "boxes.json"
    main([*compare, "--box-comparison", "coop", str(boxes)])
    notes = json.loads(boxes.read_text(encoding="utf-8"))["notes"]
    assert [note for note in notes if note.startswith("warning:")] == [scored, computed]

    # --force: the boxes in the cache are those of the earlier scene, so the child runs.
    main(_argv(scenes, "--force"))
    assert "scene coop: its cached boxes were not used: the scene was prepared again" in (
        capsys.readouterr().out
    )
    assert len(starts) == 3
    provenance = read_run_meta(_out(scenes), "a").provenance or {}
    assert (provenance["cache_hits"], provenance["frames_run"]) == (0, first.frames_run)
    _eval(scenes, "a")
    capsys.readouterr()
    main(compare)
    assert _warnings(capsys.readouterr().out) == []
    # The new entry answers the scene as it is now.
    again = _run(scenes, "a", force=True)
    assert again.cache_hits == 1 and again.cache_outdated == () and len(starts) == 3


# --- the fingerprint --------------------------------------------------------------------------


def _fingerprint(scene_dir: Path) -> dict[str, str]:
    from coperceive.scene_fingerprint import scene_fingerprint

    return scene_fingerprint(scene_dir)


def test_a_copy_and_other_parquet_bytes_have_the_same_fingerprint(
    scenes: Path, tmp_path: Path
) -> None:
    before = _fingerprint(scenes / "coop")
    copy = tmp_path / "elsewhere" / "renamed"
    shutil.copytree(scenes / "coop", copy, copy_function=shutil.copyfile)  # other file times
    (copy / "COMPLETE.json").write_text("{}", encoding="utf-8")
    assert _fingerprint(copy) == before
    for path in copy.glob("*.parquet"):
        old = path.read_bytes()
        pq.write_table(pq.read_table(path).replace_schema_metadata({b"by": b"another"}), path)
        assert path.read_bytes() != old
    text = json.dumps(json.loads((copy / "manifest.json").read_text(encoding="utf-8")))
    (copy / "manifest.json").write_text(text, encoding="utf-8")
    assert _fingerprint(copy) == before


@pytest.mark.parametrize(
    ("change", "changed"),
    [(_intensity, {"sensors"}), (_pose, {"sensors"}), (_label, {"labels"})],
    ids=["one-intensity", "one-pose", "one-label"],
)
def test_one_changed_value_changes_its_own_digest_only(
    scenes: Path, change: Callable[[Scene], Scene], changed: set[str]
) -> None:
    before = _fingerprint(scenes / "coop")
    _prepare_again(scenes, change)
    after = _fingerprint(scenes / "coop")
    assert {key for key in before if before[key] != after[key]} == changed


def test_a_scene_is_read_again_only_after_its_files_were_replaced(
    scenes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coperceive.scene_fingerprint import fingerprint_once

    reads = _count_reads(monkeypatch)
    fingerprint = fingerprint_once()
    (scenes / "coop" / "raw").symlink_to(scenes / "nowhere")  # a raw link that leads nowhere
    before = fingerprint(scenes / "coop")
    assert fingerprint(scenes / "coop") == before and len(reads) == 1
    _prepare_again(scenes)
    assert fingerprint(scenes / "coop") != before and len(reads) == 2
    assert fingerprint(scenes / "coop") == _fingerprint(scenes / "coop")


def test_a_missing_points_file_counts_only_when_the_scene_has_sweeps(
    scenes: Path, tmp_path: Path
) -> None:
    """A Slurm job for a model without LiDAR leaves points.bin in the scenes folder."""
    bare = tmp_path / "bare" / "coop"
    write_scene(replace(read_scene(scenes / "coop"), point_clouds=()), bare)
    before = _fingerprint(bare)
    (bare / "points.bin").unlink()
    assert _fingerprint(bare) == before
    (bare / "point_index.parquet").unlink()
    assert _fingerprint(bare) == before
    full = _fingerprint(scenes / "coop")
    (scenes / "coop" / "points.bin").unlink()
    missing = _fingerprint(scenes / "coop")
    (scenes / "coop" / "points.bin").write_bytes(b"")
    assert len({full["sensors"], missing["sensors"], _fingerprint(scenes / "coop")["sensors"]}) == 3


# --- model run --------------------------------------------------------------------------------


def test_a_run_goes_on_with_the_scenes_it_has_not_finished(scenes: Path) -> None:
    write_scene(replace(cooperative_scene(), scene_id="coop2"), scenes / "coop2")
    _run(scenes, scene_ids=("coop",))
    assert get_record(_out(scenes), "a", "coop")["scene"] == _fingerprint(scenes / "coop")
    _prepare_again(scenes, name="coop2")  # not computed yet, so nothing is lost
    report = _run(scenes)
    assert report.skipped == ("coop",) and report.completed == ("coop2",)
    # A scene that this command does not select is not its concern.
    _prepare_again(scenes, _pose, name="coop2")
    assert _run(scenes, scene_ids=("coop",)).skipped == ("coop",)
    with pytest.raises(BatchError, match="after this run computed them: coop2[.]"):
        _run(scenes)


def test_a_finished_scene_that_records_no_scene_is_refused_as_not_known(
    scenes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(scenes)
    _without_scene(scenes)
    starts = _count_starts(monkeypatch)
    with pytest.raises(BatchError) as refused:
        _run(scenes)
    assert "do not record the scene they were computed from" in str(refused.value)
    assert "it is not known whether the scene was prepared again since: coop." in str(refused.value)
    assert "Use --force to compute these scenes again" in str(refused.value)
    assert starts == []
    report = _run(scenes, force=True)  # the cache entry does not say either
    assert report.cache_hits == 0 and report.cache_outdated == ("coop",) and starts == [1]
    assert _run(scenes).skipped == ("coop",)


def test_other_labels_refuse_nothing_but_are_not_answered_from_the_cache(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A plugin is given the scene's folder, so a cached result may rest on the labels."""
    _run(scenes)
    before = _fingerprint(scenes / "coop")
    _prepare_again(scenes, _label)
    assert _run(scenes).skipped == ("coop",)
    _eval(scenes, "a")
    assert "warning\tcoop: the labels of this scene changed after the boxes were computed" in (
        capsys.readouterr().out
    )
    now = _fingerprint(scenes / "coop")
    assert _metrics(scenes, "a")["scene_preparation"] == {"scored_on": now, "boxes_from": before}
    report = _run(scenes, force=True)
    assert report.cache_hits == 0 and report.cache_outdated == ("coop",)


@pytest.mark.parametrize("force", [(), ("--force",)])
@pytest.mark.parametrize("recorded", [True, False])
def test_a_slurm_job_for_a_scene_prepared_again_is_refused_before_its_script_is_written(
    scenes: Path, capsys: pytest.CaptureFixture[str], recorded: bool, force: tuple[str, ...]
) -> None:
    _run(scenes)
    slurm = ["--slurm", "--slurm-partition", "test-partition"]
    slurm += ["--slurm-scratch-template", "/scratch/$USER/$SLURM_JOB_ID"]
    slurm += ["--slurm-logs", str(scenes.parent / "logs")]
    slurm += ["--slurm-results", str(scenes.parent / "results")]
    main(_argv(scenes, *slurm, *force))  # the scene is still the one the run computed
    script = _out(scenes) / ".slurm" / "a.sbatch"
    script.unlink()
    if recorded:
        _prepare_again(scenes)
    else:
        _without_scene(scenes)
    error = _refused(_argv(scenes, *slurm, *force), capsys)
    said = "prepared again with other sensor data" if recorded else "it is not known whether"
    assert said in error and ": coop. A Slurm job replaces run.json" in error
    assert "so --slurm refuses this with --force too. Choose another --run-id, or move" in error
    assert not script.exists()


def test_a_dependency_runs_again_for_a_scene_prepared_again(
    scenes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its artefact in the work folder was computed from the earlier scene."""
    two = FAKE.with_name("model-two.yaml")
    _run(scenes, manifest=two, model="b")
    _prepare_again(scenes)
    starts = _count_starts(monkeypatch)
    report = _run(scenes, manifest=two, model="b", force=True)
    assert report.status == "complete" and len(starts) == 2
    now = _fingerprint(scenes / "coop")
    assert get_record(_out(scenes), "a-a", "coop")["scene"] == now
    assert get_record(_out(scenes), "a", "coop")["scene"] == now
    # Unchanged since: only the model itself runs, with the artefact that is there.
    _run(scenes, manifest=two, model="b", force=True, cache=False, auto_dependencies=False)
    assert len(starts) == 3


def test_an_artefact_of_an_earlier_scene_is_refused_without_auto_dependencies(
    scenes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    two = FAKE.with_name("model-two.yaml")
    work = scenes.parent / "work"
    again: dict[str, Any] = {"manifest": two, "work_dir": work, "force": True}
    _run(scenes, model="b", **again)
    _prepare_again(scenes)
    starts = _count_starts(monkeypatch)
    with pytest.raises(BatchError) as refused:
        _run(scenes, model="b", auto_dependencies=False, **again)
    said = str(refused.value)
    assert "model b needs a/marker, and run 'a-a' does not show that the one in" in said
    assert "was computed from these scenes as they are now: coop." in said and starts == []
    # Each way out that the message names.
    assert f"Run a again with --run-id a-a, --work {work} and --force" in said
    _run(scenes, "a-a", model="a", **again)
    assert _run(scenes, model="b", auto_dependencies=False, **again).status == "complete"
    _prepare_again(scenes, _pose)
    assert f"pass --artifacts {work / 'artifacts'}" in said
    report = _run(scenes, model="b", artifacts_dir=work / "artifacts", **again)
    assert report.status == "complete" and len(starts) == 3


def test_an_artefact_that_another_run_left_in_the_work_folder_is_made_again(
    scenes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing says from which scene it was computed: this run has no dependency run yet."""
    two = FAKE.with_name("model-two.yaml")
    work = scenes.parent / "work"
    _run(scenes, "a", manifest=two, model="b", work_dir=work)
    _prepare_again(scenes)
    starts = _count_starts(monkeypatch)
    _run(scenes, "b", manifest=two, model="b", work_dir=work)
    assert len(starts) == 2
    assert get_record(_out(scenes), "b-a", "coop")["scene"] == _fingerprint(scenes / "coop")


# --- robustness sweep -------------------------------------------------------------------------

TWO_CELLS = "pose_noise_xy: [0.0, 1.0]"


def _sweep(scenes: Path, definition: str, *more: str) -> list[str]:
    argv = ["robustness", "sweep", definition, "--manifest", str(FAKE), "--run-id", "job"]
    return [*argv, "--scenes", str(scenes), "--out", str(_out(scenes)), *more]


def test_a_sweep_with_a_cell_of_an_earlier_scene_is_refused_before_any_cell_runs(
    scenes: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    main(_sweep(scenes, "pose_noise_xy: [1.0]"))
    _prepare_again(scenes)
    starts = _count_starts(monkeypatch)
    files = _files(_out(scenes))
    error = _refused(_sweep(scenes, TWO_CELLS), capsys)  # the new cell is the first one
    assert "Nothing was run: run 'job-" in error and "prepared again with other sensor" in error
    assert "Use --force to compute these scenes again" in error
    assert starts == [] and _files(_out(scenes)) == files
    main(_sweep(scenes, TWO_CELLS, "--force"))
    assert len(starts) == 2


@pytest.mark.parametrize("form", [(), ("--slurm-array",)])
def test_the_jobs_of_a_sweep_with_a_cell_of_an_earlier_scene_are_refused_before_a_script(
    scenes: Path, capsys: pytest.CaptureFixture[str], form: tuple[str, ...]
) -> None:
    """A job goes on with the cell's run folder, so it would refuse the cell itself."""
    slurm = ["--slurm", "--slurm-partition", "test-partition", *form]
    slurm += ["--slurm-scratch-template", "/scratch/$USER/$SLURM_JOB_ID"]
    slurm += ["--slurm-logs", str(scenes.parent / "logs")]
    slurm += ["--slurm-results", str(scenes.parent / "results")]
    scripts = _out(scenes) / ".slurm"
    main(_sweep(scenes, "pose_noise_xy: [1.0]"))
    _prepare_again(scenes)
    error = _refused(_sweep(scenes, TWO_CELLS, *slurm), capsys)
    assert "No script was written: run 'job-" in error and "prepared again with other" in error
    assert "Use --force to compute these scenes again" in error and not scripts.exists()
    main(_sweep(scenes, TWO_CELLS, *slurm, "--force"))
    assert scripts.is_dir()


def test_score_only_refuses_an_earlier_scene_with_a_way_out_that_it_allows(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(_sweep(scenes, TWO_CELLS))
    _prepare_again(scenes)
    files = _files(_out(scenes))
    job = ("--slurm", "--slurm-partition", "test-partition")
    for where in ((), (*job, "--slurm-logs", str(scenes.parent / "logs"))):
        error = _refused(_sweep(scenes, TWO_CELLS, "--score-only", *where), capsys)
        assert "Nothing was scored: run 'job-" in error and "prepared again with other" in error
        assert "leave it out, and --slurm too, and add --force" in error
        assert "Use --force to compute" not in error  # refused together with --score-only
        assert _files(_out(scenes)) == files


def test_score_only_scores_boxes_that_record_no_scene(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A finished sweep of an earlier version: ``eval run`` scores its cells too."""
    main(_sweep(scenes, TWO_CELLS))
    for run_dir in _out(scenes).glob("job-*"):
        _without_scene(scenes, run_dir.name)
    assert "it is not known whether" in _refused(_sweep(scenes, TWO_CELLS), capsys)
    main(_sweep(scenes, TWO_CELLS, "--score-only"))
    assert capsys.readouterr().out.count("[0 run, 1 skipped, 0 cached]") == 2


@pytest.mark.parametrize("more", [(), ("--preset", "coperceive-default-v1")])
def test_a_sweep_reads_a_scene_once_for_its_fingerprint(
    scenes: Path, monkeypatch: pytest.MonkeyPatch, more: tuple[str, ...]
) -> None:
    reads = _count_reads(monkeypatch)
    main(_sweep(scenes, TWO_CELLS, *more))
    assert reads == [scenes / "coop"]


# --- scoring ----------------------------------------------------------------------------------


def test_boxes_of_another_preparation_are_not_scored(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(scenes)
    earlier = scenes.parent / "earlier"
    shutil.copytree(scenes, earlier)
    _prepare_again(scenes)
    with pytest.raises(SystemExit) as stopped:
        _eval(scenes, "a")
    assert stopped.value.code == 1
    said = capsys.readouterr().out
    assert "error\tcoop: the boxes belong to another preparation of this scene" in said
    assert "its sensor data, poses, calibration or manifest entries changed after the model" in said
    assert "Run the model again with --force, or give --root the scenes the run used" in said
    assert not (_out(scenes) / "a" / "coop" / "metrics.json").exists()
    main(["eval", "run", "a", "--root", str(earlier), "--predictions", str(_out(scenes))])
    recorded = _metrics(scenes, "a")["scene_preparation"]
    assert recorded["scored_on"] == recorded["boxes_from"] == _fingerprint(earlier / "coop")


def test_a_scene_prepared_again_does_not_cost_the_scores_it_had(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(scenes)
    _eval(scenes, "a")
    files = _files(_out(scenes) / "a")
    _prepare_again(scenes)
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        _eval(scenes, "a")
    assert stopped.value.code == 1
    assert "1 of 1 scenes could not be scored, so the earlier scoring" in capsys.readouterr().err
    after = _files(_out(scenes) / "a")
    failure = after.pop("evaluation.failed.json", None)
    assert after == files
    assert failure is not None
    assert "belong to another preparation of this scene" in json.loads(failure)["errors"][0]


def test_boxes_that_record_no_scene_are_scored_and_a_comparison_says_it_is_not_known(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _out(scenes)
    _run(scenes, "a")
    meta = read_run_meta(out, "a")
    for run_id in ("other", "third"):  # as an import writes them
        write_run(out, run_id, replace(meta, run_id=run_id), read_boxes(out, "a", "coop"))
    for run_id in ("a", "other", "third"):
        _eval(scenes, run_id)
    capsys.readouterr()
    now = _fingerprint(scenes / "coop")
    assert _metrics(scenes, "other")["scene_preparation"] == {"scored_on": now, "boxes_from": None}
    compare = ["--root", str(scenes), "--predictions", str(out)]
    main(["eval", "compare", "a", "other", *compare])
    (warning,) = _warnings(capsys.readouterr().out)
    assert "do not both record the preparation of scene 'coop'" in warning
    main(["eval", "compare", "other", "third", *compare])
    assert _warnings(capsys.readouterr().out) == []
    main(["eval", "failures", "a", "--against", "other", *compare])
    assert warning in capsys.readouterr().err


def test_the_warnings_name_what_differs_and_are_silent_about_what_neither_run_records() -> None:
    from coperceive.evaluation.report import scene_warnings

    one, two = {"sensors": "1", "labels": "1"}, {"sensors": "2", "labels": "1"}
    relabelled = {"sensors": "1", "labels": "2"}

    def differences(a: Mapping[str, object], b: Mapping[str, object]) -> list[object]:
        found = scene_warnings("a", {"s": a, "only-a": {}}, "b", {"s": b})
        return [warning["difference"] for warning in found]

    both = {"scored_on": one, "boxes_from": one}
    assert differences({}, {}) == differences(both, both) == []
    assert differences({"scored_on": one}, {"scored_on": one}) == []
    assert differences(both, {"scored_on": two, "boxes_from": one}) == ["scored_on"]
    assert differences(both, {"scored_on": one, "boxes_from": two}) == ["boxes_from"]
    # The boxes of two runs rest on the sensor data, the scores on the labels too.
    assert differences(both, {"scored_on": one, "boxes_from": relabelled}) == []
    assert differences(both, {"scored_on": relabelled, "boxes_from": one}) == ["scored_on"]
    assert differences(both, {"scored_on": one}) == ["unrecorded"]
    assert differences({}, both) == ["unrecorded"]
    names = [f"s{index}" for index in range(7)]
    (warning,) = scene_warnings(
        "a",
        {name: {"scored_on": one} for name in names},
        "b",
        {name: {"scored_on": two} for name in names},
    )
    assert "of scenes 's0', 's1', 's2', 's3', 's4' and 2 more;" in str(warning["message"])


def test_eval_run_is_advice_only_where_it_does_not_refuse_the_boxes() -> None:
    from coperceive.evaluation.report import scene_warnings

    one, two = {"sensors": "1", "labels": "1"}, {"sensors": "2", "labels": "1"}
    other_labels = {"sensors": "1", "labels": "2"}
    advice = "run `coperceive eval run` again on both runs"

    def scored(a: Mapping[str, Any], b: Mapping[str, Any]) -> str:
        return str(scene_warnings("a", a, "b", b)[0]["message"])

    relabelled = (
        {"s": {"scored_on": one, "boxes_from": one}},
        {"s": {"scored_on": other_labels, "boxes_from": one}},
    )
    assert scored(*relabelled).endswith(advice)
    assert scored({"s": {"scored_on": one}}, {"s": {"scored_on": two}}).endswith(advice)
    again = (
        {"t": {"scored_on": one, "boxes_from": one}},
        {"t": {"scored_on": two, "boxes_from": two}},
    )
    assert advice not in scored(*again)
    assert advice not in scored(again[0], {"t": {"scored_on": two}})
    mixed = scored({**relabelled[0], **again[0]}, {**relabelled[1], **again[1]})
    assert mixed.endswith(f"{advice} for scene 's'")


@pytest.mark.parametrize("value", ["x", {}, {"sensors": "ab", "labels": "0" * 64}, None])
def test_a_malformed_scene_record_is_an_error(scenes: Path, value: object) -> None:
    _run(scenes)
    set_record(_out(scenes), "a", "coop", {"outputs": [], "scene": value})
    with pytest.raises(PredictionError, match="boxes.parquet: the scene"):
        _run(scenes)


def test_the_cache_entry_names_the_scene(scenes: Path) -> None:
    _run(scenes)
    (path,) = (_out(scenes) / "a").glob("cache/*/*/*/*/result.json")
    entry = json.loads(path.read_text(encoding="utf-8"))
    assert entry["scene"] == _fingerprint(scenes / "coop")
