# SPDX-License-Identifier: Apache-2.0
"""``coperceive experiment train``, the training block of the experiment and run formats, and
``experiment fetch`` of a training.

The plugin is the tests' fake trainer; ``sbatch``, ``squeue``, ``sacct`` and ``scancel`` are
fakes on ``PATH`` that record how they were called. Nothing here reaches a scheduler, and every
value is invented.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from coperceive import code_state
from coperceive.cli import main
from coperceive.code_state import CodeState
from coperceive.models import experiment_train
from coperceive.models.experiment_train import model_train_argv, override_text
from coperceive.models.spec import load_manifest, manifest_sha256
from coperceive.repro.capsule import (
    capsule_problems,
    card_id,
    experiment_id,
    training_problems,
)
from coperceive.repro.experiment import Experiment, Override, RunRecord
from coperceive.repro.schema import validate_card, validate_experiment, validate_run

from tests.fake_trainer import MANIFEST as FAKE
from tests.test_repro_capsule import capsule

REPO = Path(__file__).resolve().parents[1]
CASES: dict[str, Any] = json.loads(
    (REPO / "tests" / "fixtures" / "plan_parity" / "train_cases.json").read_text(encoding="utf-8")
)
SCRATCH = "/scratch/$USER/$SLURM_JOB_ID"
JOB_ID = "5151"
SAME = "same job as: coperceive model train "
PLAIN = {"epochs": 2, "seed": None, "resume": False}
_FLAGS = {
    "slurm_time": "--slurm-time",
    "slurm_gres": "--slurm-gres",
    "slurm_constraint": "--slurm-constraint",
}


@pytest.fixture(autouse=True)
def _site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No Slurm setting of this machine reaches a test; fake scheduler commands on PATH."""
    for name in ("PARTITION", "GRES", "CONSTRAINT", "SCRATCH_TEMPLATE"):
        monkeypatch.delenv(f"COPERCEIVE_SLURM_{name}", raising=False)
    fake = tmp_path / "bin"
    fake.mkdir()
    calls = shlex.quote(str(tmp_path / "calls.txt"))
    record = f'echo "$(basename "$0") $*" >> {calls}\n'
    for name, body in (
        ("sbatch", f"echo 'Submitted batch job {JOB_ID}'"),
        ("squeue", 'printf "%s" "$FAKE_SQUEUE"'),
        ("sacct", 'printf "%s" "$FAKE_SACCT"'),
        ("scancel", ":"),
    ):
        (fake / name).write_text(f"#!/bin/bash\n{record}{body}\n", encoding="utf-8")
        (fake / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_SQUEUE", "")
    monkeypatch.setenv("FAKE_SACCT", "")


def _calls(tmp_path: Path) -> list[str]:
    path = tmp_path / "calls.txt"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _experiment(
    train: Mapping[str, object] | None = PLAIN,
    *,
    overrides: Sequence[Mapping[str, object]] = (),
    checkpoint: Mapping[str, object] | None = None,
    **blocks: Mapping[str, object] | None,
) -> dict[str, object]:
    body: dict[str, Any] = {
        "dataset": {"id": None, "version": None, "manifest_sha256": None, "adapter": None},
        "split": {
            "name": None,
            "scene_count": None,
            "scene_ids": None,
            "scene_ids_sha256": None,
            "listing_sha256": None,
        },
        "model": {
            "plugin": "faketrain",
            "plugin_version": None,
            "key": "default",
            "manifest_sha256": None,
            "code": None,
        },
        "checkpoint": {"file_name": None, "sha256": None, "md5": None, "size_bytes": None},
        "config": {"base_sha256": None, "overrides": list(overrides)},
        "eval": {"preset": None, "protocol": None, "config_sha256": None},
        "fault": None,
        "seeds": {"fault": None, "model": None},
        "train": None if train is None else dict(train),
    }
    if checkpoint is not None:
        body["checkpoint"] = {**body["checkpoint"], **checkpoint}
    for name, value in blocks.items():
        if name == "fault" or value is None:
            body[name] = value
        else:
            body[name] = {**body[name], **value}
    if body["train"] is None:
        del body["train"]
    return {**body, "id": experiment_id(body)}


def _paths(tmp_path: Path, logical: Mapping[str, str]) -> dict[str, Path]:
    """The case's logical paths under ``tmp_path``, with the config, data folders, a resume
    checkpoint and a plugin interpreter made."""
    paths = {name: tmp_path / "site" / value.lstrip("/") for name, value in logical.items()}
    paths["config"].parent.mkdir(parents=True, exist_ok=True)
    paths["config"].write_text("iterations=2\nscores=0.5,0.9,0.7,0.8\n", encoding="utf-8")
    for name in ("train_root", "validate_root"):
        paths[name].mkdir(parents=True, exist_ok=True)
        (paths[name] / "frame.txt").write_text(name, encoding="utf-8")
    if "resume_from" in paths:
        paths["resume_from"].parent.mkdir(parents=True, exist_ok=True)
        paths["resume_from"].write_bytes(b"x" * 20)
    if "plugin_python" in paths:
        paths["plugin_python"].parent.mkdir(parents=True, exist_ok=True)
        paths["plugin_python"].write_text("#!/bin/sh\n", encoding="utf-8")
        paths["plugin_python"].chmod(0o755)
    paths["logs"] = tmp_path / "site" / "logs"
    return paths


def _write(tmp_path: Path, experiment: Mapping[str, object]) -> Path:
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(experiment), encoding="utf-8")
    return path


