# SPDX-License-Identifier: Apache-2.0
"""What ``run.json`` says about a run stays true when the run id is asked for again.

The stand-in plugins are copies of the fake plugin. ``two-source`` puts the source it was asked
for on every box, so the boxes show which ``--source`` they were made with; ``known-answer``
moves its boxes by the option ``offset_m``.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.evaluation import commands as evaluation
from coperceive.evaluation.predictions import read_boxes, read_run_meta
from coperceive.models import batch
from coperceive.models.batch import BatchError, BatchReport, RunOptions, run_batch
from coperceive.models.runner import RunnerError
from coperceive.models.spec import ModelSpecError, load_manifest
from coperceive.robustness.repair import BEV_GRID_SEARCH, RepairSelection
from coperceive.robustness.spec import load_perturbation
from coperceive.robustness.sweep import SweepOptions, default_eval, load_grid, run_sweep
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

CREATED = "2026-12-27T12:00:00Z"
FAULT = "pose_noise_xy=0.5,seed=3"
AGENT_FAULT = '{"format_version": 2, "seed": 1, "agents": {"uav": {"pose_offset_x": 1.0}}}'
OTHER = "scenes_with_other_settings"


@pytest.fixture
def scenes(tmp_path: Path) -> Path:
    root = tmp_path / "scenes"
    for scene_id in ("coop", "coop2"):
        write_scene(replace(cooperative_scene(), scene_id=scene_id), root / scene_id)
    return root


def _out(scenes: Path) -> Path:
    return scenes.parent / "predictions"


def _plugin(folder: Path, name: str = FAKE.name) -> Path:
    """A copy of the fake plugin in ``folder``; its manifest."""
    folder.mkdir()
    for part in (name, "worker.py"):
        (folder / part).write_bytes((FAKE.parent / part).read_bytes())
    return folder / name


def _edit(manifest: Path, change: Mapping[str, object]) -> Path:
    """``change`` laid over the manifest's ``default`` model, one level deep."""
    payload = cast(dict[str, Any], yaml.safe_load(manifest.read_text(encoding="utf-8")))
    for key, value in change.items():
        payload["models"]["default"][key].update(value)
    manifest.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return manifest


@pytest.fixture
def two_source(tmp_path: Path) -> Path:
    manifest = _plugin(tmp_path / "two-source")
    _edit(manifest, {"outputs": {"sources": {"single": "one agent", "fused": "all agents"}}})
    worker = manifest.with_name("worker.py")
    text, plain = worker.read_text(encoding="utf-8"), "boxes = self._boxes(message)"
    assert text.count(plain) == 1
    asked = 'boxes = [{**box, "source": self.config["source"]} for box in self._boxes(message)]'
    worker.write_text(text.replace(plain, asked), encoding="utf-8")
    return manifest


def _run(
    scenes: Path,
    manifest: Path = FAKE,
    *,
    model: str = "default",
    perturb: str | None = None,
    run_id: str = "r1",
    **kwargs: Any,
) -> BatchReport:
    options = RunOptions(
        model=model,
        perturbation=None if perturb is None else load_perturbation(perturb),
        **kwargs,
    )
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(scenes.parent)}
    return run_batch(
        load_manifest(manifest),
        scenes,
        _out(scenes),
        run_id,
        options,
        created_utc=CREATED,
        parent_env=env,
    )


def _provenance(scenes: Path, run_id: str = "r1") -> dict[str, object]:
    return dict(read_run_meta(_out(scenes), run_id).provenance or {})


def _edit_record(scenes: Path, **changes: object) -> None:
    """Change keys of the stored provenance; ``None`` takes the key out."""
    path = _out(scenes) / "r1" / "run.json"
    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    for key, value in changes.items():
        document["provenance"].pop(key, None)
        if value is not None:
            document["provenance"][key] = value
    path.write_text(json.dumps(document), encoding="utf-8")


def _files(scenes: Path) -> dict[str, bytes]:
    """Every file under the predictions root with its bytes."""
    root = _out(scenes)
    paths = sorted(path for path in root.rglob("*") if path.is_file())
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in paths}


def _sources(scenes: Path, run_id: str = "r1", scene: str = "coop") -> set[str]:
    return {box.source for box in read_boxes(_out(scenes), run_id, scene)}


def _argv(scenes: Path, *more: str, manifest: Path | str = FAKE) -> list[str]:
    argv = ["model", "run", "--manifest", str(manifest), "--scenes", str(scenes)]
    return [*argv, "--out", str(_out(scenes)), "--run-id", "r1", *more]


def _slurm(scenes: Path, *more: str, manifest: Path | str = FAKE) -> list[str]:
    argv = [*_argv(scenes, "--slurm", manifest=manifest), "--slurm-partition", "test-partition"]
    argv += ["--slurm-scratch-template", "/scratch/$USER/$SLURM_JOB_ID"]
    argv += ["--slurm-logs", str(scenes.parent / "logs")]
    return [*argv, "--slurm-results", str(scenes.parent / "results"), *more]


