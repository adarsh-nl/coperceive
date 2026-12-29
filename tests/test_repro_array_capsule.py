# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""The capsule of a run that was one task of a job array, and its rerun as a single job.

A small sweep and a small grid (two models, two faults) are planned as job arrays with the
command line, and a real ``bash`` runs every task of both as a scheduler would, over a
synthetic scene and synthetic checkpoints. The interpreter the jobs name is a stand-in that
notes its arguments and then starts this one, so the command each job ran is known exactly.
No scheduler is reached.
"""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import io
import json
import os
import shlex
import shutil
import socket
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import build_parser, main
from coperceive.models.array_jobs import read_array_cells, task_job
from coperceive.models.batch import _slurm_array
from coperceive.models.slurm import coperceive_root
from coperceive.repro.capsule import card_id, experiment_id
from coperceive.repro.capsule_export import _recorded_difference
from coperceive.repro.experiment import JobSpec
from coperceive.repro.export import check_card
from coperceive.repro.run_capsule import _missing
from coperceive.repro.scrub import leaks
from coperceive.robustness.spec import load_perturbation

from tests import test_experiment_grid as grids
from tests.sweep_array_support import sweep_argv
from tests.test_repro_capsule import _schema_problems, capsule

Json = dict[str, Any]
SWEEP = "pose_noise_xy: [0.0, 1.5]\nseeds: [7]"


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the leak scan reads from this machine."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")

    def home(_: type[Path]) -> Path:
        return Path("/home/zz9999")

    monkeypatch.setattr(Path, "home", classmethod(home))
    for name in ("USER", "LOGNAME"):
        monkeypatch.setenv(name, "zz9999")
    for name in ("SLURM_JOB_ID", "SLURM_ARRAY_JOB_ID", "SLURM_ARRAY_TASK_ID"):
        monkeypatch.delenv(name, raising=False)


@dataclass(frozen=True)
class Ran:
    """An array whose tasks all ran: its folders, its cells in task order and, for each, the
    ``model run`` arguments the task's own script gave."""

    kind: str
    array_id: str
    scenes: Path
    out: Path
    cells: tuple[str, ...]
    commands: tuple[Json, ...]
    paths: dict[str, str]


def _recorder(site: grids.Site) -> Path:
    """A stand-in interpreter: it writes its arguments to a file, then runs this one."""
    path = site.root / "recorder" / "python"
    path.parent.mkdir(exist_ok=True)
    log = shlex.quote(str(site.root / "argv.log"))
    note = f"printf '%s\\0' \"$@\" END >> {log}"
    text = f'#!/bin/sh\n{note}\nexec {shlex.quote(sys.executable)} "$@"\n'
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _model_run(site: grids.Site) -> Json:
    """The one ``model run`` command noted since the last call, parsed into its fields."""
    log = site.root / "argv.log"
    calls: list[list[str]] = [[]]
    for word in log.read_bytes().decode("utf-8").split("\0")[:-1]:
        if word == "END":
            calls.append([])
        else:
            calls[-1].append(word)
    log.unlink()
    (found,) = [call for call in calls if call[:4] == ["-m", "coperceive", "model", "run"]]
    return vars(build_parser().parse_args(found[2:]))


def _quiet(argv: list[str]) -> str:
    """Run a command that must succeed; returns what it said on stderr (its notes)."""
    printed, said = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(said):
        try:
            main(argv)
        except SystemExit as stop:
            assert not stop.code, (argv, said.getvalue())
    return said.getvalue()


def _put_number(out: Path, array_id: str, job_id: str | None) -> None:
    """Write the array's job number into its record, as a user who ran ``sbatch`` does."""
    path = out / ".slurm" / f"{array_id}.array.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**record, "job_id": job_id}), encoding="utf-8")


def _site(folder: Path, patch: pytest.MonkeyPatch) -> grids.Site:
    for name in ("PARTITION", "GRES", "CONSTRAINT", "SCRATCH_TEMPLATE"):
        patch.delenv(f"COPERCEIVE_SLURM_{name}", raising=False)
    site = grids.Site(folder.resolve())
    patch.setenv("PATH", str(site.bin))
    return site