def _train_argv(
    path: Path, paths: Mapping[str, Path], *extra: str, run_id: str = "r1"
) -> list[str]:
    binds = [f"--bind=manifest={FAKE}"]
    binds += [f"--bind={name}={value}" for name, value in paths.items()]
    return [
        "experiment",
        "train",
        str(path),
        *binds,
        f"--run-id={run_id}",
        "--slurm-partition=test-partition",
        f"--slurm-scratch-template={SCRATCH}",
        *extra,
    ]


def _plain(tmp_path: Path, **changes: Any) -> tuple[Path, dict[str, Path]]:
    case = next(item for item in CASES["cases"] if item["name"] == "plain")
    paths = _paths(tmp_path, case["paths"])
    return _write(tmp_path, _experiment(**changes)), paths


def _refused(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 1
    return capsys.readouterr().err


# -- the job is model train's job ------------------------------------------------------------


@pytest.mark.parametrize("name", [case["name"] for case in CASES["cases"]])
def test_the_training_job_is_the_one_model_train_writes(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Plan parity, command line side: the script experiment train writes equals, byte for
    byte, the one model train --slurm writes for the same request typed by hand, and the
    printed 'same job as' line, run again, writes it once more."""
    case = next(item for item in CASES["cases"] if item["name"] == name)
    paths = _paths(tmp_path, case["paths"])
    experiment = _experiment(
        case["train"], overrides=case["overrides"], checkpoint=case.get("checkpoint")
    )
    flags = [f"{_FLAGS[key]}={value}" for key, value in case["slurm"].items()]
    flags += [f"--option={item}" for item in case["options"]]
    flags += ["--stage-data"] if case["stage_data"] else []
    main(_train_argv(_write(tmp_path, experiment), paths, *flags))
    printed = capsys.readouterr().out
    script = paths["out"] / ".slurm" / "r1.train.sbatch"
    first = script.read_bytes()
    script.unlink()
    by_hand = ["model", "train", "--manifest", str(FAKE), "--model", "default"]
    by_hand += ["--out", str(paths["out"]), "--run-id", "r1", "--slurm"]
    for key in ("config", "train_root", "validate_root", "resume_from", "plugin_python", "logs"):
        flag = {"logs": "--slurm-logs"}.get(key, "--" + key.replace("_", "-"))
        by_hand += [flag, str(paths[key])] if key in paths else []
    if case["train"]["epochs"] is not None:
        by_hand += ["--epochs", str(case["train"]["epochs"])]
    if case["train"]["seed"] is not None:
        by_hand += ["--seed", str(case["train"]["seed"])]
    for item in case["overrides"]:
        by_hand += ["--override", override_text(Override(tuple(item["path"]), item["value"]))]
    by_hand += ["--slurm-partition", "test-partition", "--slurm-scratch-template", SCRATCH]
    main(by_hand + flags)
    typed = capsys.readouterr().out
    assert script.read_bytes() == first
    # After the experiment's own lines, experiment train prints what model train prints.
    lines = printed.splitlines(keepends=True)
    same = next(index for index, line in enumerate(lines) if line.startswith(SAME))
    assert "".join(lines[same + 1 :]) == typed
    assert lines[0] == f"experiment {experiment['id']}\n"
    script.unlink()
    main(["model", "train", *shlex.split(lines[same].removeprefix(SAME))])
    assert script.read_bytes() == first
    assert _calls(tmp_path) == []  # nothing was submitted


def test_overrides_become_model_train_values_in_order() -> None:
    assert override_text(Override(("schedule", "rate"), 0.5)) == "schedule.rate=0.5"
    assert override_text(Override(("schedule", "rate"), 1e-05)) == "schedule.rate=1e-05"
    assert override_text(Override(("a", "b", "c"), 3)) == "a.b.c=3"
    assert override_text(Override(("a", "on"), False)) == "a.on=false"
    experiment = Experiment.from_json(
        _experiment(
            overrides=[
                {"path": ["schedule", "b"], "value": 2},
                {"path": ["schedule", "a"], "value": True},
            ]
        )
    )
    argv = model_train_argv(experiment, {"out": Path("/runs")}, run_id="r1")
    assert [word for word in argv if word.startswith("--override=")] == [
        "--override=schedule.b=2",
        "--override=schedule.a=true",
    ]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"path": ["schedule", "name"], "value": "fast"}, "a number, true or false"),
        ({"path": ["schedule", "steps"], "value": [1, 2]}, "a number, true or false"),
        ({"path": ["schedule"], "value": 1}, "a section and a key below it"),
        ({"path": ["schedule.rate", "x"], "value": 1}, "letters, digits and '_'"),
    ],
)
def test_an_override_a_training_cannot_take_is_refused(
    override: Mapping[str, object],
    message: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path, paths = _plain(tmp_path, overrides=[override])
    assert message in _refused(_train_argv(path, paths, "--slurm-time=01:00:00"), capsys)
    assert not (paths["out"] / ".slurm").exists()


def test_the_option_of_an_evaluations_overrides_is_refused_with_where_to_write_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``config_overrides`` changes a checkpoint's config for a model run; a training takes
    its overrides from the experiment file, and this command has no ``--override`` to name."""
    path, paths = _plain(tmp_path)
    given = '--option=config_overrides=[{"path":["schedule","rate"],"value":0.5}]'
    error = _refused(_train_argv(path, paths, "--slurm-time=01:00:00", given), capsys)
    assert "into the experiment file's config.overrides" in error and "--override" not in error
    assert not (paths["out"] / ".slurm").exists()


# -- refusals before anything is written -------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"train": None}, "has no train block"),
        ({"eval": {"protocol": "default"}}, "a training job scores nothing"),
        ({"seeds": {"fault": 3}}, "a training job injects no fault"),
        ({"train": {"epochs": 2, "seed": None, "resume": True}}, "names none"),
        ({"checkpoint": {"file_name": "ckpt-1.bin"}}, "train.resume is false"),
    ],
)
def test_an_experiment_that_breaks_a_rule_of_a_training_is_refused(
    changes: dict[str, Any], message: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path, **changes)
    assert message in _refused(_train_argv(path, paths, "--slurm-time=01:00:00"), capsys)
    assert not (paths["out"] / ".slurm").exists()


