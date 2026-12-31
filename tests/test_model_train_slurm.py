# SPDX-License-Identifier: Apache-2.0
"""The Slurm job of ``coperceive model train``: the script's text, the header it shares
with ``model run``, every user value as one shell word, and the refusals. ``sbatch`` is a
two-line fake on ``PATH``; where a script is executed it is run by ``bash`` on this
machine with the fake trainer. Nothing here calls a scheduler."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.models.curve import list_checkpoints, read_curve
from coperceive.models.slurm import (
    MODULE_GUARD,
    MODULE_PURGE_IF_PRESENT,
    OWN_CONSTRAINT_NOTE,
    OWN_GRES_NOTE,
    SlurmError,
    SlurmPlan,
)
from coperceive.models.spec import Manifest, load_manifest, parse_manifest, select_model
from coperceive.models.train import (
    STOP_TRAP,
    TrainError,
    TrainRequest,
    plan_train_sbatch,
    write_train_plan,
)

from tests.fake_trainer import MANIFEST as FAKE

REPO = Path(__file__).resolve().parents[1]
GOLDEN = REPO / "tests" / "fixtures" / "model_train" / "faketrain-t1.train.sbatch"
SCRATCH = "/scratch/$USER/$SLURM_JOB_ID"
# Spaces, both quotes, a dollar sign, a command substitution, backticks and non-ASCII.
ODD = "te st 'q' \"d\" $HOME $(id) `id` é"


@pytest.fixture(autouse=True)
def _no_site_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """The machine's own Slurm settings never reach these tests."""
    for name in ("PARTITION", "GRES", "CONSTRAINT", "SCRATCH_TEMPLATE"):
        monkeypatch.delenv(f"COPERCEIVE_SLURM_{name}", raising=False)


def _inputs(root: Path) -> dict[str, Path]:
    root.mkdir(parents=True, exist_ok=True)
    config = root / "train.cfg"
    config.write_text("iterations=2\nscores=0.5,0.9\n", encoding="utf-8")
    for name in ("data-train", "data-validate"):
        (root / name).mkdir()
        (root / name / "frame.txt").write_text(name, encoding="utf-8")
    return {
        "config": config,
        "train": root / "data-train",
        "validate": root / "data-validate",
        "out": root / "runs",
    }


def _request(paths: dict[str, Path], **changes: Any) -> TrainRequest:
    values: dict[str, Any] = {
        "out_root": paths["out"],
        "run_id": "t1",
        "config": paths["config"],
        "train_root": paths["train"],
        "validate_root": paths["validate"],
    }
    values.update(changes)
    return TrainRequest(**values)


def _plan(
    tmp_path: Path, request: TrainRequest, manifest: Manifest | None = None, **changes: Any
) -> SlurmPlan:
    manifest = manifest or load_manifest(FAKE)
    values: dict[str, Any] = {
        "python": Path("/opt/venv/bin/python"),
        "logs_dir": tmp_path / "logs",
        "partition": "test-partition",
        "scratch_template": SCRATCH,
        "time_limit": "02:00:00",
        "repo_root": Path("/repo"),
    }
    values.update(changes)
    return plan_train_sbatch(manifest, select_model(manifest, None), request, **values)


def _manifest_with(**environment: object) -> Manifest:
    payload = cast(dict[str, Any], yaml.safe_load(FAKE.read_text(encoding="utf-8")))
    payload["environment"].update(environment)
    return parse_manifest(payload, source=FAKE)


def _words(line: str, scratch: str = "/scr") -> list[str]:
    """The words ``bash`` makes of one script line, with ``$SCRATCH`` set."""
    program = f"SCRATCH={shlex.quote(scratch)}; words=({line}); printf '%s\\n' \"${{words[@]}}\""
    done = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=True)
    return done.stdout.splitlines()


def _launcher(tmp_path: Path) -> Path:
    """This interpreter behind a plain launcher, so a job needs no interpreter module here."""
    launcher = tmp_path / "launcher" / "python"
    launcher.parent.mkdir()
    launcher.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
    launcher.chmod(launcher.stat().st_mode | stat.S_IEXEC)
    return launcher


def _job_env() -> dict[str, str]:
    """What a batch shell has here: this machine's PATH and HOME and two scheduler values."""
    kept = ("PATH", "HOME", "LD_LIBRARY_PATH")
    env = {name: os.environ[name] for name in kept if name in os.environ}
    env.update(SLURM_JOB_ID="42", USER="tester")
    return env