def _run_all(
    site: grids.Site, kind: str, array_id: str, cells: list[str], paths: dict[str, str]
) -> Ran:
    commands: list[Json] = []
    for index in range(len(cells)):
        done = grids._run_task(site, site.out / ".slurm" / f"{array_id}.array.sbatch", index)
        assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
        commands.append(_model_run(site))
    return Ran(kind, array_id, site.scenes, site.out, tuple(cells), tuple(commands), paths)


def _bound(site: grids.Site, python: Path, manifest: Path) -> dict[str, str]:
    return {
        "manifest": str(manifest),
        "scenes": str(site.scenes),
        "out": str(site.out),
        "python": str(python),
        "logs": str(site.logs),
        "results": str(site.results),
        "coperceive": str(coperceive_root()),
    }


@pytest.fixture(scope="module")
def scratch() -> Iterator[str]:
    """The jobs' scratch template. A capsule holds its folder names, and pytest names its own
    temporary folder after the account, which the leak scan refuses, so it is not used."""
    with tempfile.TemporaryDirectory(prefix="array-") as folder:
        yield f"--slurm-scratch-template={folder}/$SLURM_JOB_ID"


@pytest.fixture(scope="module")
def grid(tmp_path_factory: pytest.TempPathFactory, scratch: str) -> Ran:
    """Models ``default`` and ``a`` by two agent limits, each model with its own checkpoint."""
    with pytest.MonkeyPatch.context() as patch:
        site = _site(tmp_path_factory.mktemp("grid"), patch)
        python = _recorder(site)
        file = grids._grid(site, [grids.MODELS, grids.AGENTS])
        given = grids._checkpoints(site, "default", "a")
        argv = grids._argv(site, file, *given, python=str(python))
        _quiet([*argv, scratch, "--submit", "--yes"])
        cells = [str(cell["run_id"]) for cell in grids._cells(site)]
        return _run_all(
            site, "grid", grids.GRID_ID, cells, _bound(site, python, grids.GRID_MANIFEST)
        )


@pytest.fixture(scope="module")
def sweep(tmp_path_factory: pytest.TempPathFactory, scratch: str) -> Ran:
    """Two pose-noise values with one seed, submitted by hand: the number is put into the
    record afterwards."""
    with pytest.MonkeyPatch.context() as patch:
        site = _site(tmp_path_factory.mktemp("sweep"), patch)
        python = _recorder(site)
        _quiet(sweep_argv(site.root, SWEEP, "--slurm-array", scratch, python=str(python)))
        _put_number(site.out, "job", "4242")
        cells = [cell.run_id for cell in read_array_cells(site.out, "job")]
        return _run_all(site, "sweep", "job", cells, _bound(site, python, grids.FAKE))


@pytest.fixture(params=["grid", "sweep"])
def ran(request: pytest.FixtureRequest) -> Ran:
    return cast(Ran, request.getfixturevalue(request.param))


@pytest.fixture
def copied(sweep: Ran, tmp_path: Path) -> Ran:
    """The sweep with a copy of its predictions folder that a test may change."""
    out = tmp_path / "out"
    shutil.copytree(sweep.out, out)
    return Ran(sweep.kind, sweep.array_id, sweep.scenes, out, sweep.cells, (), sweep.paths)


def _export_argv(ran: Ran, index: int, target: Path, *more: str) -> list[str]:
    argv = [
        *("repro", "export", ran.cells[index], "--capsule", "--root", str(ran.scenes)),
        *("--predictions", str(ran.out), "--out", str(target), *more),
    ]
    if ran.kind == "grid":  # the task loaded a copy in its scratch folder, which is gone
        run = json.loads((ran.out / ran.cells[index] / "run.json").read_text(encoding="utf-8"))
        key = str(run["provenance"]["model"])
        argv += ["--checkpoint", str(ran.out.parent / "ckpt" / key / f"{key}.zip")]
    return argv


def _export(ran: Ran, index: int, folder: Path, *more: str) -> tuple[Path, Json]:
    target = folder / f"cell-{index}.json"
    _quiet(_export_argv(ran, index, target, *more))
    return target, json.loads(target.read_text(encoding="utf-8"))