@pytest.mark.parametrize("command", ["plan", "submit"])
def test_experiment_plan_and_submit_refuse_a_training(
    command: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Plan parity, a refusal: the command line refuses the case's training with exactly the
    text the app's evaluation planner refuses it with (src-tauri/src/experiment_plan.rs)."""
    (case,) = CASES["refusals"]
    path, paths = _plain(tmp_path, train=case["train"])
    argv = ["experiment", command, str(path), f"--bind=scenes={tmp_path}"]
    argv += [f"--bind=out={paths['out']}", "--run-id=r1"]
    argv += ["--yes"] if command == "submit" else []
    assert _refused(argv, capsys) == case["refused"] + "\n"
    assert "Plan it with 'coperceive experiment train'" in case["refused"]
    assert not (paths["out"] / ".slurm").exists() and _calls(tmp_path) == []


@pytest.mark.parametrize(
    ("binds", "message"),
    [
        (["--bind=scenes=/x"], "not a binding of a training"),
        (["--bind=config=/x"], "given twice"),
        (["--bind=resume_from=/x"], "takes no --bind resume_from"),
    ],
)
def test_bindings_a_training_does_not_take_are_refused(
    binds: list[str], message: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path)
    argv = _train_argv(path, paths, "--slurm-time=01:00:00", *binds)
    assert message in _refused(argv, capsys)


def test_the_bound_files_must_be_the_ones_the_experiment_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path, config={"base_sha256": "0" * 64})
    argv = _train_argv(path, paths, "--slurm-time=01:00:00")
    assert "is not the training config config.base_sha256 names" in _refused(argv, capsys)
    resume = tmp_path / "old" / "ckpt-2.bin"
    resume.parent.mkdir()
    resume.write_bytes(b"x" * 20)
    train = {"epochs": 4, "seed": None, "resume": True}
    for checkpoint, message in (
        ({"file_name": "ckpt-1.bin"}, "the experiment names ckpt-1.bin"),
        ({"file_name": "ckpt-2.bin", "size_bytes": 21}, "has 20 bytes, the experiment names 21"),
    ):
        path = _write(tmp_path, _experiment(train, checkpoint=checkpoint))
        argv = _train_argv(path, paths, "--slurm-time=01:00:00", f"--bind=resume_from={resume}")
        assert message in _refused(argv, capsys)
    assert not (paths["out"] / ".slurm").exists()


def test_facts_planning_cannot_check_are_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = manifest_sha256(load_manifest(FAKE))
    assert sha != "1" * 64
    path, paths = _plain(
        tmp_path,
        split={"name": "train"},
        model={"manifest_sha256": "1" * 64, "plugin_version": "9.9.9"},
    )
    main(_train_argv(path, paths, "--slurm-time=01:00:00"))
    notes = [line for line in capsys.readouterr().out.splitlines() if line.startswith("note: ")]
    assert len(notes) == 3
    assert "plugin version 9.9.9" in notes[0] and "another sha256" in notes[1]
    assert "dataset and split are recorded as stated" in notes[2]


