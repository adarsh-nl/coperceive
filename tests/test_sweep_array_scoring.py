# SPDX-License-Identifier: Apache-2.0
"""Scoring a sweep whose job array is recorded: the sweep command without the Slurm flags.

The run ids of the cells are digests over the manifest and the options, so after an update of
the plugin's manifest the same command names other cells than the finished array. It must then
stop before a model starts, say what the array's record shows to be different, and leave every
file as it is. Cells that are the array's keep running here when their run did not come home.
``--force`` runs cells whose runs are complete, so it is held to the record too.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import cast

import pytest
from coperceive.adapters.ingest import coperceive_version
from coperceive.cli import main
from coperceive.models.slurm import SlurmError, read_array_task_map
from coperceive.robustness import sweep as sweep_module
from coperceive.robustness.array import read_array_record

from tests.fake_model_plugin import MANIFEST as FAKE
from tests.sweep_array_support import sweep_argv, write_coop

TWO_CELLS = "pose_noise_xy: [0.0, 1.0]"
THREE_CELLS = "pose_noise_xy: [0.0, 1.0, 2.0]"


@pytest.fixture(autouse=True)
def no_scheduler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No program is on the PATH, so nothing here can reach a scheduler."""
    folder = tmp_path / "empty-path"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The test's folder with the synthetic scene and a copy of the fake plugin, whose
    manifest a test can change as an update of the plugin does."""
    resolved = tmp_path.resolve()
    write_coop(resolved)
    ignored = shutil.ignore_patterns("__pycache__")
    shutil.copytree(FAKE.parent, resolved / "plugin", ignore=ignored)
    return resolved


def _manifest(root: Path) -> Path:
    return root / "plugin" / FAKE.name


def _emit(root: Path, definition: str = TWO_CELLS, *extra: str) -> list[str]:
    """Write the array of ``definition`` (nothing is submitted); the run ids of its tasks."""
    argv = sweep_argv(root, definition, "--slurm-array", *extra)
    argv[argv.index("--manifest") + 1] = str(_manifest(root))
    main(argv)
    text = (root / "out" / ".slurm" / "job.array.tasks.txt").read_text(encoding="utf-8")
    return [task.run_id for task in read_array_task_map(text)]


def _score(root: Path, definition: str = TWO_CELLS, *extra: str) -> int:
    """The same sweep without the Slurm flags; the exit code."""
    argv = ["robustness", "sweep", definition, "--manifest", str(_manifest(root))]
    argv += ["--scenes", str(root / "scenes"), "--out", str(root / "out"), "--run-id", "job"]
    try:
        main([*argv, *extra])
    except SystemExit as exit_:
        return int(cast(int, exit_.code))
    return 0


def _record_path(root: Path) -> Path:
    return root / "out" / ".slurm" / "job.array.json"


def _record(root: Path) -> dict[str, object]:
    return cast(dict[str, object], json.loads(_record_path(root).read_text(encoding="utf-8")))


def _files(root: Path) -> dict[str, bytes]:
    out = root / "out"
    return {
        str(path.relative_to(out)): path.read_bytes() for path in out.rglob("*") if path.is_file()
    }


def _update_plugin(root: Path) -> None:
    with _manifest(root).open("a", encoding="utf-8") as handle:
        handle.write("# a newer release of the plugin\n")


def _without_made_from(root: Path) -> None:
    """Make the record one that was written before ``made_from`` existed."""
    record = _record(root)
    del record["made_from"]
    _record_path(root).write_text(json.dumps(record), encoding="utf-8")


def _run_as_the_tasks_do(root: Path, checkpoint: Path) -> None:
    """Run every task of the written array as its job does, with the checkpoint staged into a
    scratch folder that is gone when the job has ended."""
    scratch = root / "scratch"
    scratch.mkdir()
    staged = scratch / checkpoint.name
    shutil.copy2(checkpoint, staged)
    text = (root / "out" / ".slurm" / "job.array.tasks.txt").read_text(encoding="utf-8")
    for task in read_array_task_map(text):
        argv = ["model", "run", "--manifest", str(_manifest(root)), "--run-id", task.run_id]
        argv += ["--scenes", str(root / "scenes"), "--out", str(root / "out")]
        main([*argv, "--option", f"checkpoint={staged}", *task.argv])
    shutil.rmtree(scratch)


def _refusal(root: Path, capsys: pytest.CaptureFixture[str], *args: str) -> str:
    """Score and require the refusal: exit 1, nothing printed as progress, no file written or
    changed; the refusal's text."""
    before = _files(root)
    folders = sorted(path.name for path in (root / "out").iterdir())
    capsys.readouterr()
    assert _score(root, *args) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert _files(root) == before
    assert sorted(path.name for path in (root / "out").iterdir()) == folders
    error = captured.err.splitlines()[-1]
    assert error.startswith("Nothing was run or scored. ")
    return error