def _refused(ran: Ran, folder: Path, capsys: pytest.CaptureFixture[str], *more: str) -> str:
    target = folder / "refused.json"
    with pytest.raises(SystemExit) as stop:
        main(_export_argv(ran, 1, target, *more))
    assert stop.value.code == 1 and not target.exists()
    return capsys.readouterr().err


def _edit_run(ran: Ran, index: int, change: Callable[[Json], None]) -> None:
    path = ran.out / ran.cells[index] / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document["provenance"])
    path.write_text(json.dumps(document), encoding="utf-8")


# --- the capsule of a cell ------------------------------------------------------------------


def test_a_cells_capsule_holds_its_job_and_says_which_task_it_was(ran: Ran, tmp_path: Path) -> None:
    for index, cell in enumerate(ran.cells):
        _, card = _export(ran, index, tmp_path)
        assert check_card(card) == [] and _schema_problems(card) == []
        block = card["job"]["array"]
        assert (block["kind"], block["run_id"], block["task_index"]) == (
            ran.kind,
            ran.array_id,
            index,
        )
        assert (block["tasks"], block["job_id"]) == (len(ran.cells), "4242")
        script = ran.out / ".slurm" / f"{ran.array_id}.array.sbatch"
        assert block["script_sha256"] == hashlib.sha256(script.read_bytes()).hexdigest()
        assert card["job"]["script_sha256"] is None
        assert card["job"]["run_id"] == card["run"]["run_id"] == cell
        scheduler = {"kind": "slurm", "job_id": str(5000 + index), "array_task_id": index}
        assert card["run"]["scheduler"] == scheduler
        # Names only: no path, account, host or folder of the site.
        assert leaks(card) == []
        text = json.dumps(card)
        for secret in (str(ran.out), str(ran.scenes), "zz9999", "node042", str(coperceive_root())):
            assert secret not in text
        assert "test-partition" not in json.dumps(block)