def _command_line(plan: SlurmPlan) -> str:
    (line,) = [text for text in plan.script.splitlines() if " -m coperceive model train " in text]
    return line


# -- the script's text ---------------------------------------------------------------------


def test_the_script_is_the_golden_text(tmp_path: Path) -> None:
    """The whole script for one plain request. Paths of this machine are replaced by
    ``<TMP>`` and ``<REPO>``; the temporary folder's own path needs no quoting."""
    tmp_path = tmp_path.resolve()
    request = _request(_inputs(tmp_path), epochs=3, seed=7, overrides=("schedule.rate=0.5",))
    plan = _plan(tmp_path, request)
    text = plan.script.replace(str(tmp_path), "<TMP>").replace(str(REPO), "<REPO>")
    assert text == GOLDEN.read_text(encoding="utf-8")
    assert "--slurm" not in plan.script  # the inner command can never emit a job again
    assert (plan.job_name, plan.gres, plan.cpus, plan.mem_gb, plan.time) == (
        "train-faketrain-t1",
        "gpu:1",
        2,
        3,
        "02:00:00",
    )
    path = write_train_plan(plan, request.out_root, "t1")
    assert path == request.out_root / ".slurm" / "t1.train.sbatch"
    assert path.read_text(encoding="utf-8") == plan.script


def test_resume_changes_only_the_resume_pair_of_the_script(tmp_path: Path) -> None:
    paths = _inputs(tmp_path.resolve())
    # The first job is planned for a run folder that holds nothing yet.
    plain = _plan(tmp_path, _request(paths, epochs=4, seed=7))
    checkpoint = paths["out"] / "t1" / "ckpt-2.bin"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b"x")
    resumed = _plan(tmp_path, _request(paths, epochs=4, seed=7, resume_from=checkpoint))
    assert resumed.script == plain.script.replace(
        " --seed 7\n", f" --seed 7 --resume-from {checkpoint}\n"
    )
    assert resumed.command == (*plain.command, "--resume-from", str(checkpoint))


