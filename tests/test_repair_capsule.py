# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""The repair method of a run in its job spec, its capsule and its rerun.

Each run is made here with the fake plugin on a synthetic scene: planned with ``model run
--slurm`` (nothing is submitted), run and scored on this machine, and exported as a capsule.
No value comes from a real run.
"""

from __future__ import annotations

import getpass
import json
import socket
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from coperceive.cli import main
from coperceive.code_state import CodeState
from coperceive.evaluation.predictions import read_run_meta
from coperceive.models.array_jobs import read_array_cells, task_job
from coperceive.models.slurm import coperceive_root
from coperceive.models.spec import load_manifest
from coperceive.repro import rerun
from coperceive.repro.capsule import card_id
from coperceive.repro.capsule_export import CapsuleRequest, export_capsule
from coperceive.repro.export import check_card, render_markdown
from coperceive.repro.run_capsule import read_run_capsule
from coperceive.repro.schema import ReproError
from coperceive.robustness.repair import BevGridSearch, RepairSelection
from coperceive.robustness.sweep import (
    SlurmSettings,
    SweepOptions,
    default_eval,
    load_grid,
    plan_slurm_array,
    write_slurm_array,
)
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.test_repair import ODD, _Echo, _register

RUN = "r1"
PYTHON = "/opt/venv/bin/python"
SCRATCH = "/scratch/$USER/$SLURM_JOB_ID"
FAULT = ("--perturb", "pose_noise_xy=0.5,seed=1")
# The options out of name order, one of them not in the method's own spelling of the number.
GIVEN = (("window_m", "1.6"), ("cell_m", "0.50"))
GRID = ("--repair=bev-grid-search", *(f"--repair-option={name}={value}" for name, value in GIVEN))
ECHO = ("--repair=echo-test", "--repair-option=window=2")
Json = dict[str, Any]


def _home(cls: type[Path]) -> Path:
    return Path("/home/zz9999")


@pytest.fixture(autouse=True)
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the leak scan reads from the machine it runs on."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", classmethod(_home))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")
    for name in ("SLURM_JOB_ID", "CUDA_VISIBLE_DEVICES"):
        monkeypatch.delenv(name, raising=False)


def _main_ok(argv: list[str]) -> None:
    try:
        main(argv)
    except SystemExit as exc:
        assert not exc.code, argv


def _command(root: Path, *more: str) -> list[str]:
    return [
        *("model", "run", "--manifest", str(FAKE), "--model", "default"),
        *("--scenes", str(root / "scenes"), "--out", str(root / "predictions")),
        *("--run-id", RUN, *more),
    ]


def _plan(root: Path, *more: str) -> Path:
    """Plan the run (its scene is written first) and return the path of its job spec."""
    if not (root / "scenes" / "coop").exists():
        write_scene(replace(cooperative_scene(), scene_id="coop"), root / "scenes" / "coop")
    slurm = (
        *("--slurm", "--slurm-partition", "test-partition", "--slurm-python", PYTHON),
        *("--slurm-logs", str(root / "logs"), "--slurm-results", str(root / "res")),
        *("--slurm-scratch-template", SCRATCH),
    )
    _main_ok(_command(root, *more, *slurm))
    return root / "predictions" / ".slurm" / f"{RUN}.job.json"


def _made(root: Path, *repair: str) -> Json:
    """The run, planned and then run here with the same words, and its capsule."""
    words = (*FAULT, *repair, "--evaluate")
    _plan(root, *words)
    _main_ok(_command(root, *words))
    return _exported(root)


def _exported(root: Path, **changes: Any) -> Json:
    request = CapsuleRequest(RUN, root / "scenes", root / "predictions")
    return json.loads(json.dumps(export_capsule(replace(request, **changes))))


def _read(path: Path) -> Json:
    return json.loads(path.read_text(encoding="utf-8"))


def _rows(pairs: tuple[tuple[str, str], ...]) -> list[Json]:
    return [{"name": name, "value": value} for name, value in pairs]


def _rerun(root: Path, capsule: Json, *more: str) -> None:
    path = root / "capsule.json"
    path.write_text(json.dumps(capsule), encoding="utf-8")
    paths = {
        "manifest": FAKE,
        "scenes": root / "scenes",
        "out": root / "predictions",
        "python": PYTHON,
        "logs": root / "logs",
        "results": root / "res",
        "coperceive": coperceive_root(),
    }
    binds = [word for name, where in paths.items() for word in ("--bind", f"{name}={where}")]
    main(["repro", "rerun", str(path), *binds, *more])


def _refusal(root: Path, capsule: Json, capsys: pytest.CaptureFixture[str], *more: str) -> str:
    """The message of a refused rerun, which writes no file."""
    folder = root / "predictions" / ".slurm"
    before = sorted(path.name for path in folder.iterdir())
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        _rerun(root, capsule, *more)
    assert stopped.value.code == 1
    assert sorted(path.name for path in folder.iterdir()) == before
    return capsys.readouterr().err


def test_a_repaired_runs_capsule_names_the_repair_and_its_rerun_writes_the_same_script(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsule = _made(tmp_path, *GRID)
    checked = BevGridSearch().check_options(dict(GIVEN))
    assert checked["cell_m"] != "0.50"  # so the two lists below differ in more than order
    assert capsule["job"]["repair"] == {
        "name": "bev-grid-search",
        "version": "1",
        "options": _rows(tuple(sorted(checked.items()))),
        "given": _rows(GIVEN),
    }
    provenance = read_run_meta(tmp_path / "predictions", RUN).provenance
    assert provenance is not None
    assert provenance["repair"] == {"name": "bev-grid-search", "version": "1", "options": checked}
    assert check_card(capsule) == []
    said = "went through the repair bev-grid-search (version 1, cell_m="
    assert said in render_markdown(capsule)

    script = tmp_path / "predictions" / ".slurm" / f"{RUN}.sbatch"
    planned = script.read_bytes()
    _rerun(tmp_path, capsule, "--run-id", RUN)
    assert script.read_bytes() == planned
    assert "records, byte for byte" in capsys.readouterr().out
    _rerun(tmp_path, capsule)
    again = script.with_name(f"{RUN}-rerun-1.sbatch").read_text(encoding="utf-8")
    assert again.replace(f"{RUN}-rerun-1", RUN) == planned.decode("utf-8")
    assert _read(script.with_name(f"{RUN}-rerun-1.job.json"))["repair"] == capsule["job"]["repair"]


def test_a_run_without_a_repair_has_no_key_for_one_and_no_name_to_accept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsule = _made(tmp_path)
    assert "repair" not in capsule["job"]
    assert "repair" not in render_markdown(capsule)
    message = _refusal(tmp_path, capsule, capsys, "--accept-changed", "repair")
    assert "--accept-changed repair: the capsule's job has no binding of that name" in message


def test_the_exporter_refuses_a_job_spec_that_names_another_repair_or_none(
    tmp_path: Path,
) -> None:
    capsule = _made(tmp_path, *GRID)
    path = tmp_path / "predictions" / ".slurm" / f"{RUN}.job.json"
    written = path.read_text(encoding="utf-8")
    recorded = "but run.json of r1 records the repair bev-grid-search version 1 \\(cell_m="

    def refused(change: Callable[[Json], object], expected: str) -> None:
        job = json.loads(written)
        change(job)
        path.write_text(json.dumps(job), encoding="utf-8")
        with pytest.raises(ReproError, match=expected):
            _exported(tmp_path)
        with pytest.raises(ReproError, match=expected):  # a spec that is there is always used
            _exported(tmp_path, allow_no_job_spec=True)

    refused(lambda job: job.pop("repair"), f"plans no repair, {recorded}")
    refused(
        lambda job: job["repair"].update(version="2"),
        f"plans the repair bev-grid-search version 2 .*{recorded}",
    )
    refused(lambda job: job["repair"].update(name="other"), f"plans the repair other .*{recorded}")
    refused(
        lambda job: job["repair"]["options"][0].update(value="9"),
        f"plans the repair bev-grid-search version 1 \\(cell_m=9.*{recorded}",
    )
    path.write_text(written, encoding="utf-8")
    assert _exported(tmp_path) == capsule

    path.unlink()
    with pytest.raises(ReproError, match="No job spec for run r1"):
        _exported(tmp_path)
    with pytest.raises(ReproError, match="made with --repair .*only the job block of a capsule"):
        _exported(tmp_path, allow_no_job_spec=True)
    # Nor is the flag offered for a task of a job array, whose files are not there.
    record = tmp_path / "predictions" / RUN / "run.json"
    recorded_run = record.read_text(encoding="utf-8")
    run = json.loads(recorded_run)
    run["provenance"]["slurm_array"] = {"job_id": "4242", "task_id": 0}
    record.write_text(json.dumps(run), encoding="utf-8")
    with pytest.raises(ReproError, match="made with --repair gets no capsule") as task:
        _exported(tmp_path)
    assert "--allow-no-job-spec" not in str(task.value)
    record.write_text(recorded_run, encoding="utf-8")
    # The viewer offers no command that the exporter would refuse.
    answer = read_run_capsule(tmp_path / "predictions", RUN)
    assert answer["state"] == "refused" and answer["command"] is None
    assert "made with --repair" in str(answer["problem"])
    # The folder can be a copy without the job spec, so it does not say that none exists.
    assert "Write it where the run was made" in str(answer["problem"])


def test_the_exporter_refuses_a_job_spec_with_a_repair_for_a_run_without_one(
    tmp_path: Path,
) -> None:
    path = _plan(tmp_path, *FAULT, *GRID)
    repaired = _read(path)["repair"]
    _made(tmp_path)
    path.write_text(json.dumps({**_read(path), "repair": repaired}), encoding="utf-8")
    with pytest.raises(ReproError, match="plans the repair .* of r1 records no repair, so"):
        _exported(tmp_path)


def test_a_rerun_holds_the_installed_method_to_the_one_the_run_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _register(monkeypatch, echo_test=_Echo)
    capsule = _made(tmp_path, *ECHO)

    _register(monkeypatch)  # the package is not installed here
    message = _refusal(tmp_path, capsule, capsys)
    assert "no repair method named 'echo-test'; known: bev-grid-search" in message
    assert "install the package that provides it" in message

    _register(monkeypatch, echo_test=replace(_Echo(), version="1"))
    message = _refusal(tmp_path, capsule, capsys)
    assert "job.repair.version is 0 in the capsule and 1 for the repair method" in message
    assert "job.repair.options" not in message
    # No file is bound for a repair, so the advice is not to bind another one.
    assert "The repair method installed here is not the one the capsule records: " in message
    assert "Install the version of the repair method's package that the run used, or" in message
    assert "--accept-changed repair to plan the job with the installed method;" in message
    assert "ound files" not in message and "Bind the files" not in message

    # A changed file beside it: both are named, each with what to do.
    later = json.loads(json.dumps(capsule))
    later["job"]["slurm"]["cpus"] += 1
    later["id"] = card_id(later)
    message = _refusal(tmp_path, later, capsys)
    assert "What is bound and installed here is not what the capsule records: " in message
    assert "job.slurm.cpus is " in message and "job.repair.version is 0" in message
    assert "Bind the files the job was planned with and install the version of " in message
    assert "--accept-changed manifest --accept-changed repair to plan the job with what" in message

    _rerun(tmp_path, capsule, "--accept-changed", "repair")
    folder = tmp_path / "predictions" / ".slurm"
    assert _read(folder / f"{RUN}-rerun-1.rerun.json")["accepted_changes"] == [
        {"binding": "repair", "field": "job.repair.version", "recorded": "0", "found": "1"}
    ]
    assert _read(folder / f"{RUN}-rerun-1.job.json")["repair"]["version"] == "1"


def test_another_commit_and_another_method_are_each_refused_and_can_both_be_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The bound tree is compared before the job is planned, the installed method after. The
    commit the run itself recorded refuses nothing: it is a note beside the two changes."""
    _register(monkeypatch, echo_test=_Echo)
    capsule = _made(tmp_path, *ECHO)
    capsule["job"]["renderer"]["coperceive_commit"] = "a" * 40
    capsule["run"]["code"].update(coperceive_commit="a" * 40, coperceive_changed=False)
    capsule["id"] = card_id(capsule)
    _register(monkeypatch, echo_test=replace(_Echo(), version="1"))

    def tree_code(_root: Path) -> CodeState:
        return CodeState("b" * 40, False)

    monkeypatch.setattr(rerun, "tree_code", tree_code)

    for accepted in ((), ("--accept-changed", "repair")):
        message = _refusal(tmp_path, capsule, capsys, *accepted)
        assert "The bound files are not the ones the capsule records: job.renderer." in message
        assert "Bind the files the job was planned with, or pass --accept-changed cop" in message
        assert "job.repair" not in message and "repair method" not in message
    message = _refusal(tmp_path, capsule, capsys, "--accept-changed", "coperceive")
    assert "The repair method installed here is not the one the capsule records: job.re" in message
    assert "or pass --accept-changed repair to plan the job with the installed method;" in message
    assert "job.renderer" not in message

    _rerun(tmp_path, capsule, "--accept-changed", "coperceive", "--accept-changed", "repair")
    record = _read(tmp_path / "predictions" / ".slurm" / f"{RUN}-rerun-1.rerun.json")
    fields = [change["field"] for change in record["accepted_changes"]]
    assert fields == ["job.renderer.coperceive_commit", "job.repair.version"]
    (note,) = record["notes"]
    assert f"at commit {'a' * 40}" in note and f"is at commit {'b' * 40}" in note