def test_the_rerun_of_every_cell_gives_the_model_command_its_task_ran(
    ran: Ran, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both scripts are run by a real shell, and the arguments they gave ``model run`` are
    compared field by field; the rerun's boxes are the task's, byte for byte."""
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    site = object.__new__(grids.Site)
    site.root, site.out, site.scenes = ran.out.parent, ran.out, ran.scenes
    array_script = (ran.out / ".slurm" / f"{ran.array_id}.array.sbatch").read_bytes()
    for index, cell in enumerate(ran.cells):
        path, card = _export(ran, index, tmp_path)
        paths = dict(ran.paths)
        if ran.kind == "grid":
            key = str(card["job"]["model"])
            paths["option-checkpoint"] = str(ran.out.parent / "ckpt" / key / f"{key}.zip")
        binds = [word for item in paths.items() for word in ("--bind", "=".join(item))]
        said = _quiet(["repro", "rerun", str(path), *binds, "--run-id", f"{cell}-again"])
        assert f"was task {index} of the {len(ran.cells)} tasks of the job array" in said
        assert "submits no other cell" in said
        script = ran.out / ".slurm" / f"{cell}-again.sbatch"
        assert "#SBATCH --array" not in script.read_text(encoding="utf-8")
        job = json.loads(script.with_name(f"{cell}-again.job.json").read_text(encoding="utf-8"))
        assert "array" not in job  # the rerun is a job of its own
        done = grids._run_task(site, script, index)
        assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
        again, task = _model_run(site), dict(ran.commands[index])
        assert (task.pop("run_id"), again.pop("run_id")) == (cell, f"{cell}-again")
        # Measured by each job in whole seconds, not planned: the two may differ.
        for measured in (task.pop("staging_seconds"), again.pop("staging_seconds")):
            assert float(measured) >= 0
        assert again == task
        boxes = [ran.out / run / "coop" / "boxes.parquet" for run in (cell, f"{cell}-again")]
        assert boxes[0].read_bytes() == boxes[1].read_bytes()
    assert (ran.out / ".slurm" / f"{ran.array_id}.array.sbatch").read_bytes() == array_script


@pytest.mark.parametrize("job", [None, "6000"], ids=["outside Slurm", "in a job"])
def test_scoring_a_sweep_keeps_the_task_that_made_each_run(
    copied: Ran, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str | None
) -> None:
    """The sweep command without the Slurm flags scores the cells an array brought home and
    writes every run.json again. The runs stay the tasks', and a job spec left by an earlier
    per-cell emission is not taken for them."""
    if job is not None:
        monkeypatch.setenv("SLURM_JOB_ID", job)
    path = copied.out / copied.cells[1] / "run.json"
    before = json.loads(path.read_text(encoding="utf-8"))["provenance"]
    stale = task_job(read_array_cells(copied.out, "job")[1], "4242")
    assert stale is not None
    del stale["array"]
    stale_path = copied.out / ".slurm" / f"{copied.cells[1]}.job.json"
    stale_path.write_text(json.dumps(stale), encoding="utf-8")
    argv = ["robustness", "sweep", SWEEP, "--manifest", str(grids.FAKE), "--run-id", "job"]
    _quiet([*argv, "--scenes", str(copied.scenes), "--out", str(copied.out)])
    after = json.loads(path.read_text(encoding="utf-8"))["provenance"]
    assert after["frames_run"] == 0  # written again, and no model ran
    for key in ("slurm_job_id", "slurm_array", "completed_scenes"):
        assert after[key] == before[key]
    _, card = _export(copied, 1, tmp_path)
    assert card["job"]["array"]["task_index"] == 1 and card["job"]["array"]["job_id"] == "4242"
    scheduler = {"kind": "slurm", "job_id": "5001", "array_task_id": 1}
    assert card["run"]["scheduler"] == scheduler
    assert card["experiment"]["eval"]["config_sha256"] is not None


def test_one_file_keeps_the_job_specs_however_many_cells_there_are(ran: Ran) -> None:
    names = {path.name for path in (ran.out / ".slurm").glob(f"{ran.array_id}.array.*")}
    assert names == {
        f"{ran.array_id}.array.{suffix}"
        for suffix in ("sbatch", "tasks.txt", "scenes.txt", "jobs.jsonl", "json")
    }
    cells = read_array_cells(ran.out, ran.array_id)
    assert [cell.run_id for cell in cells] == list(ran.cells)
    assert all(cell.job is not None and cell.note == "" for cell in cells)


# --- which job spec is the task's -----------------------------------------------------------


def test_an_earlier_job_spec_of_the_same_cell_is_never_the_tasks(
    copied: Ran, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The sweep emitted once per cell leaves ``<cell>.job.json`` files behind."""
    cell = copied.cells[1]
    jobs = copied.out / ".slurm"
    first = json.loads((jobs / "job.array.jobs.jsonl").read_text(encoding="utf-8").splitlines()[2])
    stale = {**first["job"], "slurm": {**first["job"]["slurm"], "gres": "gpu:typea:1"}}
    del stale["array"]
    stale["script_sha256"] = "0" * 64
    (jobs / f"{cell}.job.json").write_text(json.dumps(stale), encoding="utf-8")
    _, card = _export(copied, 1, tmp_path)
    assert card["job"]["slurm"]["gres"] is None and card["job"]["array"]["task_index"] == 1
    # Given by hand it is refused, and without the array's file it is not taken either.
    error = _refused(copied, tmp_path, capsys, "--job-spec", str(jobs / f"{cell}.job.json"))
    assert "is not that of the job that made run" in error and "as task 1 of job array" in error
    (jobs / "job.array.jobs.jsonl").unlink()
    error = _refused(copied, tmp_path, capsys)
    assert "job.array.jobs.jsonl" in error and "--allow-no-job-spec" in error
    _, card = _export(copied, 1, tmp_path, "--allow-no-job-spec")
    assert card["job"] is None and card["run"]["scheduler"]["array_task_id"] == 1
    assert check_card(card) == []


def test_a_task_spec_given_by_hand_must_be_this_runs(
    copied: Ran, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``experiment fetch`` writes the task's job spec as ``job.json``; it is taken for its
    own run and for no other job array's."""
    own = task_job(read_array_cells(copied.out, "job")[1], "4242")
    assert own is not None
    path = copied.out / ".slurm" / "task.json"
    path.write_text(json.dumps(own), encoding="utf-8")
    _, card = _export(copied, 1, tmp_path, "--job-spec", str(path))
    assert card["job"]["array"] == own["array"]
    own["array"]["job_id"] = "4243"  # type: ignore[index]
    path.write_text(json.dumps(own), encoding="utf-8")
    assert "of job array 4242" in _refused(copied, tmp_path, capsys, "--job-spec", str(path))


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ("record", "was planned again since"),
        ("script", "written for another job.array.sbatch"),
        ("tasks", "written for another job.array.tasks.txt"),
        ("cut", "changed or cut short"),
        ("index", "the files describe another array"),
        ("other id", "its id is not a cell's"),
    ],
)
def test_files_that_are_not_the_arrays_are_refused(
    copied: Ran, tmp_path: Path, capsys: pytest.CaptureFixture[str], change: str, words: str
) -> None:
    folder = copied.out / ".slurm"
    if change == "record":
        record = json.loads((folder / "job.array.json").read_text(encoding="utf-8"))
        (folder / "job.array.json").write_text(json.dumps({**record, "job_id": "77"}), "utf-8")
    elif change in ("script", "tasks"):
        path = folder / ("job.array.sbatch" if change == "script" else "job.array.tasks.txt")
        path.write_bytes(path.read_bytes() + b"# edited\n")
    elif change == "cut":
        path = folder / "job.array.jobs.jsonl"
        path.write_bytes(path.read_bytes()[:-40])
    elif change == "index":
        _edit_run(copied, 1, lambda run: run["slurm_array"].update(task_id=0))
    else:
        run = copied.out / copied.cells[1]
        document = json.loads((run / "run.json").read_text(encoding="utf-8"))
        (run / "run.json").write_text(json.dumps({**document, "run_id": "mine"}), "utf-8")
        run.rename(copied.out / "mine")
        cells = (copied.cells[0], "mine")
        copied = Ran("sweep", "job", copied.scenes, copied.out, cells, (), copied.paths)
    error = _refused(copied, tmp_path, capsys)
    assert words in error and "Run the cell again" in error
    _, card = _export(copied, 1, tmp_path, "--allow-no-job-spec")
    assert card["job"] is None