def test_a_training_needs_its_time_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path)
    assert "Training has no time estimate" in _refused(_train_argv(path, paths), capsys)
    assert not (paths["out"] / ".slurm" / "r1.train.sbatch").exists()


# -- submit --------------------------------------------------------------------------------------


def test_submit_prints_the_script_first_and_asks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, paths = _plain(tmp_path)
    argv = _train_argv(path, paths, "--slurm-time=01:00:00", "--submit")
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))  # not a terminal
    err = _refused(argv, capsys)
    assert "this is not a terminal" in err and "--yes" in err
    assert _calls(tmp_path) == []
    script = paths["out"] / ".slurm" / "r1.train.sbatch"
    assert script.is_file()  # written and printed before the question
    tty = io.StringIO("n\n")
    monkeypatch.setattr(tty, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", tty)
    assert "Nothing was submitted." in _refused(argv, capsys)
    assert _calls(tmp_path) == []
    assert "--yes answers the question" in _refused(
        _train_argv(path, paths, "--slurm-time=01:00:00", "--yes"), capsys
    )


def test_submit_with_yes_submits_once_and_records_the_training(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path)
    argv = _train_argv(path, paths, "--slurm-time=01:00:00", "--submit", "--yes")
    main(argv)
    out = capsys.readouterr().out
    script = (paths["out"] / ".slurm" / "r1.train.sbatch").resolve()
    assert out.index("#!/bin/bash") < out.index(f"job {JOB_ID}")
    assert _calls(tmp_path) == [f"sbatch {script}"]
    record = json.loads(
        (paths["out"] / ".slurm" / "r1.submission.json").read_text(encoding="utf-8")
    )
    assert record["kind"] == "train" and record["job_id"] == JOB_ID
    assert record["results"] == str(paths["out"].resolve())
    assert record["experiment"]["train"] == {"epochs": 2, "seed": None, "resume": False}
    assert not (paths["out"] / ".slurm" / "r1.train.submitting").exists()
    assert "Run r1 was submitted already" in _refused(argv, capsys)
    assert _calls(tmp_path) == [f"sbatch {script}"]


def test_cancel_takes_a_training_by_its_submission_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, paths = _plain(tmp_path)
    main(_train_argv(path, paths, "--slurm-time=01:00:00", "--submit", "--yes"))
    capsys.readouterr()
    monkeypatch.setenv("FAKE_SQUEUE", "RUNNING\n")
    main(["experiment", "cancel", "r1", f"--out={paths['out']}", "--yes"])
    assert f"asked Slurm to cancel job {JOB_ID}" in capsys.readouterr().out
    assert _calls(tmp_path)[-1] == f"scancel {JOB_ID}"


def _sbatch(tmp_path: Path, *lines: str) -> None:
    """Another stand-in ``sbatch``; it still records how it was called."""
    calls = shlex.quote(str(tmp_path / "calls.txt"))
    body = "\n".join(["#!/bin/bash", f'echo "sbatch $*" >> {calls}', *lines, ""])
    (tmp_path / "bin" / "sbatch").write_text(body, encoding="utf-8")


def test_a_submission_that_died_before_its_record_is_never_submitted_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command is killed after ``sbatch`` queued the job and before the record is
    written. Trying again, or writing the script again, is refused and says where to look;
    the run id submits again only once its marker is deleted."""
    path, paths = _plain(tmp_path)
    write = _train_argv(path, paths, "--slurm-time=01:00:00")
    argv = [*write, "--submit", "--yes"]
    _sbatch(tmp_path, 'kill -KILL "$PPID"', f"echo 'Submitted batch job {JOB_ID}'")
    done = subprocess.run(
        [sys.executable, "-m", "coperceive", *argv], capture_output=True, check=False, cwd=REPO
    )
    assert done.returncode == -9, done.stderr
    slurm = paths["out"] / ".slurm"
    marker = slurm / "r1.train.submitting"
    assert marker.is_file() and not (slurm / "r1.submission.json").exists()
    _sbatch(tmp_path, f"echo 'Submitted batch job {JOB_ID}'")
    for again in (argv, write):
        error = _refused(again, capsys)
        assert error.startswith("A submission of run r1 was started and has not finished")
        assert "squeue" in error and f"delete {marker} and submit again" in error
    assert len(_calls(tmp_path)) == 1

    marker.unlink()
    main(argv)
    assert len(_calls(tmp_path)) == 2 and not marker.exists()
    capsys.readouterr()
    assert "Run r1 was submitted already" in _refused(argv, capsys)


def test_a_refusal_of_sbatch_can_be_tried_again_and_an_unread_answer_cannot(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path)
    argv = _train_argv(path, paths, "--slurm-time=01:00:00", "--submit", "--yes")
    marker = paths["out"] / ".slurm" / "r1.train.submitting"
    _sbatch(tmp_path, "echo 'invalid partition' >&2", "exit 1")
    assert "sbatch failed: invalid partition" in _refused(argv, capsys)
    assert not marker.exists()
    _sbatch(tmp_path, "echo 'queued it'")  # it ended well, so a job may be there
    error = _refused(argv, capsys)
    assert "unexpected sbatch output: 'queued it'. A submission of run r1 was started" in error
    assert marker.is_file()
    assert "has not finished" in _refused(argv, capsys)
    assert len(_calls(tmp_path)) == 2


def test_nothing_is_submitted_when_the_log_folder_cannot_be_made(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path)
    argv = _train_argv(path, paths, "--slurm-time=01:00:00", "--submit", "--yes")
    paths["logs"].write_text("a file\n", encoding="utf-8")
    error = _refused(argv, capsys)
    assert f"Nothing was submitted: the Slurm log folder {paths['logs'].resolve()}" in error
    assert not (paths["out"] / ".slurm" / "r1.train.submitting").exists()
    assert _calls(tmp_path) == []


@pytest.mark.parametrize("finished", [True, False])
def test_of_two_submissions_at_once_one_reaches_the_scheduler(
    finished: bool,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another command submits the same run after this one has checked the run id: it has
    finished (its record is there) or is still at it (its marker is there)."""
    path, paths = _plain(tmp_path)
    slurm = paths["out"] / ".slurm"
    record, marker = slurm / "r1.submission.json", slurm / "r1.train.submitting"

    def meanwhile(_command: str, _yes: bool) -> bool:
        (record if finished else marker).write_text("{}", encoding="utf-8")
        return True

    monkeypatch.setattr(experiment_train, "confirmed", meanwhile)
    argv = _train_argv(path, paths, "--slurm-time=01:00:00", "--submit", "--yes")
    said = "was submitted already" if finished else "was started and has not finished"
    assert said in _refused(argv, capsys)
    assert _calls(tmp_path) == [] and marker.exists() == (not finished)


def test_submit_never_trains_into_a_run_folder_that_exists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path)
    (paths["out"] / "r1").mkdir(parents=True)
    argv = _train_argv(path, paths, "--slurm-time=01:00:00", "--submit", "--yes")
    assert "always starts a new run" in _refused(argv, capsys)
    assert _calls(tmp_path) == []