def test_a_finished_array_is_not_run_again_after_the_plugin_was_updated(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_ids = _emit(root)
    assert _score(root) == 0  # the cells' runs, as the tasks bring them home
    original = _manifest(root).read_bytes()
    then = cast(dict[str, str], _record(root)["made_from"])["manifest_sha256"]

    _update_plugin(root)
    error = _refusal(root, capsys)
    assert "2 of the 2 cells of this command are not its tasks" in error
    assert str(_record_path(root)) in error and "on this machine" in error
    difference = error.split("What differs from the array: ")[1].split(". To score")[0]
    assert difference.startswith(f"the plugin's manifest file (sha256 {then[:12]} for the array, ")
    assert ";" not in difference  # the only thing that changed is the only thing named
    # What to do: the version of the array, another run id, or give the record up.
    assert "the same coperceive, plugin manifest, definition and options" in error
    assert "choose another --run-id" in error
    assert f"delete {_record_path(root)} once no task of the array is waiting or running" in error

    # With the array's own manifest the same command scores both cells without a model.
    _manifest(root).write_bytes(original)
    capsys.readouterr()
    assert _score(root) == 0
    captured = capsys.readouterr()
    assert captured.out.count("[0 run, 1 skipped, 0 cached]") == 2
    assert "no complete run" not in captured.err
    document = json.loads((root / "out" / "sweep.json").read_text(encoding="utf-8"))
    assert [cell["run_id"] for cell in document["cells"]] == run_ids


@pytest.mark.parametrize(
    ("extra", "named"),
    [
        (("--option", "extra=true"), "--option extra"),
        (("--model", "known-answer"), "the model (--model)"),
        (("--scene-ids", "coop"), "the scene ids (--scene-ids)"),
        (("--agents", "vehicle"), "the agents (--agents)"),
    ],
)
def test_the_refusal_names_the_option_that_changed(
    root: Path, capsys: pytest.CaptureFixture[str], extra: tuple[str, ...], named: str
) -> None:
    _emit(root)
    error = _refusal(root, capsys, TWO_CELLS, *extra)
    assert f"What differs from the array: {named}. To score" in error


def test_the_refusal_names_the_scenes_folder_and_another_version(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _emit(root)
    shutil.copytree(root / "scenes", root / "other")
    monkeypatch.setattr(sweep_module, "coperceive_version", lambda: "99.0.0")
    error = _refusal(root, capsys, TWO_CELLS, "--scenes", str(root / "other"))
    version = f"coperceive (version {coperceive_version()} for the array, 99.0.0 now)"
    assert f"array: {version}; the scenes folder (--scenes). To score" in error


def test_cells_the_definition_adds_are_refused_with_their_fault_values(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _emit(root)
    assert _score(root) == 0
    error = _refusal(root, capsys, THREE_CELLS)
    assert "1 of the 3 cells of this command are not its tasks" in error
    new = "no task has the fault values pose_noise_xy=2,seed=0"
    assert f"What differs from the array: {new}. To score" in error
    # The refusal's last way out: without the record the added cell runs here.
    _record_path(root).unlink()
    assert _score(root, THREE_CELLS) == 0
    assert capsys.readouterr().out.count("[1 run, 0 skipped, 0 cached]") == 1


def test_an_update_that_leaves_the_manifest_as_it_was_is_not_noticed(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The version of coperceive is no part of a run id: the finished cells are scored, with
    the coperceive that is installed now, and no model runs."""
    run_ids = _emit(root)
    assert _score(root) == 0
    monkeypatch.setattr(sweep_module, "coperceive_version", lambda: "99.0.0")
    capsys.readouterr()
    assert _score(root) == 0
    captured = capsys.readouterr()
    assert captured.out.count("[0 run, 1 skipped, 0 cached]") == 2
    assert "job array" not in captured.err
    document = json.loads((root / "out" / "sweep.json").read_text(encoding="utf-8"))
    assert [cell["run_id"] for cell in document["cells"]] == run_ids


def test_force_on_a_finished_array_runs_its_cells_only_after_a_warning(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--force`` writes complete runs again, and for the runs that jobs with a staged
    checkpoint brought home the cache has no answer: the model runs for them here."""
    _manifest(root).write_bytes(FAKE.with_name("model-checkpoint.yaml").read_bytes())
    checkpoint = root / "weights.bin"
    checkpoint.write_bytes(b"synthetic weights")
    option = ("--option", f"checkpoint={checkpoint}")
    _emit(root, TWO_CELLS, *option)
    _run_as_the_tasks_do(root, checkpoint)
    capsys.readouterr()
    assert _score(root, TWO_CELLS, *option) == 0
    captured = capsys.readouterr()
    assert captured.out.count("[0 run, 1 skipped, 0 cached]") == 2
    assert "job array" not in captured.err

    assert _score(root, TWO_CELLS, *option, "--force") == 0
    captured = capsys.readouterr()
    assert captured.out.count("[1 run, 0 skipped, 0 cached]") == 2
    warning = captured.err.splitlines()[-1]
    assert warning.startswith("warning: --force writes the 2 cells of this command again under ")
    assert "the model runs on this machine now for every scene the cache cannot answer" in warning
    assert "To only score the runs that are complete, stop this command and leave out" in warning
    assert f"the job array recorded in {_record_path(root)}" in warning
    assert "no complete run" not in warning


def test_force_does_not_run_a_finished_array_again_after_the_plugin_was_updated(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _emit(root)
    assert _score(root) == 0
    _update_plugin(root)
    error = _refusal(root, capsys, TWO_CELLS, "--force")
    assert "2 of the 2 cells of this command are not its tasks. --force writes every cell" in error
    assert "What differs from the array: the plugin's manifest file (sha256 " in error
    assert "To score the array's cells, leave out --force and run the sweep as the array" in error
    assert "no complete run" not in error


def test_force_is_refused_for_complete_cells_of_another_array(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Complete runs are no protection with ``--force``: the added cell has one, and the model
    would run for it again although the recorded array has no such task."""
    assert _score(root, THREE_CELLS) == 0
    _emit(root)
    error = _refusal(root, capsys, THREE_CELLS, "--force")
    assert "1 of the 3 cells of this command are not its tasks. --force" in error
    assert "no task has the fault values pose_noise_xy=2,seed=0. To score" in error


def test_force_without_a_recorded_array_is_as_before(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _score(root) == 0
    capsys.readouterr()
    assert _score(root, TWO_CELLS, "--force") == 0
    captured = capsys.readouterr()
    assert captured.out.count("[1 run, 0 skipped, 1 cached]") == 2
    assert "--force" not in captured.err and "job array" not in captured.err


@pytest.mark.parametrize(
    ("form", "flags"),
    [
        ((), "--slurm"),
        (("--slurm-array",), "--slurm, --slurm-array, --slurm-array-limit, --submit"),
    ],
)
def test_jobs_written_with_force_say_to_score_without_it(
    root: Path, capsys: pytest.CaptureFixture[str], form: tuple[str, ...], flags: str
) -> None:
    main(sweep_argv(root, TWO_CELLS, *form, "--force"))
    last = capsys.readouterr().out.splitlines()[-1]
    assert f"run the same command without {flags} and --force" in last


def test_a_grid_submitted_row_by_row_is_scored_as_one_sweep(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The record names the last row's cells only. The other row's runs are complete, so no
    model would run, and there is nothing to refuse."""
    for latency in (0, 1):
        row = f"{TWO_CELLS}\nlatency_frames: [{latency}]"
        _emit(root, row)
        assert _score(root, row) == 0
    capsys.readouterr()
    assert _score(root, f"{TWO_CELLS}\nlatency_frames: [0, 1]") == 0
    captured = capsys.readouterr()
    assert captured.out.count("[0 run, 1 skipped, 0 cached]") == 4
    document = json.loads((root / "out" / "sweep.json").read_text(encoding="utf-8"))
    assert "slurm_array" not in document


def test_a_record_that_does_not_say_what_its_cells_were_made_from_names_no_cause(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A record written before ``made_from`` existed: the refusal says what the task map
    holds, and that the rest is not recorded."""
    _emit(root)
    _without_made_from(root)
    _update_plugin(root)
    error = _refusal(root, capsys)
    assert "the fault values are the array's, and the record does not say which" in error
    assert "sha256" not in error


def test_an_older_record_never_hides_that_more_may_have_changed(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With cells the array has no task for, the refusal still says that the record does not
    know about the manifest and the options: when only such cells are refused, and when cells
    with the array's own fault values are refused beside them."""
    _emit(root)
    assert _score(root) == 0
    _without_made_from(root)
    new = "What differs from the array: no task has the fault values pose_noise_xy=2,seed=0; "

    error = _refusal(root, capsys, THREE_CELLS)
    assert "1 of the 3 cells" in error
    assert (
        f"{new}perhaps more (the record does not say whether the manifest, the model, the scenes "
        "or another option changed too). To score"
    ) in error

    _update_plugin(root)
    error = _refusal(root, capsys, THREE_CELLS)
    assert "3 of the 3 cells" in error
    assert (
        f"{new}the manifest, the model, the scenes or another option (the other 2 cells have "
        "fault values of the array, and the record does not say which of these changed). To score"
    ) in error


def test_a_cell_of_the_array_that_did_not_come_home_still_runs_here_with_a_warning(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_ids = _emit(root)
    assert _score(root) == 0
    shutil.rmtree(root / "out" / run_ids[1])
    capsys.readouterr()
    assert _score(root) == 0
    captured = capsys.readouterr()
    assert captured.out.count("[0 run, 1 skipped, 0 cached]") == 1
    assert captured.out.count("[1 run, 0 skipped, 0 cached]") == 1
    warning = captured.err.splitlines()[-1]
    assert warning.startswith("warning: 1 of the 2 cells of this command have no complete run")
    assert "the model runs for them on this machine now" in warning
    assert f"the job array recorded in {_record_path(root)}" in warning


def test_a_damaged_record_is_refused_only_when_a_model_would_run(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_ids = _emit(root)
    assert _score(root) == 0
    _record_path(root).write_text("{}", encoding="utf-8")
    assert _score(root) == 0  # every cell is complete: nothing would run
    shutil.rmtree(root / "out" / run_ids[0])
    assert "is not a coperceive-sweep-array version 1 record" in _refusal(root, capsys)


def test_the_record_keeps_what_the_cells_were_made_from_without_a_path(root: Path) -> None:
    _emit(root, TWO_CELLS, "--option", "misbehave=")
    made_from = cast(dict[str, str], _record(root)["made_from"])
    assert made_from["coperceive"] == coperceive_version()
    assert len(made_from["manifest_sha256"]) == 64 and "--option misbehave" in made_from
    assert str(root) not in _record_path(root).read_text(encoding="utf-8")
    read = read_array_record(root / "out", "job")
    assert read is not None and read.made_from == made_from
    assert "made_from" not in read.to_json()  # sweep.json repeats the fields it always did


@pytest.mark.parametrize("value", [None, [], "text", {"model": 1}])
def test_a_wrong_made_from_is_a_damaged_record(root: Path, value: object) -> None:
    _emit(root)
    record = {**_record(root), "made_from": value}
    _record_path(root).write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(SlurmError, match="is not a coperceive-sweep-array version 1 record"):
        read_array_record(root / "out", "job")


def test_a_cell_of_the_array_that_was_written_again_with_other_agents_is_not_scored(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The two rules together. The array's record holds the run ids, which are made from
    ``--agents``; what a cell's run.json says about its agents still counts. A complete cell is
    not run here, so the record has nothing against it, and the cell itself is refused."""
    run_ids = _emit(root)
    assert _score(root) == 0
    text = (root / "out" / ".slurm" / "job.array.tasks.txt").read_text(encoding="utf-8")
    task = read_array_task_map(text)[0]
    argv = ["model", "run", "--manifest", str(_manifest(root)), "--run-id", task.run_id]
    argv += ["--scenes", str(root / "scenes"), "--out", str(root / "out"), "--force"]
    main([*argv, "--agents", "vehicle", *task.argv])

    before = _files(root)
    capsys.readouterr()
    assert _score(root) == 1
    captured = capsys.readouterr()
    assert f'run {task.run_id!r} was written with --agents ["vehicle"]' in captured.err
    assert "this run is asked without --agents" in captured.err
    assert "the model runs" not in captured.err  # it is no missing cell: nothing is run for it
    assert _files(root) == before

    # Other agents for the whole sweep are other run ids: the array's record refuses those.
    error = _refusal(root, capsys, TWO_CELLS, "--agents", "vehicle")
    assert "What differs from the array: the agents (--agents). To score" in error

    # --force writes the array's cells again, says so first, and the sweep is whole again.
    capsys.readouterr()
    assert _score(root, TWO_CELLS, "--force") == 0
    assert "They are tasks of the job array recorded in" in capsys.readouterr().err
    record = json.loads((root / "out" / task.run_id / "run.json").read_text(encoding="utf-8"))
    assert record["provenance"]["agents"] is None
    document = json.loads((root / "out" / "sweep.json").read_text(encoding="utf-8"))
    assert [cell["run_id"] for cell in document["cells"]] == run_ids