@pytest.mark.parametrize("submitted", [True, False], ids=["by --submit", "by hand"])
def test_an_array_planned_again_after_it_ran_gives_its_runs_no_job(
    submitted: bool,
    scratch: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A grid's cells keep their run ids when it is planned again with another ``--option``,
    and all the array's files are replaced together."""
    site = _site(tmp_path, monkeypatch)
    file = grids._grid(site, [grids.AGENTS], grids._experiment("a"))

    def plan(value: str, *more: str) -> list[str]:
        given = [*grids._checkpoints(site, "a"), f"--option=misbehave={value}", scratch, *more]
        _quiet(grids._argv(site, file, *given, python=sys.executable))
        return [str(cell["run_id"]) for cell in grids._cells(site)]

    cells = plan("marker", *(("--submit", "--yes") if submitted else ()))
    done = grids._run_task(site, site.out / ".slurm" / "g1.array.sbatch", 1)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    ran = Ran("grid", "g1", site.scenes, site.out, tuple(cells), (), {})
    if not submitted:
        error = _refused(ran, tmp_path, capsys)
        assert "holds no job number" in error and '"job_id": "4242"' in error
        assert _missing(ran.out, cells[1], "store")["missing_reason"] == "no_job_spec"
        _put_number(site.out, "g1", "4242")
    assert _export(ran, 1, tmp_path)[1]["job"]["array"]["job_id"] == "4242"
    if submitted:  # the array has ended, and its record is deleted to plan the grid again
        (site.out / ".slurm" / "g1.array.json").unlink()
        error = _refused(ran, tmp_path, capsys)
        assert "There is no" in error and "deleted or not copied along" in error
    else:
        _put_number(site.out, "g1", None)
    assert plan("other") == cells
    assert "holds no job number" in _refused(ran, tmp_path, capsys)

    # The fetch of the grid takes the run and, by the same rule, writes no job spec.
    site.answer("sacct", ["4242_1|COMPLETED"])
    home = tmp_path / "home"
    fetch = ["experiment", "fetch", "g1", f"--out={site.out}", f"--to={home}", "--job-id=4242"]
    code, printed, error = grids._outcome(fetch, capsys)
    assert code == 0, error
    assert "no job.json is written for any cell" in printed and "holds no job number" in printed
    assert (home / cells[1] / "run.json").is_file()
    assert not (home / cells[1] / "job.json").exists()

    # With the number put into the wrong record, what the run recorded gives it away.
    _put_number(site.out, "g1", "4242")
    difference = "plans option misbehave as 'other', and the run had 'marker'"
    assert difference in _refused(ran, tmp_path, capsys)
    code, _, error = grids._outcome(fetch, capsys)
    assert code == 0 and "no job.json is written" in error and difference in error
    assert not (home / cells[1] / "job.json").exists()
    _, card = _export(ran, 1, tmp_path, "--allow-no-job-spec")
    assert card["job"] is None and check_card(card) == []


FAULT = "pose_noise_xy=1.5,seed=7"
PLANNED: Json = {
    "options": [
        {"name": "extra", "value": "yes"},
        {"name": "offset", "value": "0.50"},
        {"name": "note", "value": "a"},
        {"name": "checkpoint", "value": {"binding": "option-checkpoint"}},
    ],
    "perturbation": FAULT,
    "agents": ["b", "a"],
    "scene_ids": ["s1", "s2"],
}
RECORDED: Json = {
    "options": {"extra": True, "offset": 0.5, "note": "a", "checkpoint": "x.zip", "kept": 3},
    "perturbation": load_perturbation(FAULT).to_json(),
    "agents": ["a", "b"],
    "completed_scenes": ["s2", "s1"],
    "status": "complete",
}


def test_a_run_that_recorded_what_its_task_plans_is_the_tasks() -> None:
    assert _recorded_difference(PLANNED, RECORDED) is None
    # A run that stopped early has fewer scenes; one of an earlier coperceive no agents.
    stopped = {**RECORDED, "status": "partial", "completed_scenes": ["s2"]}
    del stopped["agents"]
    assert _recorded_difference(PLANNED, stopped) is None


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"options": {**RECORDED["options"], "extra": False}}, "option extra as 'yes'"),
        ({"options": {**RECORDED["options"], "offset": 0.25}}, "option offset as '0.50'"),
        ({"options": {**RECORDED["options"], "note": "b"}}, "the run had 'b'"),
        ({"options": {**RECORDED["options"], "config_overrides": "[1]"}}, "config_overrides as ''"),
        ({"perturbation": load_perturbation("seed=7").to_json()}, "the fault spec pose_noise"),
        ({"perturbation": None}, "the fault spec pose_noise"),
        ({"agents": None}, "the agents ['a', 'b'], and the run had None"),
        ({"completed_scenes": ["s1"]}, "scene s2 is in only one"),
        ({"completed_scenes": ["s1", "s3"], "status": "partial"}, "scene s3 is in only one"),
    ],
)
def test_a_run_that_recorded_something_else_is_not_the_tasks(change: Json, words: str) -> None:
    difference = _recorded_difference(PLANNED, {**RECORDED, **change})
    assert difference is not None and words in difference