def test_the_runs_own_gpu_request_and_node_features_go_into_the_header(tmp_path: Path) -> None:
    request = _request(_inputs(tmp_path))
    own = _plan(tmp_path, request, gres="gpu:typea:1", constraint="feata|featb")
    lines = own.script.split("\n")
    assert "#SBATCH --gres=gpu:typea:1" in lines
    assert '#SBATCH --constraint="feata|featb"' in lines
    assert lines.index(OWN_GRES_NOTE[0]) < lines.index("#SBATCH --job-name=train-faketrain-t1")
    assert OWN_CONSTRAINT_NOTE[0] in lines
    # The plan says what its header says, as a model run's plan does.
    assert (own.own_gres, own.own_constraint) == (True, True)
    # Without them: the train block's gpu flag asks for one GPU, and no constraint line.
    plain = _plan(tmp_path, request)
    default = plain.script.split("\n")
    assert "#SBATCH --gres=gpu:1" in default
    assert not any(line.startswith("#SBATCH --constraint") for line in default)
    assert OWN_GRES_NOTE[0] not in default and OWN_CONSTRAINT_NOTE[0] not in default
    assert (plain.own_gres, plain.own_constraint) == (False, False)
    # A training job writes no job spec: that format describes model run jobs only.
    assert (own.job_spec, own.job_spec_note) == (None, "")
    assert (plain.job_spec, plain.job_spec_note) == (None, "")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"gres": "gpu:two"}, "--slurm-gres"),
        ({"gres": "gpu:1 --wrap=id"}, "--slurm-gres"),
        ({"constraint": "feata;id"}, "--slurm-constraint"),
        ({"constraint": "$(id)"}, "--slurm-constraint"),
        ({"partition": "main; id"}, "partition"),
        ({"partition": ""}, "partition"),
        ({"scratch_template": "/scratch/$(id)/$SLURM_JOB_ID"}, "scratch template"),
        ({"scratch_template": "/scratch/shared"}, "SLURM_JOB_ID"),
        ({"logs_dir": Path("/data/my logs")}, "--slurm-logs"),
    ],
)
def test_header_values_outside_their_grammar_are_refused(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(SlurmError, match=message):
        _plan(tmp_path, _request(_inputs(tmp_path)), **changes)


def test_the_module_lines_are_the_guarded_ones_of_model_run(tmp_path: Path) -> None:
    request = _request(_inputs(tmp_path))
    lines = _plan(tmp_path, request, _manifest_with(modules=["tool/1.0"])).script.split("\n")
    start = lines.index(MODULE_GUARD[0])
    assert tuple(lines[start : start + len(MODULE_GUARD)]) == MODULE_GUARD
    assert lines[start + len(MODULE_GUARD) :][:2] == ["module purge", "module load tool/1.0"]
    plain = _plan(tmp_path, request).script.split("\n")
    start = plain.index(MODULE_PURGE_IF_PRESENT[0])
    assert tuple(plain[start : start + len(MODULE_PURGE_IF_PRESENT)]) == MODULE_PURGE_IF_PRESENT
    assert "module purge" not in plain and MODULE_GUARD[0] not in plain


# -- the time limit ------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "   "])
def test_a_training_job_without_a_time_limit_is_refused(tmp_path: Path, value: str | None) -> None:
    with pytest.raises(TrainError) as caught:
        _plan(tmp_path, _request(_inputs(tmp_path)), time_limit=value)
    message = str(caught.value)
    assert "Training has no time estimate" in message and "--slurm-time" in message
    assert "No job script was written" in message


@pytest.mark.parametrize(
    "value",
    ["2h", "01:00", "00:00:00", "1-2", "01:60:00", "$(id)", "01:00:00;id", "-1:00:00", "１:00:00"],
)
def test_a_malformed_time_limit_is_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises(TrainError, match="is not a time limit"):
        _plan(tmp_path, _request(_inputs(tmp_path)), time_limit=value)


@pytest.mark.parametrize("value", ["00:30:00", "8:00:00", "1-00:00:00", " 02:00:00 "])
def test_a_time_limit_is_written_as_given(tmp_path: Path, value: str) -> None:
    plan = _plan(tmp_path, _request(_inputs(tmp_path)), time_limit=value)
    assert f"#SBATCH --time={value.strip()}" in plan.script.split("\n")


# -- every user value is one shell word ----------------------------------------------------


def test_every_user_value_reaches_the_inner_command_as_one_word(tmp_path: Path) -> None:
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    odd = tmp_path.resolve() / ODD / "-dash"
    paths = _inputs(odd)
    plugin = odd / "plugin $x"
    shutil.copytree(FAKE.parent, plugin)
    interpreter = odd / "my python"
    interpreter.write_text("#!/bin/sh\n", encoding="utf-8")
    interpreter.chmod(interpreter.stat().st_mode | stat.S_IEXEC)
    checkpoint = paths["out"] / "t1" / "ckpt-3.bin"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b"x")
    manifest = load_manifest(plugin / "model.yaml")
    mode = "-x $(id) `id` 'q' \"d\" é"
    request = _request(
        paths,
        epochs=5,
        seed=3,
        overrides=("schedule.rate=-1e-3", "schedule.on=true"),
        options={"mode": mode},
        resume_from=checkpoint,
        plugin_python=interpreter,
    )
    plan = _plan(tmp_path, request, manifest, python=odd / "venv" / "python 3", stage_data=True)
    path = write_train_plan(plan, paths["out"], "t1")
    done = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert _words(_command_line(plan)) == [
        str(odd / "venv" / "python 3"),
        "-m",
        "coperceive",
        "model",
        "train",
        "--manifest",
        str(plugin / "model.yaml"),
        "--model",
        "default",
        "--out",
        str(paths["out"]),
        "--run-id",
        "t1",
        "--option",
        f"mode={mode}",
        "--plugin-python",
        str(interpreter),
        "--config",
        str(paths["config"]),
        "--train-root",
        "/scr/data/train_root",
        "--validate-root",
        "/scr/data/validate_root",
        "--epochs",
        "5",
        "--seed",
        "3",
        "--override",
        "schedule.rate=-1e-3",
        "--override",
        "schedule.on=true",
        "--resume-from",
        str(checkpoint),
    ]
    # The staging lines copy each dataset root, as one word, into the job's scratch.
    copies = [line for line in plan.script.split("\n") if line.startswith("rsync ")]
    assert [_words(line) for line in copies] == [
        ["rsync", "-aL", f"{paths['train']}/", "/scr/data/train_root/"],
        ["rsync", "-aL", f"{paths['validate']}/", "/scr/data/validate_root/"],
    ]
    (export,) = [line for line in plan.script.split("\n") if line.startswith("export PYTHONPATH=")]
    assert _words(export.split("  #")[0]) == ["export", "PYTHONPATH=/repo"]