class _Mapped(_Echo):
    """The method in a version that adds a path to its options."""

    def check_options(self, options: Mapping[str, str]) -> dict[str, str]:
        return {**options, "map": "/data/lab/map.bin"}


def test_the_rerun_record_leaves_out_a_path_that_a_changed_method_adds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(monkeypatch, echo_test=_Echo)
    capsule = _made(tmp_path, *ECHO)
    _register(monkeypatch, echo_test=_Mapped)
    _rerun(tmp_path, capsule, "--accept-changed", "repair")
    record = tmp_path / "predictions" / ".slurm" / f"{RUN}-rerun-1.rerun.json"
    assert _read(record)["accepted_changes"] == [
        {
            "binding": "repair",
            "field": "job.repair.options",
            "recorded": {"window": "2"},
            "found": {"window": "2", "map": None},
        }
    ]
    assert "/data/lab" not in record.read_text(encoding="utf-8")


def _no_faults(card: Json) -> None:
    card["job"]["perturbation"] = None


def _twice(key: str) -> Callable[[Json], None]:
    def change(card: Json) -> None:
        rows = card["job"]["repair"][key]
        rows.append({**rows[0], "value": "other"})

    return change


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_no_faults, "job.repair names a repair method, but job.perturbation is null"),
        (_twice("options"), "job.repair.options lists the option window more than once"),
        (_twice("given"), "job.repair.given lists the option window more than once"),
    ],
)
def test_the_checker_refuses_a_repair_that_no_command_line_gives(
    change: Callable[[Json], None],
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register(monkeypatch, echo_test=_Echo)
    card = _made(tmp_path, *ECHO)
    assert check_card(card) == []
    change(card)
    card["id"] = card_id(card)
    (problem,) = check_card(card)
    assert expected in problem


def test_a_repair_option_the_format_cannot_hold_gives_no_job_spec_and_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _register(monkeypatch, echo_test=_Echo)
    path = _plan(tmp_path, *FAULT, "--repair=echo-test", "--repair-option=map=/data/lab/map.bin")
    assert not path.exists() and path.with_name(f"{RUN}.sbatch").is_file()
    printed = capsys.readouterr().out
    assert f"no {RUN}.job.json written: repair option map is '/data/lab/map.bin'" in printed
    # The exporter refuses this run, so the line does not promise a capsule without a job.
    assert "; no capsule of this run can be written: a capsule takes the repair from " in printed
    assert f"from {RUN}.job.json. To get one, change that value and plan again." in printed
    assert "only a capsule of this run" not in printed


def test_each_cell_of_a_repaired_sweeps_job_array_has_the_repair_in_its_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(monkeypatch, echo_test=_Echo)
    write_scene(replace(cooperative_scene(), scene_id="coop"), tmp_path / "scenes" / "coop")
    options = SweepOptions(
        manifest=load_manifest(FAKE),
        scenes=tmp_path / "scenes",
        out=tmp_path / "sweep",
        run_id="sweep",
        grid=load_grid("pose_noise_xy: [0.0, 0.5]\nseeds: [1]"),
        evals=(default_eval(),),
        model="default",
        slurm=SlurmSettings(
            python=Path(PYTHON),
            logs_dir=tmp_path / "logs",
            results_dir=tmp_path / "results",
            partition="test-partition",
            scratch_template=SCRATCH,
            array_limit=2,
        ),
        repair=RepairSelection("echo-test", ODD),
    )
    write_slurm_array(options, plan_slurm_array(options))
    cells = read_array_cells(tmp_path / "sweep", "sweep")
    assert len(cells) == 2
    for cell in cells:
        job = task_job(cell, "4242")
        assert job is not None, cell.note
        assert job["repair"] == {
            "name": "echo-test",
            "version": "0",
            "options": _rows(tuple(sorted(ODD))),
            "given": _rows(ODD),
        }