@pytest.mark.parametrize(
    "change",
    [
        {"script_sha256": "0" * 64},
        {"task_index": 0},
        {"tasks": 3},
        {"run_id": "x"},
        {"job_id": "1"},
    ],
)
def test_a_job_spec_that_names_another_array_or_task_than_its_line_is_refused(
    copied: Ran, tmp_path: Path, capsys: pytest.CaptureFixture[str], change: Json
) -> None:
    path = copied.out / ".slurm" / "job.array.jobs.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    rows[2]["job"]["array"].update(change)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    assert "changed or cut short" in _refused(copied, tmp_path, capsys)


def test_a_run_that_does_not_say_whether_an_array_made_it_gets_no_job(
    copied: Ran, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run of an earlier coperceive: ``slurm_array`` is not in its ``run.json``."""
    _edit_run(copied, 1, lambda run: run.pop("slurm_array"))
    own = task_job(read_array_cells(copied.out, "job")[1], "4242")
    assert own is not None
    (copied.out / ".slurm" / f"{copied.cells[1]}.job.json").write_text(json.dumps(own), "utf-8")
    error = _refused(copied, tmp_path, capsys)
    assert "cannot be told whether the array or a job of its own made the run" in error
    # The same when the sweep was scored since, outside Slurm, by such a coperceive.
    _edit_run(copied, 1, lambda run: run.update(slurm_job_id=None))
    assert "cannot be told whether the array" in _refused(copied, tmp_path, capsys)
    _, card = _export(copied, 1, tmp_path, "--allow-no-job-spec")
    assert card["job"] is None and card["run"]["scheduler"]["array_task_id"] is None


def test_a_run_of_its_own_job_does_not_take_an_array_tasks_spec(
    copied: Ran, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _edit_run(copied, 1, lambda run: run.update(slurm_array=None))
    own = task_job(read_array_cells(copied.out, "job")[1], "4242")
    spec = copied.out / ".slurm" / f"{copied.cells[1]}.job.json"
    spec.write_text(json.dumps(own), encoding="utf-8")
    assert "was made by a job of its own" in _refused(copied, tmp_path, capsys)


def test_the_app_is_told_whether_a_cells_job_can_be_exported(copied: Ran) -> None:
    def reason() -> object:
        return _missing(copied.out, copied.cells[1], "store")["missing_reason"]

    assert reason() == "job_spec"
    (copied.out / ".slurm" / "job.array.jobs.jsonl").unlink()
    assert reason() == "no_job_spec"
    _edit_run(copied, 1, lambda run: run.pop("slurm_array"))
    assert reason() == "no_job_spec"


# --- the block's own checks -----------------------------------------------------------------


def _array_card(**changes: object) -> Json:
    """A synthetic capsule of task 2 of 4 of a sweep's array."""
    card = capsule()
    run_id = "sw1-0123456789"
    card["job"]["run_id"] = card["run"]["run_id"] = run_id
    card["job"]["script_sha256"] = None
    card["run"]["scheduler"]["array_task_id"] = 2
    block: Json = {"kind": "sweep", "run_id": "sw1", "task_index": 2, "tasks": 4}
    card["job"]["array"] = {**block, "job_id": "77", "script_sha256": "ab" * 32, **changes}
    return _sealed(card)


def _sealed(card: Json) -> Json:
    card["experiment"]["id"] = experiment_id(card["experiment"])
    card["id"] = card_id(card)
    return card


def test_the_block_is_kept_and_a_job_without_one_writes_no_key() -> None:
    card = _array_card()
    assert check_card(card) == [] and _schema_problems(card) == []
    assert JobSpec.from_json(card["job"]).to_json() == card["job"]
    plain = capsule()
    assert "array" not in JobSpec.from_json(plain["job"]).to_json()


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"task_index": 4}, "job.array.task_index"),
        ({"task_index": 1}, "run.scheduler.array_task_id"),
        ({"run_id": "sw2"}, "not a cell of the sweep sw2 that job.array names"),
        ({"tasks": 0}, "tasks"),
        ({"kind": "loop"}, "kind"),
        ({"job_id": "77_2"}, "job_id"),
        ({"script_sha256": None}, "script_sha256"),
        ({"host": "node042"}, "host"),
    ],
)
def test_a_block_that_does_not_fit_the_run_is_refused(changes: Json, field: str) -> None:
    problems = check_card(_array_card(**changes))
    assert any(field in problem for problem in problems), problems


def test_the_block_a_hash_and_the_task_number_must_agree() -> None:
    card = _array_card()
    card["job"]["script_sha256"] = "cd" * 32
    assert any("script_sha256" in problem for problem in check_card(_sealed(card)))
    card = _array_card()
    del card["job"]["array"]
    assert any("array" in problem for problem in check_card(_sealed(card)))
    card = _array_card()
    card["array"] = card["job"]["array"]  # there is no place for the block without a job
    card["job"] = None
    assert check_card(_sealed(card)) != []
    card = _array_card()
    card["job"]["array"]["job_id"] = "78"  # edited, its id left as it was
    assert any("id" in problem for problem in check_card(card))


def test_a_run_records_the_task_it_was() -> None:
    task = {"SLURM_ARRAY_JOB_ID": "4242", "SLURM_ARRAY_TASK_ID": "3"}
    assert _slurm_array(task) == {"job_id": "4242", "task_id": 3}
    assert _slurm_array({}) is None
    assert os.environ.get("SLURM_ARRAY_JOB_ID") is None