def test_a_relative_path_with_a_leading_dash_is_written_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    paths = _inputs(tmp_path.resolve() / "-work")
    monkeypatch.chdir(paths["config"].parent)
    request = _request(
        paths,
        config=Path("train.cfg"),
        out_root=Path("-runs"),
        train_root=Path("data-train"),
        validate_root=Path("data-validate"),
    )
    words = _words(_command_line(_plan(tmp_path, request)))
    for flag in ("--config", "--out", "--train-root", "--validate-root"):
        assert words[words.index(flag) + 1].startswith("/"), flag
    assert words[words.index("--out") + 1] == str(paths["config"].parent / "-runs")


# -- the command ---------------------------------------------------------------------------


def _cli(paths: dict[str, Path], tmp_path: Path, *extra: str) -> list[str]:
    return [
        "model",
        "train",
        "--manifest",
        str(FAKE),
        "--config",
        str(paths["config"]),
        "--train-root",
        str(paths["train"]),
        "--validate-root",
        str(paths["validate"]),
        "--out",
        str(paths["out"]),
        "--run-id",
        "t1",
        "--epochs",
        "2",
        "--slurm",
        "--slurm-partition",
        "test-partition",
        "--slurm-scratch-template",
        str(tmp_path / "scratch") + "/$SLURM_JOB_ID",
        "--slurm-logs",
        str(tmp_path / "logs"),
        *extra,
    ]


def _fake_sbatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake ``sbatch`` first on ``PATH``; it records its arguments and submits nothing."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    record = tmp_path / "sbatch-calls.txt"
    sbatch = fake_bin / "sbatch"
    sbatch.write_text(
        f'#!/bin/sh\necho "$@" >> {shlex.quote(str(record))}\necho "Submitted batch job 4242"\n',
        encoding="utf-8",
    )
    sbatch.chmod(sbatch.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    return record


def test_the_command_refuses_a_job_without_a_time_limit_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _fake_sbatch(tmp_path, monkeypatch)
    paths = _inputs(tmp_path / "in")
    with pytest.raises(SystemExit) as caught:
        main(_cli(paths, tmp_path, "--submit"))
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "Training has no time estimate" in err and "--slurm-time 02:00:00" in err
    assert not paths["out"].exists() and not record.exists()


def test_no_job_is_written_for_a_run_folder_that_holds_checkpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run folder is on shared storage, so the refusal comes when the job is planned and
    not in the job's first second."""
    record = _fake_sbatch(tmp_path, monkeypatch)
    paths = _inputs(tmp_path / "in")
    run_dir = paths["out"].resolve() / "t1"
    run_dir.mkdir(parents=True)
    (run_dir / "ckpt-1.bin").write_bytes(b"x")
    argv = _cli(paths, tmp_path, "--slurm-time", "00:30:00", "--submit")
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 1
    err = capsys.readouterr().err
    assert "already holds a training run (1 checkpoint)" in err
    assert f"--resume-from {run_dir / 'ckpt-1.bin'}" in err and "No job script was written" in err
    assert not (paths["out"] / ".slurm").exists() and not record.exists()
    # A folder that holds only the log of a start without a checkpoint is planned for again.
    (run_dir / "ckpt-1.bin").unlink()
    (run_dir / "train.log").write_text("refused\n", encoding="utf-8")
    main(argv)
    assert capsys.readouterr().out.endswith("job 4242\n")
    assert record.read_text(encoding="utf-8") == f"{paths['out'] / '.slurm' / 't1.train.sbatch'}\n"


def test_the_command_prints_the_script_and_submits_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _fake_sbatch(tmp_path, monkeypatch)
    paths = _inputs(tmp_path / "in")
    monkeypatch.setenv("COPERCEIVE_SLURM_GRES", " gpu:typea:1 ")
    argv = _cli(paths, tmp_path, "--slurm-time", "00:30:00", "--slurm-constraint", "feata&featb")
    main(argv)
    out = capsys.readouterr().out
    script = paths["out"] / ".slurm" / "t1.train.sbatch"
    assert f"wrote {script}" in out
    assert "--time from --slurm-time" in out and "no estimate" in out
    assert "--gres from COPERCEIVE_SLURM_GRES" in out
    assert "--constraint from --slurm-constraint" in out
    assert out.endswith(script.read_text(encoding="utf-8"))
    assert "#SBATCH --gres=gpu:typea:1" in out and '#SBATCH --constraint="feata&featb"' in out
    assert "#SBATCH --time=00:30:00" in out
    # Planned, written and printed: nothing ran and nothing was submitted.
    assert not record.exists() and not (paths["out"] / "t1").exists()
    main([*argv, "--submit"])
    assert capsys.readouterr().out.endswith("job 4242\n")
    assert record.read_text(encoding="utf-8") == f"{script}\n"


def test_the_emitted_script_trains_when_bash_runs_it(tmp_path: Path) -> None:
    """The job's own path, without a scheduler: ``bash`` runs the script, which stages the
    two dataset roots into scratch, runs the inner ``model train`` and removes scratch."""
    if shutil.which("bash") is None or shutil.which("rsync") is None:
        pytest.skip("needs bash and rsync")
    tmp_path = tmp_path.resolve()
    paths = _inputs(tmp_path / "in")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "frame.txt").write_text("linked", encoding="utf-8")
    (paths["train"] / "linked-scene").symlink_to(tmp_path / "elsewhere")
    plan = _plan(
        tmp_path,
        _request(paths, epochs=2),
        python=_launcher(tmp_path),
        scratch_template=f"{tmp_path}/scratch/$SLURM_JOB_ID",
        stage_data=True,
        repo_root=REPO,
    )
    path = write_train_plan(plan, paths["out"], "t1")
    done = subprocess.run(["bash", str(path)], capture_output=True, text=True, env=_job_env())
    assert done.returncode == 0, done.stderr
    assert "model train exit 0" in done.stdout
    run_dir = paths["out"] / "t1"
    names = sorted(item.name for item in run_dir.glob("ckpt-*.bin"))
    assert names == ["ckpt-1.bin", "ckpt-2.bin"]
    assert (run_dir / "train.log").read_text(encoding="utf-8").count("step epoch=") == 4
    assert [item.epoch for item in list_checkpoints(run_dir, "ckpt-{epoch}.bin")] == [1, 2]
    assert len(read_curve(run_dir / "curves.jsonl").points) == 6
    # The child read the staged copies (a linked folder arrives as the folder itself), and
    # the scratch folder is gone afterwards.
    argv = json.loads((run_dir / "argv.json").read_text(encoding="utf-8"))
    assert argv[argv.index("--train-root") + 1] == f"{tmp_path}/scratch/42/data/train_root"
    data = json.loads((run_dir / "data.json").read_text(encoding="utf-8"))
    assert data == {"frame.txt": False, "linked-scene": False}
    assert not (tmp_path / "scratch" / "42").exists()