def _refused(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    """The error text of a command that exits with 1 and prints nothing else."""
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 1
    said = capsys.readouterr()
    assert said.out == ""
    return said.err


# -- a relative manifest path ------------------------------------------------------------------


@pytest.mark.parametrize("command", ["run", "check"])
def test_a_relative_manifest_path_works(
    scenes: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """The child starts in the work folder, so the plugin's folder must reach it as a full path."""
    _plugin(scenes.parent / "plugin")
    monkeypatch.chdir(scenes.parent)
    relative = f"plugin/{FAKE.name}"
    if command == "check":
        main(["model", "check", "--manifest", relative, "--model", "default"])
    else:
        main(_argv(scenes, "--model", "default", manifest=relative))
        assert _provenance(scenes)["status"] == "complete"


@pytest.mark.parametrize("relative", [True, False])
def test_a_linked_manifest_runs_from_the_folder_of_the_link(
    scenes: Path, monkeypatch: pytest.MonkeyPatch, relative: bool
) -> None:
    """The link's folder holds the worker, the folder of the linked file does not."""
    manifest = _plugin(scenes.parent / "plugin")
    shared = scenes.parent / "shared"
    shared.mkdir()
    manifest.rename(shared / "one.yaml")
    manifest.symlink_to(shared / "one.yaml")
    monkeypatch.chdir(scenes.parent)
    given = Path("plugin") / FAKE.name if relative else manifest
    assert _run(scenes, given).status == "complete"


def test_an_error_names_the_manifest_path_as_it_was_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "bad.yaml").write_text("a: [", encoding="utf-8")
    with pytest.raises(ModelSpecError, match=r"^bad\.yaml: not valid YAML"):
        load_manifest(Path("bad.yaml"))


# -- --source ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("before", "now"), [(None, "fused"), ("fused", None)])
@pytest.mark.parametrize("cache", [True, False])
def test_force_with_another_source_gives_the_boxes_of_that_source(
    scenes: Path, two_source: Path, before: str | None, now: str | None, cache: bool
) -> None:
    _run(scenes, two_source, source=before)
    report = _run(scenes, two_source, source=now, force=True, cache=cache)
    assert _sources(scenes) == {now or "single"}
    assert report.cache_hits == 0
    assert _provenance(scenes)["source"] == (now or "single")


@pytest.mark.parametrize(("before", "now"), [(None, "fused"), ("fused", None)])
def test_another_source_without_force_is_refused_and_changes_nothing(
    scenes: Path, two_source: Path, before: str | None, now: str | None
) -> None:
    _run(scenes, two_source, source=before)
    files = _files(scenes)
    with pytest.raises(BatchError) as refused:
        _run(scenes, two_source, source=now)
    assert str(refused.value) == (
        f"run 'r1' was written with --source {before or 'single'}, and this run is asked with "
        f"--source {now or 'single'}. Use --force to run its scenes again with this source, or "
        "choose another --run-id"
    )
    assert _files(scenes) == files


def test_the_first_source_and_no_source_are_the_same_request(
    scenes: Path, two_source: Path
) -> None:
    _run(scenes, two_source)
    assert _run(scenes, two_source, source="single").skipped == ("coop", "coop2")
    assert _run(scenes, two_source, source="single", force=True).cache_hits == 2


def test_a_run_that_does_not_record_its_source_is_kept_only_without_a_source(
    scenes: Path, two_source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """As an earlier coperceive left it: neither run.json nor a cached scene names the source."""
    _run(scenes, two_source, source="fused")
    _edit_record(scenes, source=None)
    for path in _out(scenes).glob("r1/cache/*/*/*/*/result.json"):
        entry = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
        entry["options"].pop("run.source")
        path.write_text(json.dumps(entry), encoding="utf-8")
    message = "does not record which source its finished scenes were made with, and this run"
    with pytest.raises(BatchError, match=message):
        _run(scenes, two_source, source="fused")
    report = _run(scenes, two_source)
    assert report.source_unknown and not report.agents_unknown
    assert "source" not in _provenance(scenes)
    with pytest.raises(SystemExit):
        main(_argv(scenes, "--model", "default", manifest=two_source))
    err = capsys.readouterr().err
    assert "warning: run 'r1' does not record which source its finished scenes were made" in err
    # The cached boxes are of the other source, so they are never used.
    assert _run(scenes, two_source, force=True).cache_hits == 0
    assert _sources(scenes) == {"single"} and _provenance(scenes)["source"] == "single"


def test_a_model_with_one_source_needs_no_record_of_it(scenes: Path) -> None:
    """Its boxes can have no other source, so an earlier run and its cache stay usable."""
    _run(scenes)
    assert _provenance(scenes)["source"] == "single"
    for path in _out(scenes).glob("r1/cache/*/*/*/*/result.json"):
        assert "run.source" not in json.loads(path.read_text(encoding="utf-8"))["options"]
    _edit_record(scenes, source=None)
    report = _run(scenes, source="single")
    assert report.skipped == ("coop", "coop2") and not report.source_unknown
    assert _run(scenes, source="single", force=True).cache_hits == 2


def test_a_folder_with_scenes_of_two_sources_records_none(scenes: Path, two_source: Path) -> None:
    _run(scenes, two_source)
    _run(scenes, two_source, source="fused", force=True, scene_ids=("coop",))
    assert (_sources(scenes), _sources(scenes, scene="coop2")) == ({"fused"}, {"single"})
    assert "source" not in _provenance(scenes)
    with pytest.raises(BatchError, match="does not record which source"):
        _run(scenes, two_source, source="fused")


@pytest.mark.parametrize("force", [(), ("--force",)])
def test_a_slurm_job_for_another_source_is_refused_before_its_script_is_written(
    scenes: Path, two_source: Path, capsys: pytest.CaptureFixture[str], force: tuple[str, ...]
) -> None:
    _run(scenes, two_source)
    files = _files(scenes)
    more = ("--model", "default", *force)
    error = _refused(_slurm(scenes, "--source", "fused", *more, manifest=two_source), capsys)
    assert "was written with --source single, and this run is asked with --source fused" in error
    assert "A Slurm job replaces run.json, which also stands for the scenes already" in error
    assert _files(scenes) == files
    main(_slurm(scenes, "--source", "single", *more, manifest=two_source))
    assert (_out(scenes) / ".slurm" / "r1.sbatch").is_file()


# -- --option and --perturb --------------------------------------------------------------------

Request = dict[str, Any]
CHANGES: list[tuple[Request, Request, str, str]] = [
    ({}, {"options": {"extra": "true"}}, "with --option extra=false", "with --option extra=true"),
    ({}, {"perturb": FAULT}, "without --perturb", "with the faults seed=3, pose_noise_xy=0.5"),
    ({"perturb": FAULT}, {}, "with the faults seed=3, pose_noise_xy=0.5", "without --perturb"),
    (
        {"perturb": FAULT},
        {"perturb": AGENT_FAULT, "options": {"extra": "yes"}},
        "with --option extra=false and with the faults seed=3, pose_noise_xy=0.5",
        "with --option extra=true and with the faults seed=1, agents.uav.pose_offset_x=1.0",
    ),
]


@pytest.mark.parametrize(("before", "now", "written", "asked"), CHANGES)
def test_other_options_or_faults_without_force_are_refused_and_change_nothing(
    scenes: Path, before: Request, now: Request, written: str, asked: str
) -> None:
    _run(scenes, **before)
    files = _files(scenes)
    with pytest.raises(BatchError) as refused:
        _run(scenes, **now)
    assert str(refused.value) == (
        f"run 'r1' was written {written}, and this run is asked {asked}. Use --force to run its "
        "scenes again with these settings, or choose another --run-id"
    )
    assert _files(scenes) == files


@pytest.mark.parametrize(("before", "now"), [change[:2] for change in CHANGES])
def test_force_with_other_options_or_faults_gives_a_fresh_run_and_its_record(
    scenes: Path, before: Request, now: Request
) -> None:
    _run(scenes, **before)
    _run(scenes, run_id="fresh", **now)
    _run(scenes, force=True, **now)
    for scene_id in ("coop", "coop2"):
        boxes = read_boxes(_out(scenes), "r1", scene_id)
        assert boxes == read_boxes(_out(scenes), "fresh", scene_id)
    again, fresh = _provenance(scenes), _provenance(scenes, "fresh")
    for key in ("options", "perturbation", OTHER):
        assert again.get(key) == fresh.get(key)
    # The run's own copy of the spec is read when run.json names no fault: it goes with it.
    copies = [_out(scenes) / name / "perturbation.json" for name in ("r1", "fresh")]
    assert copies[0].is_file() == copies[1].is_file() == ("perturb" in now)


@pytest.mark.parametrize(
    ("model", "before", "now"),
    [
        ("known-answer", {"options": {"offset_m": "1"}}, {"options": {"offset_m": "1.0"}}),
        ("known-answer", {}, {"options": {"offset_m": "0", "scramble_labels": "off"}}),
        ("default", {"options": {"extra": "true"}}, {"options": {"extra": "yes"}}),
        ("default", {"perturb": FAULT}, {"perturb": "seed=3,pose_noise_xy=0.50"}),
        ("default", {"perturb": FAULT}, {"perturb": '{"pose_noise_xy": 0.5, "seed": 3}'}),
        # A job gets the spec as one short text, which keeps six digits of a number.
        ("default", {"perturb": "pose_noise_xy=0.123457"}, {"perturb": "pose_noise_xy=0.1234567"}),
    ],
)
def test_the_same_values_written_otherwise_go_on(
    scenes: Path, model: str, before: Request, now: Request
) -> None:
    _run(scenes, model=model, **before)
    assert _run(scenes, model=model, **now).skipped == ("coop", "coop2")


def test_a_run_goes_on_with_its_other_scenes_and_after_a_timeout(scenes: Path) -> None:
    same: Request = {"options": {"extra": "true"}, "perturb": FAULT}
    _run(scenes, scene_ids=("coop",), **same)
    stopped = _run(scenes, run_timeout_s=1e-6, **same)
    assert stopped.status == "partial" and stopped.skipped == ("coop",)
    report = _run(scenes, **same)
    assert (report.skipped, report.completed) == (("coop",), ("coop2",))
    # Other options for the scene that is left would also need a second record.
    with pytest.raises(BatchError, match="was written with --option extra=true and with the"):
        _run(scenes, scene_ids=("coop2",))


def _recorded_fault(scenes: Path) -> dict[str, object] | None:
    """The fault an evaluation takes the run for: run.json, else the folder's file."""
    return cast(Any, evaluation)._perturbation(_out(scenes), "r1")


def test_a_clean_run_recorded_over_a_faulted_one_is_repaired_with_force(scenes: Path) -> None:
    """As an earlier coperceive left it: a clean command skipped the scenes of a faulted run, so
    run.json names no fault and perturbation.json, the one sign of it, still does."""
    _run(scenes, perturb=FAULT)
    _edit_record(scenes, perturbation=None)
    files = _files(scenes)
    with pytest.raises(BatchError) as refused:
        _run(scenes)
    assert str(refused.value) == (
        "run 'r1' has a perturbation.json, but its run.json names no fault, so its finished "
        "scenes may have been made with the faults in that file, and this run is asked without "
        "--perturb. Use --force to run its scenes again with these settings, or choose another "
        "--run-id"
    )
    assert _files(scenes) == files
    # Some of the scenes: the other one may still be the faulted one, and is named.
    _run(scenes, force=True, scene_ids=("coop",))
    assert _provenance(scenes)[OTHER] == ["coop2"]
    _run(scenes, force=True)
    assert OTHER not in _provenance(scenes)
    assert not (_out(scenes) / "r1" / "perturbation.json").exists()
    assert _recorded_fault(scenes) is None
    assert _run(scenes).skipped == ("coop", "coop2")


def test_a_fault_spec_left_by_a_stopped_run_is_not_taken_for_the_next_runs(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Stopped before its first scene, a run with --perturb has written nothing else."""
    left = _out(scenes) / "r1" / "perturbation.json"
    left.parent.mkdir(parents=True)
    left.write_text(json.dumps(load_perturbation(FAULT).to_json()), encoding="utf-8")
    # A job copies its files over the folder and removes none.
    for force in ((), ("--force",)):
        error = _refused(_slurm(scenes, "--model", "default", *force), capsys)
        assert error == (
            "run 'r1' has a perturbation.json, left by an earlier command with faults, and this "
            "run is asked without --perturb. A Slurm job cannot remove that file, and its scenes "
            "would be taken for scenes with those faults. Choose another --run-id, or move "
            f"{left} away\n"
        )
    assert not (_out(scenes) / ".slurm").exists()
    main(_slurm(scenes, "--model", "default", "--perturb", FAULT))
    assert _run(scenes).status == "complete"
    assert not left.exists() and _recorded_fault(scenes) is None


def test_a_fault_spec_beside_imported_boxes_is_not_contradicted(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No model run wrote the boxes, so the file can be all that is known about them: a clean
    record beside it would be refused by the next command, and readers would take the file."""
    _run(scenes, perturb=FAULT)
    path = _out(scenes) / "r1" / "run.json"
    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    del document["provenance"]
    path.write_text(json.dumps(document), encoding="utf-8")
    files = _files(scenes)
    for command, way_out in ((_argv, "Use --force to run"), (_slurm, "Choose another --run-id")):
        error = _refused(command(scenes, "--model", "default"), capsys)
        assert (
            "run 'r1' has a perturbation.json and does not record how its finished scenes were "
            "made, so they may have been made with the faults in that file, and this run is "
            "asked without --perturb. "
        ) in error
        assert way_out in error
    assert _files(scenes) == files
    assert _recorded_fault(scenes) == load_perturbation(FAULT).to_json()
    _run(scenes, force=True)
    assert _recorded_fault(scenes) is None
    assert _run(scenes).skipped == ("coop", "coop2")


def test_a_job_that_only_skips_imported_boxes_is_not_recorded_as_their_maker(
    scenes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(scenes)
    path = _out(scenes) / "r1" / "run.json"
    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    del document["provenance"]
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setenv("SLURM_JOB_ID", "6000")
    monkeypatch.setenv("SLURM_ARRAY_JOB_ID", "6000")
    monkeypatch.setenv("SLURM_ARRAY_TASK_ID", "1")
    assert _run(scenes).skipped == ("coop", "coop2")
    after = _provenance(scenes)
    assert after["slurm_job_id"] is None and "slurm_array" not in after


@pytest.mark.parametrize("slurm", [False, True])
def test_another_model_on_a_finished_run_id_is_refused_and_changes_nothing(
    scenes: Path, capsys: pytest.CaptureFixture[str], slurm: bool
) -> None:
    """The scenes would be skipped and run.json would name a model that did not make them."""
    _run(scenes)
    files = _files(scenes)
    command = _slurm if slurm else _argv
    error = _refused(command(scenes, "--model", "known-answer"), capsys)
    assert error.startswith(
        "run 'r1' was written with --model default, and this run is asked with --model "
        "known-answer. "
    )
    assert _files(scenes) == files
    _run(scenes, model="known-answer", force=True, scene_ids=("coop",))
    after = _provenance(scenes)
    assert (after["model"], after[OTHER]) == ("known-answer", ["coop2"])


def test_a_run_goes_on_with_the_rounded_fault_that_a_job_recorded(scenes: Path) -> None:
    """A job gets the spec as a short text of six digits. Its scenes stay, so its record does."""
    _run(scenes, perturb="pose_noise_xy=0.123457", scene_ids=("coop",))
    recorded = _provenance(scenes)["perturbation"]
    file = _out(scenes) / "r1" / "perturbation.json"
    text = file.read_bytes()
    more_digits = "pose_noise_xy=0.1234567"
    assert _run(scenes, perturb=more_digits, scene_ids=("coop",)).skipped == ("coop",)
    assert (_provenance(scenes)["perturbation"], file.read_bytes()) == (recorded, text)
    # The scene that is left gets the same faults: there is one record for both.
    assert _run(scenes, perturb=more_digits).completed == ("coop2",)
    assert (_provenance(scenes)["perturbation"], file.read_bytes()) == (recorded, text)
    _run(scenes, run_id="fresh", perturb="pose_noise_xy=0.123457", scene_ids=("coop2",))
    inputs = [
        _out(scenes) / run_id / "perturbed" / "coop2" / "perturbation.json"
        for run_id in ("r1", "fresh")
    ]
    assert inputs[0].read_bytes() == inputs[1].read_bytes()
    _run(scenes, perturb=more_digits, force=True)
    assert _provenance(scenes)["perturbation"] == load_perturbation(more_digits).to_json()


@pytest.mark.parametrize(
    ("changes", "refused"),
    [
        # No usable options: as for imported boxes, which a command that names none may keep.
        ({"options": ["extra"]}, None),
        ({"checkpoint": "weights.pth"}, None),
        ({"perturbation": ["seed", 3]}, None),
        ({OTHER: [{"scene": "coop"}, ["coop"], 3]}, None),
        ({OTHER: {"coop": True}}, None),
        ({OTHER: [{"scene": "coop"}, "coop2"]}, "or repair: coop2. Use --force"),
        ({"agents": {"uav": 1}}, "was written with --agents"),
    ],
)
def test_a_record_of_the_wrong_type_is_refused_in_words_or_passed_over(
    scenes: Path, changes: dict[str, object], refused: str | None
) -> None:
    _run(scenes)
    _edit_record(scenes, **changes)
    if refused is None:
        assert _run(scenes).skipped == ("coop", "coop2")
    else:
        with pytest.raises(BatchError, match=refused):
            _run(scenes)


def test_a_run_with_no_finished_scene_takes_any_options(scenes: Path) -> None:
    assert _run(scenes, options={"misbehave": "bad-agent"}, perturb=FAULT).status == "partial"
    assert _run(scenes).completed == ("coop", "coop2")
    assert "perturbation" not in _provenance(scenes)
    assert not (_out(scenes) / "r1" / "perturbation.json").exists()


def test_an_option_the_manifest_gained_is_no_difference_at_its_default(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a job with --force meets it: a changed manifest is refused before this otherwise, by a
    job's plan too, because the job goes on with the finished scenes of the run folder."""
    manifest = _plugin(scenes.parent / "plugin")
    _run(scenes, manifest)
    _edit(manifest, {"options": {"added": {"type": "int", "default": 2}}})
    more = ("--model", "default", "--option")
    error = _refused(_slurm(scenes, *more, "added=2", manifest=manifest), capsys)
    assert "run 'r1' was written with manifest_sha256" in error and "use --force" in error
    assert not (_out(scenes) / ".slurm").exists()
    more = ("--model", "default", "--force", "--option")
    error = _refused(_slurm(scenes, *more, "added=3", manifest=manifest), capsys)
    assert "was written without --option added, and this run is asked with" in error
    assert "with --option added=3. A Slurm job" in error
    main(_slurm(scenes, *more, "added=2", manifest=manifest))
    assert (_out(scenes) / ".slurm" / "r1.sbatch").is_file()


def test_scenes_that_no_model_run_wrote_are_not_taken_for_a_run_with_options(scenes: Path) -> None:
    """Imported boxes: run.json has no provenance, so nothing says how they were made."""
    _run(scenes)
    path = _out(scenes) / "r1" / "run.json"
    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    del document["provenance"]
    path.write_text(json.dumps(document), encoding="utf-8")
    message = "does not record how its finished scenes were made, and this run is asked with"
    for request in ({"options": {"extra": "true"}}, {"perturb": FAULT}):
        with pytest.raises(BatchError, match=message):
            _run(scenes, **cast(Request, request))
    assert _run(scenes).skipped == ("coop", "coop2")


def test_a_checkpoint_is_compared_by_its_content(scenes: Path) -> None:
    """A job records the copy it read in its scratch folder, which is gone afterwards."""
    manifest = FAKE.with_name("model-checkpoint.yaml")
    ours, copy = scenes.parent / "weights.pth", scenes.parent / "scratch" / "weights.pth"
    ours.write_bytes(b"weights a\n")
    copy.parent.mkdir()
    shutil.copy2(ours, copy)
    _run(scenes, manifest, options={"checkpoint": str(copy)}, scene_ids=("coop",))
    recorded = _provenance(scenes)["checkpoint"]
    shutil.rmtree(copy.parent)

    named = {"checkpoint": str(ours)}
    assert _run(scenes, manifest, options=named, scene_ids=("coop",)).skipped == ("coop",)
    assert _provenance(scenes)["checkpoint"] == recorded  # nothing ran, so still that file
    report = _run(scenes, manifest, options=named)
    assert (report.skipped, report.completed) == (("coop",), ("coop2",))

    files = _files(scenes)
    ours.write_bytes(b"weights b\n")
    with pytest.raises(BatchError) as refused:
        _run(scenes, manifest, options=named)
    path = f"with --option checkpoint={ours} (MD5 "
    assert str(refused.value).count(path) == 2
    assert _files(scenes) == files
    assert _run(scenes, manifest, options=named, force=True).cache_hits == 0


def test_skipping_every_scene_keeps_what_the_plugin_reported(scenes: Path) -> None:
    """The checkpoint record of a job is a file in its scratch folder; the same command at home
    leaves the boxes as they are, so what was reported for them stays with the record."""
    manifest = _plugin(scenes.parent / "plugin", "model-checkpoint.yaml")
    worker = manifest.with_name("worker.py")
    text, plain = worker.read_text(encoding="utf-8"), '{"type": "configured", '
    assert text.count(plain) == 1
    said: dict[str, object] = {"eval_noise": "none", "trained_with_noise": {"loc_err": True}}
    reports = plain + "".join(f"{key!r}: {value!r}, " for key, value in said.items())
    worker.write_text(text.replace(plain, reports), encoding="utf-8")
    ours, copy = scenes.parent / "weights.pth", scenes.parent / "scratch" / "weights.pth"
    ours.write_bytes(b"weights a\n")
    copy.parent.mkdir()
    shutil.copy2(ours, copy)
    _run(scenes, manifest, options={"checkpoint": str(copy)})
    _edit_record(scenes, code_commit="0" * 40)
    said["code_commit"] = "0" * 40
    shutil.rmtree(copy.parent)
    for cache in (True, False):
        report = _run(scenes, manifest, options={"checkpoint": str(ours)}, cache=cache)
        assert report.skipped == ("coop", "coop2")
        after = _provenance(scenes)
        assert {key: after.get(key) for key in said} == said
        assert cast(dict[str, object], after["checkpoint"])["path"] == str(copy)


@pytest.mark.parametrize("force", [(), ("--force",)])
@pytest.mark.parametrize(
    ("request_", "said"),
    [
        (("--option", "extra=true"), "asked with --option extra=true"),
        (("--perturb", FAULT), "asked with the faults seed=3, pose_noise_xy=0.5"),
    ],
)
def test_a_slurm_job_with_other_settings_is_refused_before_its_script_is_written(
    scenes: Path,
    capsys: pytest.CaptureFixture[str],
    request_: tuple[str, ...],
    said: str,
    force: tuple[str, ...],
) -> None:
    _run(scenes)
    files = _files(scenes)
    more = ("--model", "default", "--scene-ids", "coop", *force)
    error = _refused(_slurm(scenes, *more, *request_), capsys)
    assert said in error and "--slurm refuses this with --force too" in error
    assert _files(scenes) == files
    main(_slurm(scenes, *more, "--option", "extra=false"))
    assert (_out(scenes) / ".slurm" / "r1.sbatch").is_file()


def test_a_slurm_job_with_another_repair_is_refused_before_its_script_is_written(
    scenes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(scenes, perturb=FAULT)
    more = ("--model", "default", "--perturb", FAULT, "--repair", BEV_GRID_SEARCH, "--force")
    error = _refused(_slurm(scenes, *more), capsys)
    assert "run 'r1' was written without --repair" in error
    assert "Choose another --run-id, or move" in error
    assert not (_out(scenes) / ".slurm").exists()


def _run_of_a_job_with_a_staged_checkpoint(scenes: Path) -> tuple[Path, Path]:
    """``coop2`` as a job computed it, whose own copy of the checkpoint is gone since; the
    manifest and the checkpoint file that the copy was made of."""
    manifest = FAKE.with_name("model-checkpoint.yaml")
    ours, copy = scenes.parent / "weights.pth", scenes.parent / "scratch" / "weights.pth"
    ours.write_bytes(b"weights a\n")
    copy.parent.mkdir()
    shutil.copy2(ours, copy)
    _run(scenes, manifest, options={"checkpoint": str(copy)}, scene_ids=("coop2",))
    shutil.rmtree(copy.parent)
    return manifest, ours


def test_a_stop_before_the_child_starts_keeps_the_record_of_the_finished_scenes(
    scenes: Path,
) -> None:
    """A job goes on with a run and is stopped while it still starts: the boxes that are there
    keep the checkpoint they were made with, so the run id can be asked for again."""
    manifest, ours = _run_of_a_job_with_a_staged_checkpoint(scenes)
    recorded = _provenance(scenes)["checkpoint"]

    options = RunOptions(model="default", options={"checkpoint": str(ours)})
    report = run_batch(
        load_manifest(manifest),
        scenes,
        _out(scenes),
        "r1",
        options,
        created_utc=CREATED,
        parent_env={"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(scenes.parent)},
        stops=[15],
    )
    assert report.stopped and report.completed == ()
    assert _provenance(scenes)["checkpoint"] == recorded
    assert _provenance(scenes)["completed_scenes"] == ["coop2"]
    again = _run(scenes, manifest, options={"checkpoint": str(ours)})
    assert (again.skipped, again.completed) == (("coop2",), ("coop",))


@pytest.mark.parametrize("step", ["PluginProcess.start", "_check_hello_checkpoint"])
def test_a_plugin_that_fails_to_start_keeps_the_record_of_the_finished_scenes(
    scenes: Path, step: str
) -> None:
    """The plugin does not start, or does not name its checkpoint: no scene was made with it, so
    the boxes that are there keep their record and the run id can be asked for again."""
    manifest, ours = _run_of_a_job_with_a_staged_checkpoint(scenes)
    before = _provenance(scenes)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RunnerError("protocol violation: synthetic")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(f"coperceive.models.batch.{step}", broken)
        report = _run(scenes, manifest, options={"checkpoint": str(ours)})
    assert (report.status, report.failed) == ("partial", ("coop",))
    after = _provenance(scenes)
    for key in ("checkpoint", "environment", "completed_scenes"):
        assert after[key] == before[key]
    again = _run(scenes, manifest, options={"checkpoint": str(ours)})
    assert (again.skipped, again.completed) == (("coop2",), ("coop",))


def test_a_resumed_run_whose_missing_scene_fails_is_not_called_finished(
    scenes: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(scenes, scene_ids=("coop",))

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RunnerError("the plugin is gone")

    monkeypatch.setattr("coperceive.models.batch.PluginProcess.start", broken)
    capsys.readouterr()
    with pytest.raises(SystemExit) as ended:
        main(_argv(scenes, "--model", "default"))
    error = capsys.readouterr().err
    assert ended.value.code == 3, error
    assert "run partial: plugin_error: the plugin is gone" in error
    assert "already has every selected scene" not in error


FORCED: list[Request] = [
    {"options": {"extra": "true"}},
    {"perturb": "pose_noise_xy=1,seed=3"},
    {"perturb": FAULT, "repair": RepairSelection(BEV_GRID_SEARCH, ())},
]


@pytest.mark.parametrize("now", FORCED)
def test_a_forced_run_of_some_scenes_names_those_it_left_as_they_were(
    scenes: Path, capsys: pytest.CaptureFixture[str], now: Request
) -> None:
    _run(scenes, perturb=FAULT)
    _run(scenes, force=True, scene_ids=("coop",), **now)
    assert _provenance(scenes)[OTHER] == ["coop2"]
    files = _files(scenes)
    with pytest.raises(BatchError) as refused:
        _run(scenes, **now)
    assert str(refused.value) == (
        "run 'r1' holds scenes that its run.json does not describe, kept from an earlier command "
        "with another model or other options, faults or repair: coop2. Use --force to run its "
        "scenes again with these settings, or choose another --run-id"
    )
    assert _files(scenes) == files
    # The scene that the record describes can be asked for, and the other stays named.
    assert _run(scenes, scene_ids=("coop",), **now).skipped == ("coop",)
    assert _provenance(scenes)[OTHER] == ["coop2"]
    if now == FORCED[0]:  # a job's run.json would name none
        error = _refused(
            _slurm(scenes, "--model", "default", "--scene-ids", "coop", "--option", "extra=true"),
            capsys,
        )
        assert "holds scenes that its run.json does not describe" in error
    _run(scenes, force=True, scene_ids=("coop2",), **now)
    assert OTHER not in _provenance(scenes)
    assert _run(scenes, **now).skipped == ("coop", "coop2")


def test_a_forced_scene_that_fails_is_named_as_made_with_the_earlier_settings(
    scenes: Path,
) -> None:
    _run(scenes)
    failed = _run(scenes, options={"misbehave": "bad-agent"}, force=True)
    assert failed.status == "partial"
    assert _provenance(scenes)[OTHER] == ["coop", "coop2"]
    with pytest.raises(BatchError, match="or repair: coop, coop2"):
        _run(scenes, options={"misbehave": "bad-agent"})


def _sweep(scenes: Path) -> tuple[str, BatchReport]:
    result = run_sweep(
        SweepOptions(
            manifest=load_manifest(FAKE),
            scenes=scenes,
            out=_out(scenes),
            run_id="sweep",
            grid=load_grid("pose_noise_xy: [0.1234567]"),
            evals=(default_eval(),),
            model="default",
        )
    )
    (cell,) = result.cells
    return cell.run_id, cell.report


def test_a_sweep_resumes_its_cells_and_refuses_one_written_otherwise(scenes: Path) -> None:
    cell, first = _sweep(scenes)
    assert first.completed == ("coop", "coop2")
    # As a job left it: the fault text on its command line keeps six digits.
    _run(scenes, run_id=cell, perturb="pose_noise_xy=0.123457,seed=0", force=True)
    again, report = _sweep(scenes)
    assert again == cell and report.skipped == ("coop", "coop2")
    _run(scenes, run_id=cell, perturb="pose_noise_xy=0.9,seed=0", force=True)
    with pytest.raises(BatchError, match="was written with the faults seed=0, pose_noise_xy=0.9"):
        _sweep(scenes)


# -- completed_scenes --------------------------------------------------------------------------


def test_completed_scenes_lists_the_finished_scenes_of_the_folder(scenes: Path) -> None:
    def done() -> object:
        return _provenance(scenes)["completed_scenes"]

    _run(scenes, scene_ids=("coop",))
    assert done() == ["coop"]
    _run(scenes, scene_ids=("coop",))  # every scene skipped
    assert done() == ["coop"]
    _run(scenes)  # one skipped, one run
    assert done() == ["coop", "coop2"]
    _run(scenes, scene_ids=("coop2",))
    assert done() == ["coop", "coop2"]


def test_completed_scenes_leaves_out_a_scene_that_failed(scenes: Path) -> None:
    _run(scenes, scene_ids=("coop",), options={"misbehave": "bad-agent"})
    assert _provenance(scenes)["completed_scenes"] == []
    _run(scenes)
    # Forced and failed: its boxes are the earlier ones, not this run's.
    _run(scenes, scene_ids=("coop",), options={"misbehave": "bad-agent"}, force=True)
    assert _provenance(scenes)["completed_scenes"] == ["coop2"]


# -- an empty --agents -------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["", ",", ",,"])
@pytest.mark.parametrize("slurm", [False, True])
def test_an_empty_agent_list_is_refused_before_anything_starts(
    scenes: Path, capsys: pytest.CaptureFixture[str], value: str, slurm: bool
) -> None:
    """The list ran no agent here, and in a job, whose script left it out, every agent."""
    command = _slurm if slurm else _argv
    error = _refused(command(scenes, "--model", "default", f"--agents={value}"), capsys)
    assert error == (
        "--agents names no agent. Give agent ids separated by commas, or leave --agents out to "
        "run every agent of a type the model takes\n"
    )
    assert not _out(scenes).exists()


def test_an_empty_name_between_two_agents_is_ignored(scenes: Path) -> None:
    main(_argv(scenes, "--model", "default", "--agents", "vehicle,,uav,"))
    assert _provenance(scenes)["agents"] == ["uav", "vehicle"]


def test_an_empty_agent_list_of_a_sweep_is_refused(
    scenes: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_child(*args: object, **kwargs: object) -> object:
        raise AssertionError("nothing may start")

    monkeypatch.setattr(batch.PluginProcess, "start", no_child)
    argv = ["robustness", "sweep", "pose_noise_xy: [0.5]", "--manifest", str(FAKE)]
    argv += ["--model", "default", "--scenes", str(scenes), "--out", str(_out(scenes))]
    assert "--agents names no agent" in _refused([*argv, "--agents", ","], capsys)