# -- status and fetch of a training ---------------------------------------------------------


def _trained(tmp_path: Path, capsys: pytest.CaptureFixture[str], **changes: Any) -> dict[str, Path]:
    """A submitted training whose job 'ran': the fake trainer trained here into the run folder."""
    path, paths = _plain(tmp_path, **changes)
    main(_train_argv(path, paths, "--slurm-time=01:00:00", "--submit", "--yes"))
    capsys.readouterr()
    main(
        [
            "model",
            "train",
            "--manifest",
            str(FAKE),
            f"--out={paths['out']}",
            "--run-id=r1",
            f"--config={paths['config']}",
            f"--train-root={paths['train_root']}",
            f"--validate-root={paths['validate_root']}",
            "--epochs=2",
        ]
    )
    capsys.readouterr()
    (paths["out"] / "r1" / "events.out.tfevents.1.machine-a").write_bytes(b"\x00event")
    return paths


def test_status_and_fetch_write_the_record_of_a_training(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _trained(tmp_path, capsys)
    out = str(paths["out"])
    monkeypatch.setenv("FAKE_SQUEUE", "RUNNING\n")
    main(["experiment", "status", "r1", f"--out={out}"])
    assert "is running (Slurm: RUNNING)" in capsys.readouterr().out
    assert "is not finished" in _refused(
        ["experiment", "fetch", "r1", f"--out={out}", f"--to={tmp_path / 'home'}"], capsys
    )
    monkeypatch.setenv("FAKE_SQUEUE", "")
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    main(["experiment", "fetch", "r1", f"--out={out}", f"--to={tmp_path / 'home'}"])
    printed = capsys.readouterr().out
    assert "run r1: complete, 2 checkpoints, best ckpt-2.bin" in printed
    target = tmp_path / "home" / "r1"
    # The run's small files come home; checkpoints and event files stay where they are.
    assert {item.name for item in target.iterdir()} >= {"curves.jsonl", "train.log"}
    assert not list(target.glob("ckpt-*")) and not list(target.glob("events.*"))
    document = json.loads((target / "run-record.json").read_text(encoding="utf-8"))
    run = RunRecord.from_json(document)
    assert run.status == "complete" and run.scheduler.job_id == JOB_ID
    assert run.training is not None
    assert [(c.epoch, c.file_name, c.validation) for c in run.training.checkpoints] == [
        (1, "ckpt-1.bin", 0.5),
        (2, "ckpt-2.bin", 0.9),
    ]
    assert run.training.best == "ckpt-2.bin"
    assert [item.file_name for item in run.training.files] == ["data.json"]
    assert run.training.curve is not None and run.training.curve.validation_points == 2
    assert str(tmp_path) not in json.dumps(document)  # the record holds no path
    experiment = json.loads((target / "experiment.json").read_text(encoding="utf-8"))
    assert Experiment.from_json(experiment).train is not None
    assert training_problems(experiment, document) == []


def test_the_record_of_a_training_names_the_coperceive_that_trained(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit of the command that trained, not of the one that fetches."""
    monkeypatch.setattr(code_state, "running_code", lambda: CodeState("c3" * 20, True))
    paths = _trained(tmp_path, capsys)
    monkeypatch.setattr(code_state, "running_code", lambda: CodeState("d4" * 20, False))
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    main(["experiment", "fetch", "r1", f"--out={paths['out']}", f"--to={tmp_path / 'home'}"])
    home = tmp_path / "home" / "r1"
    record = json.loads((home / "run-record.json").read_text(encoding="utf-8"))
    assert validate_run(record) == []
    assert record["code"] == {
        "coperceive_commit": "c3" * 20,
        "coperceive_changed": True,
        "plugin_commit": None,
    }
    assert (home / "coperceive-code.json").is_file()


def test_the_overrides_of_a_training_need_no_option_in_a_capsule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A training carries its config overrides as ``--override`` values, in the experiment's
    order, and its capsule has no job block, so the rule that a job carries the experiment's
    overrides as the option config_overrides says nothing about it. A model run whose job
    lacks the option is still refused."""
    overrides = [
        {"path": ["schedule", "steps"], "value": 12},
        {"path": ["schedule", "rate"], "value": 0.5},
    ]
    paths = _trained(tmp_path, capsys, overrides=overrides)
    script = (paths["out"] / ".slurm" / "r1.train.sbatch").read_text(encoding="utf-8")
    assert 0 < script.index("schedule.steps=12") < script.index("schedule.rate=0.5")
    assert "config_overrides" not in script
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    main(["experiment", "status", "r1", f"--out={paths['out']}"])
    assert "is completed (Slurm: COMPLETED)" in capsys.readouterr().out
    main(["experiment", "fetch", "r1", f"--out={paths['out']}", f"--to={tmp_path / 'home'}"])
    home = tmp_path / "home" / "r1"
    experiment = json.loads((home / "experiment.json").read_text(encoding="utf-8"))
    assert experiment["config"]["overrides"] == overrides
    card = capsule()
    card["experiment"] = experiment
    card["run"] = json.loads((home / "run-record.json").read_text(encoding="utf-8"))
    card["checkpoint"] = experiment["checkpoint"]
    card["split"]["scene_ids"] = None
    card.update(job=None, metrics=None, results={"summary": None}, perturbation=None)
    card["id"] = card_id(card)
    assert validate_card(card) == [] and capsule_problems(card) == []
    evaluation = capsule()
    options = evaluation["job"]["options"]
    evaluation["job"]["options"] = [row for row in options if row["name"] != "config_overrides"]
    evaluation["id"] = card_id(evaluation)
    (problem,) = capsule_problems(evaluation)
    assert "job.options has no config_overrides option" in problem


def test_a_stopped_training_with_checkpoints_is_partial(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _trained(tmp_path, capsys)
    monkeypatch.setenv("FAKE_SACCT", "TIMEOUT\n")
    argv = ["experiment", "fetch", "r1", f"--out={paths['out']}", f"--to={tmp_path / 'home'}"]
    main(argv)
    assert "run r1: partial, 2 checkpoints" in capsys.readouterr().out


def test_a_completed_training_without_a_checkpoint_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job that completed but wrote no checkpoint (an entry that exited 0 without
    training) left nothing to evaluate or resume: its record says failed, not complete."""
    path, paths = _plain(tmp_path)
    main(_train_argv(path, paths, "--slurm-time=01:00:00", "--submit", "--yes"))
    capsys.readouterr()
    (paths["out"] / "r1").mkdir()
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    main(["experiment", "fetch", "r1", f"--out={paths['out']}", f"--to={tmp_path / 'home'}"])
    assert "run r1: failed, 0 checkpoints, best none" in capsys.readouterr().out
    document = json.loads((tmp_path / "home" / "r1" / "run-record.json").read_text("utf-8"))
    assert document["status"] == "failed"
    assert document["training"]["checkpoints"] == [] and document["training"]["curve"] is None


def test_a_checkpoint_of_epoch_0_is_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkpoint's epoch is the number in its file name as the plugin writes it, so a
    plugin that counts from 0 has its first checkpoint in the record, not a refused fetch."""
    paths = _trained(tmp_path, capsys)
    (paths["out"] / "r1" / "ckpt-0.bin").write_bytes(b"x" * 5)
    monkeypatch.setenv("FAKE_SACCT", "COMPLETED\n")
    main(["experiment", "fetch", "r1", f"--out={paths['out']}", f"--to={tmp_path / 'home'}"])
    assert "run r1: complete, 3 checkpoints, best ckpt-2.bin" in capsys.readouterr().out
    document = json.loads((tmp_path / "home" / "r1" / "run-record.json").read_text("utf-8"))
    assert validate_run(document) == []
    run = RunRecord.from_json(document)
    assert run.training is not None
    assert [(c.epoch, c.file_name) for c in run.training.checkpoints][0] == (0, "ckpt-0.bin")


# -- the desktop app's side ---------------------------------------------------------------------


def _app_argv(case: Mapping[str, Any], paths: Mapping[str, Path]) -> list[str]:
    """The command the app renders for ``case``, its logical paths on this machine, without
    the server's coperceive command."""
    app = CASES["app"]
    logical = {**case["paths"], "out": app["out"]}
    here = {f"--bind={key}={path}": f"--bind={key}={paths[key]}" for key, path in logical.items()}
    here[f"--bind=manifest={app['manifest']}"] = f"--bind=manifest={FAKE}"
    argv = case["app"]["argv"][len(app["profile"]["environment"]["coperceive_command"]) :]
    assert set(here) <= set(argv)
    return [str(here.get(word, word)) for word in argv]


@pytest.mark.parametrize("name", [case["name"] for case in CASES["cases"]])
def test_the_apps_training_is_the_command_lines_job(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plan parity, app side: the command the app renders (the Rust test holds it word for
    word) writes the script and prints the lines of the same experiment typed by hand from a
    file. The app's submission is that command with the script's sha256: it submits exactly
    the script the first step wrote, once."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # neither names a log folder
    case = next(item for item in CASES["cases"] if item["name"] == name)
    paths = _paths(tmp_path, {**case["paths"], "out": CASES["app"]["out"]})
    del paths["logs"]
    run_id = case["app"]["run_id"]
    argv = _app_argv(case, paths)
    main(argv)
    printed = capsys.readouterr().out
    script = paths["out"] / ".slurm" / f"{run_id}.train.sbatch"
    first = script.read_bytes()
    named = f"--plugin-python {shlex.quote(str(paths.get('plugin_python')))} "
    assert (named in first.decode("utf-8")) == ("plugin_python" in case["paths"])
    script.unlink()

    checkpoint = case.get("checkpoint")
    experiment = _experiment(case["train"], overrides=case["overrides"], checkpoint=checkpoint)
    flags = [f"{_FLAGS[key]}={value}" for key, value in case["slurm"].items()]
    flags += [f"--option={item}" for item in case["options"]]
    flags += ["--stage-data"] if case["stage_data"] else []
    main(_train_argv(_write(tmp_path, experiment), paths, *flags, run_id=run_id))
    assert (script.read_bytes(), capsys.readouterr().out) == (first, printed)
    assert _calls(tmp_path) == [] and not (tmp_path / "home" / "logs").exists()

    sha256 = hashlib.sha256(first).hexdigest()
    main([*argv, "--submit", "--yes", f"--script-sha256={sha256}"])
    assert f"\njob {JOB_ID}\n" in capsys.readouterr().out
    assert script.read_bytes() == first
    assert _calls(tmp_path) == [f"sbatch {script.resolve()}"]
    record = json.loads((paths["out"] / ".slurm" / f"{run_id}.submission.json").read_text("utf-8"))
    assert (record["script_sha256"], record["job_id"]) == (sha256, JOB_ID)
    assert record["job_name"] == f"train-faketrain-{run_id}"
    assert (tmp_path / "home" / "logs").is_dir()  # Slurm does not make its log folder


def test_a_script_other_than_the_one_that_was_read_is_not_submitted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, paths = _plain(tmp_path)
    argv = _train_argv(path, paths, "--slurm-time=01:00:00")
    main(argv)
    script = paths["out"] / ".slurm" / "r1.train.sbatch"
    read = hashlib.sha256(script.read_bytes()).hexdigest()
    longer = _train_argv(path, paths, "--slurm-time=02:00:00")
    error = _refused([*longer, "--submit", "--yes", f"--script-sha256={read}"], capsys)
    assert error.startswith("Nothing was submitted: the job script planned now has sha256 ")
    assert read in error and "read it, then submit again." in error
    for wrong in (["--submit", "--yes", "--script-sha256=abc"], [f"--script-sha256={read}"]):
        assert "only with --submit" in _refused([*argv, *wrong], capsys)
    assert _calls(tmp_path) == []
    assert not (paths["out"] / ".slurm" / "r1.submission.json").exists()


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ("{not json", "starts with '{' but is not JSON"),
        ('{"train": {}}', "The experiment on the command line: the experiment does not fit"),
    ],
)
def test_an_experiment_on_the_command_line_is_checked_like_a_file(
    given: str, message: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _path, paths = _plain(tmp_path)
    argv = _train_argv(Path("unused"), paths, "--slurm-time=01:00:00")
    argv[argv.index("unused")] = given
    assert message in _refused(argv, capsys)
    assert not (paths["out"] / ".slurm").exists()


def test_a_training_without_a_run_folder_is_said_in_the_words_the_app_reads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["model", "checkpoints", f"--manifest={FAKE}", f"--out={tmp_path}", "--run-id=r9"]
    assert CASES["app"]["no_run_folder"] in _refused([*argv, "--json"], capsys)
    argv[1] = "curve"
    assert CASES["app"]["no_run_folder"] in _refused([*argv, "--json"], capsys)


def test_the_apps_curve_command_works_on_a_training(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Plan parity, app side: the command the app renders to read a training's curve (the Rust
    test holds it word for word), run on a run of the fake trainer in the app's folder."""
    app = CASES["app"]
    _path, paths = _plain(tmp_path)
    out = tmp_path / "results" / "training"
    train = ["model", "train", f"--manifest={FAKE}", f"--out={out}", "--epochs=2"]
    train += [f"--run-id={app['curve']['run_id']}", f"--config={paths['config']}"]
    train += [f"--train-root={paths['train_root']}", f"--validate-root={paths['validate_root']}"]
    main(train)
    capsys.readouterr()
    # The file that says which coperceive trained lies beside the curve and is no part of it.
    assert (out / app["curve"]["run_id"] / "coperceive-code.json").is_file()

    here = {
        f"--manifest={app['manifest']}": f"--manifest={FAKE}",
        f"--out={app['out']}": f"--out={out}",
    }
    skip = len(app["profile"]["environment"]["coperceive_command"])
    words: list[str] = app["curve"]["argv"][skip:]
    main([here.get(word, word) for word in words])
    view = json.loads(capsys.readouterr().out)
    assert (view["run_id"], view["train_points"], view["validation_points"]) == (
        app["curve"]["run_id"],
        4,
        2,
    )


def test_the_apps_package_command_works_on_a_training(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Plan parity, app side: the command the app renders to package a checkpoint (the Rust test
    holds it word for word), run twice on a run of the fake trainer in the app's folders. The
    second one uses the archive of the first."""
    app = CASES["app"]
    package = app["package"]
    _path, paths = _plain(tmp_path)
    out, to = tmp_path / "results" / "training", tmp_path / "results" / "training-packages"
    train = ["model", "train", f"--manifest={FAKE}", f"--out={out}", "--epochs=2"]
    train += [f"--run-id={package['run_id']}", f"--config={paths['config']}"]
    train += [f"--train-root={paths['train_root']}", f"--validate-root={paths['validate_root']}"]
    main(train)
    capsys.readouterr()

    here = {
        f"--manifest={app['manifest']}": f"--manifest={FAKE}",
        f"--out={app['out']}": f"--out={out}",
        f"--to={package['to']}": f"--to={to}",
    }
    skip = len(app["profile"]["environment"]["coperceive_command"])
    words: list[str] = package["argv"][skip:]
    archive = to / f"{package['run_id']}-ckpt-2.zip"
    for word in ("wrote", "reused"):
        main([here.get(argument, argument) for argument in words])
        assert capsys.readouterr().out.splitlines()[0] == f"{word} {archive}"
    assert archive.is_file()


# -- the format --------------------------------------------------------------------------------


def test_an_experiment_and_a_run_without_training_keep_their_json_and_ids() -> None:
    card = capsule()
    experiment, run = card["experiment"], card["run"]
    assert "train" not in experiment and "training" not in run
    assert Experiment.from_json(experiment).to_json() == experiment
    assert Experiment.from_json(experiment).id == experiment["id"]
    assert RunRecord.from_json(run).to_json() == run
    assert validate_card(card) == [] and capsule_problems(card) == []


def test_a_capsule_may_carry_a_training_and_the_check_holds_its_rules() -> None:
    card = capsule()
    body = {key: value for key, value in card["experiment"].items() if key != "id"}
    body.update(eval={"preset": None, "protocol": None, "config_sha256": None}, fault=None)
    body["seeds"] = {"fault": None, "model": None}
    body["checkpoint"] = {"file_name": None, "sha256": None, "md5": None, "size_bytes": None}
    body["train"] = {"epochs": 3, "seed": 7, "resume": False}
    experiment = {**body, "id": experiment_id(body)}
    assert validate_experiment(experiment) == []
    assert Experiment.from_json(experiment).to_json() == experiment
    run = dict(card["run"])
    run["training"] = {
        "metric": "score",
        "better": "higher",
        "checkpoints": [
            {"epoch": 1, "file_name": "ckpt-1.bin", "size_bytes": 10, "validation": 0.5}
        ],
        "best": "ckpt-1.bin",
        "files": [],
        "curve": None,
    }
    assert validate_run(run) == [] and RunRecord.from_json(run).to_json() == run
    assert training_problems(experiment, run) == []
    run["training"]["best"] = "ckpt-9.bin"
    assert training_problems(experiment, run) == [
        "run.training.best is ckpt-9.bin, which run.training.checkpoints does not list."
    ]
    broken = {**body, "train": {"epochs": 0, "seed": None, "resume": False}}
    assert any("train.epochs" in problem for problem in validate_experiment(broken))
    broken = {**body, "train": {"epochs": 1, "seed": None}}
    assert any("train.resume" in problem for problem in validate_experiment(broken))