def test_a_term_to_the_whole_job_ends_it_with_the_stopped_status(tmp_path: Path) -> None:
    """The scheduler's TERM at the time limit reaches the batch shell and model train
    together. ``bash`` runs the script in a session of its own; once the training has
    written its first step, TERM goes to that session's process group (the shell and model
    train; the training process has a session of its own and is stopped by model train).
    The shell waits for model train, so the job prints its closing line and ends with 4."""
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    tmp_path = tmp_path.resolve()
    paths = _inputs(tmp_path / "in")
    plan = _plan(
        tmp_path,
        _request(paths, epochs=2, options={"mode": "wait"}),
        python=_launcher(tmp_path),
        scratch_template=f"{tmp_path}/scratch/$SLURM_JOB_ID",
        repo_root=REPO,
    )
    assert STOP_TRAP in plan.script.splitlines()
    path = write_train_plan(plan, paths["out"], "t1")
    log = paths["out"] / "t1" / "train.log"
    process = subprocess.Popen(
        ["bash", str(path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_job_env(),
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while "step epoch=1 " not in (log.read_text(encoding="utf-8") if log.is_file() else ""):
            assert process.poll() is None, process.communicate()
            assert time.monotonic() < deadline, "the training never wrote its first step"
            time.sleep(0.05)
        os.killpg(process.pid, signal.SIGTERM)
        out, err = process.communicate(timeout=60)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    assert process.returncode == 4, (out, err)
    assert out.splitlines()[-1] == "model train exit 4"
    assert "stop requested: waiting for model train to end" in err
    assert "Training was stopped before it ended." in err
    assert log.read_text(encoding="utf-8").count("step epoch=") == 1
    assert not list((paths["out"] / "t1").glob("ckpt-*.bin"))
    assert not (tmp_path / "scratch" / "42").exists()


@dataclass(frozen=True)
class _Job:
    """An emitted job script that ``bash`` runs in a session of its own, and its files."""

    process: subprocess.Popen[bytes]
    run_dir: Path
    scratch: Path
    out: Path
    err: Path

    def wait_for(self, path: Path, text: str, count: int = 1) -> None:
        deadline = time.monotonic() + 30
        while True:
            # Asked before the file is read: a job may write the text and end in between.
            ended = self.process.poll() is not None
            if _read(path).count(text) >= count:
                return
            assert not ended, (_read(self.out), _read(self.err))
            assert time.monotonic() < deadline, f"no {text!r} in {path}: {_read(self.err)}"
            time.sleep(0.05)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


@contextlib.contextmanager
def _running(tmp_path: Path, mode: str) -> Generator[_Job, None, None]:
    """The job of a training in ``mode`` whose first step is in its log."""
    tmp_path = tmp_path.resolve()
    paths = _inputs(tmp_path / "in")
    plan = _plan(
        tmp_path,
        _request(paths, epochs=2, options={"mode": mode}),
        python=_launcher(tmp_path),
        scratch_template=f"{tmp_path}/scratch/$SLURM_JOB_ID",
        repo_root=REPO,
    )
    path = write_train_plan(plan, paths["out"], "t1")
    out, err = tmp_path / "job.out", tmp_path / "job.err"
    # A shell cannot trap an INT that was ignored when it started, and tests started in the
    # background of a script have it ignored: the job starts with the usual handling.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with out.open("wb") as stdout, err.open("wb") as stderr:
            process = subprocess.Popen(
                ["bash", str(path)],
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                env=_job_env(),
                start_new_session=True,
            )
    finally:
        signal.signal(signal.SIGINT, before)
    job = _Job(process, paths["out"] / "t1", tmp_path / "scratch" / "42", out, err)
    try:
        job.wait_for(job.run_dir / "train.log", "step epoch=1 ")
        yield job
    finally:
        if process.poll() is None:
            # To model train itself as well: it ends the trainer, which has its own session.
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()


def _assert_stopped(job: _Job, status: int, *, stops: int) -> None:
    """The job ended with 4 and all four closing lines, one of them once per stop."""
    out, err = _read(job.out), _read(job.err)
    assert status == 4, (out, err)
    assert out.splitlines()[-2:] == [
        "training ended by signal SIGTERM: 1 curve point, 0 checkpoints",
        "model train exit 4",
    ]
    assert err.count("stop requested: waiting for model train to end") == stops
    assert err.count("Training was stopped before it ended.") == 1
    assert _read(job.run_dir / "train.log").count("step epoch=") == 1
    assert not job.scratch.exists()


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_sent_to_the_jobs_shell_alone_ends_the_training(
    tmp_path: Path, sent: signal.Signals
) -> None:
    """A scheduler may signal the batch shell and nothing else at the time limit. The shell
    passes the stop on, so the job ends with 4 long before the trainer would end by itself
    (it waits 60 s after each of its four steps)."""
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    with _running(tmp_path, "wait") as job:
        os.kill(job.process.pid, sent)
        status = job.process.wait(timeout=25)
    _assert_stopped(job, status, stops=1)


def test_a_second_stop_while_the_training_ends_changes_nothing(tmp_path: Path) -> None:
    """A cancel after the time limit, or a site that signals twice: the second TERM reaches
    the shell, and through it model train, while both wait for the training to end."""
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    with _running(tmp_path, "slow-stop") as job:
        os.kill(job.process.pid, signal.SIGTERM)
        job.wait_for(job.run_dir / "train.log", "fake trainer: stopping")
        os.kill(job.process.pid, signal.SIGTERM)
        # The trap prints this line after it has passed the signal on.
        job.wait_for(job.err, "stop requested: waiting for model train to end", count=2)
        (job.run_dir / "let-go").touch()
        status = job.process.wait(timeout=25)
    _assert_stopped(job, status, stops=2)


def test_a_failed_training_ends_the_job_with_3(tmp_path: Path) -> None:
    """Without a stop the job has the exit status of model train, as before."""
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    with _running(tmp_path, "fail") as job:
        status = job.process.wait(timeout=25)
    out, err = _read(job.out), _read(job.err)
    assert status == 3, (out, err)
    assert out.splitlines()[-1] == "model train exit 3"
    assert "stop requested" not in err and "exit code 7" in err
    assert not job.scratch.exists()
