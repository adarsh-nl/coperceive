# SPDX-License-Identifier: Apache-2.0
"""``robustness sweep --score-only``: score a finished sweep without the model, here or, with
``--slurm``, as one short job; and the file the desktop app's score reader is held to.

Nothing here reaches a scheduler. Every test runs with a ``PATH`` that holds only stand-in
``sbatch``, ``squeue`` and ``sacct`` programs. The tests that start the job's own script give
that shell an environment of its own.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import build_parser, main
from coperceive.evaluation.report import config_protocol_label
from coperceive.evaluation.schemautil import validate_schema
from coperceive.models.slurm import ArrayTask, read_array_task_map, write_text_atomic
from coperceive.robustness import score_job

from tests.fake_model_plugin import MANIFEST as FAKE
from tests.sweep_array_support import REPO, sweep_argv, write_coop
from tests.test_sweep_array import FakeScheduler

# Found before any test narrows PATH to the stand-in programs.
BASH = shutil.which("bash")
VECTORS: dict[str, Any] = json.loads(
    (REPO / "tests/fixtures/sweep_scores/vectors.json").read_text(encoding="utf-8")
)
CASES: dict[str, Any] = json.loads(
    (REPO / "tests/fixtures/plan_parity/sweep_array_cases.json").read_text(encoding="utf-8")
)
TWO_CELLS = "pose_noise_xy: [0.0, 1.0]"
SCORE_JOB = ("--score-only", "--slurm", "--slurm-partition", "test-partition")


@pytest.fixture(autouse=True)
def scheduler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeScheduler:
    fake = FakeScheduler(tmp_path / "fake-scheduler")
    monkeypatch.setenv("PATH", str(fake.folder))
    for name in ("SLURM_JOB_ID", "SLURM_ARRAY_JOB_ID", "SLURM_ARRAY_TASK_ID"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    return fake


@pytest.fixture
def root(tmp_path: Path) -> Path:
    resolved = tmp_path.resolve()
    write_coop(resolved)
    return resolved


def _code(argv: list[str]) -> int:
    try:
        main(argv)
    except SystemExit as exit_:
        return int(cast(int, exit_.code))
    return 0


def _sweep(root: Path, *extra: str, scenes: str = "scenes") -> list[str]:
    argv = ["robustness", "sweep", TWO_CELLS, "--manifest", str(FAKE), "--run-id", "job"]
    return [*argv, "--scenes", str(root / scenes), "--out", str(root / "out"), *extra]


def _submit(root: Path) -> list[str]:
    words = (*SCORE_JOB, "--submit", "--slurm-logs", str(root / "logs"))
    return _sweep(root, *words, "--slurm-python", sys.executable)


def _finished_array(root: Path, monkeypatch: pytest.MonkeyPatch) -> list[ArrayTask]:
    """A submitted array of TWO_CELLS whose tasks have run, each as its own job."""
    main(sweep_argv(root, TWO_CELLS, "--slurm-array", "--submit"))
    task_map = root / "out" / ".slurm" / "job.array.tasks.txt"
    tasks = list(read_array_task_map(task_map.read_text(encoding="utf-8")))
    for index, task in enumerate(tasks):
        with monkeypatch.context() as job:
            job.setenv("SLURM_JOB_ID", str(4300 + index))
            job.setenv("SLURM_ARRAY_JOB_ID", "4242")
            job.setenv("SLURM_ARRAY_TASK_ID", str(index))
            argv = ["model", "run", "--manifest", str(FAKE), "--run-id", task.run_id]
            main([*argv, "--scenes", str(root / "scenes"), "--out", str(root / "out"), *task.argv])
    return tasks


def _jobs(root: Path, tasks: list[ArrayTask]) -> list[tuple[object, object]]:
    found: list[tuple[object, object]] = []
    for task in tasks:
        run = json.loads((root / "out" / task.run_id / "run.json").read_text(encoding="utf-8"))
        found.append((run["provenance"]["slurm_job_id"], run["provenance"]["slurm_array"]))
    return found


def _run_script(root: Path, script: Path) -> subprocess.CompletedProcess[str]:
    """The script as a scheduler starts it: a real bash with the job's id, the system's own
    programs and a stand-in ``module``."""
    assert BASH is not None
    tools = root / "tools"
    tools.mkdir(exist_ok=True)
    module = tools / "module"
    module.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    module.chmod(module.stat().st_mode | stat.S_IEXEC)
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("BASH_FUNC_")
    }
    environment |= {
        "PATH": os.pathsep.join([str(tools), "/usr/bin", "/bin"]),
        "PYTHONDONTWRITEBYTECODE": "1",
        "SLURM_JOB_ID": "4400",
    }
    argv = [BASH, "--noprofile", "--norc", str(script)]
    return subprocess.run(
        argv, env=environment, cwd=root / "home", capture_output=True, encoding="utf-8"
    )


# --- never the model ---------------------------------------------------------------------


@pytest.mark.parametrize("where", [("--score-only",), (*SCORE_JOB, "--submit")])
def test_a_sweep_with_a_missing_run_is_refused_and_nothing_is_written(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    scheduler: FakeScheduler,
    where: tuple[str, ...],
) -> None:
    assert _code(_sweep(root, *where)) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Nothing was scored. 2 of the 2 cells have no complete run under" in captured.err
    assert "the first is cell 0 (job-" in captured.err
    assert "--score-only never runs the model" in captured.err
    assert not (root / "out").exists() and scheduler.calls() == []


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        (("--force",), "--score-only and --force cannot be used together"),
        (("--submit",), "--submit needs --slurm"),
        (("--slurm-time", "01:00:00"), "--slurm-time needs --slurm"),
        (("--slurm", "--slurm-array"), "--slurm-array cannot be used with --score-only"),
        (("--slurm", "--slurm-array-limit", "2"), "--slurm-array-limit cannot be used"),
        (("--slurm", "--slurm-gres", "gpu:1"), "--slurm-gres cannot be used"),
        (("--slurm", "--slurm-constraint", "feata"), "--slurm-constraint cannot be used"),
        (("--slurm", "--slurm-results", "r"), "--slurm-results cannot be used"),
        (("--slurm", "--slurm-scratch-template", "/s"), "--slurm-scratch-template cannot be"),
        (("--slurm",), "Choose a Slurm partition with --slurm-partition"),
        ((*SCORE_JOB[1:], "--slurm-time", "soon"), "soon"),
    ],
)
def test_a_flag_without_a_meaning_is_refused(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    extra: tuple[str, ...],
    said: str,
) -> None:
    monkeypatch.delenv("COPERCEIVE_SLURM_PARTITION", raising=False)
    assert _code(_sweep(root, "--score-only", *extra)) == 1
    assert said in capsys.readouterr().err
    assert not (root / "out").exists()


def test_the_time_limit_is_the_scoring_jobs_only(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = sweep_argv(root, TWO_CELLS, "--slurm-array", "--slurm-time", "01:00:00")
    assert _code(argv) == 1
    assert "--slurm-time needs --slurm and --score-only" in capsys.readouterr().err


# --- the job -----------------------------------------------------------------------------


def test_the_job_scores_what_the_command_scores_and_keeps_each_cells_own_job(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    scheduler: FakeScheduler,
) -> None:
    """The submitted script, run by a real bash from another folder, writes the same
    ``sweep.json`` byte for byte as ``--score-only`` here; no model runs, and every cell's
    ``run.json`` still names the array task that made its boxes, not the scoring job."""
    tasks = _finished_array(root, monkeypatch)
    made_by = _jobs(root, tasks)
    assert [job for job, _ in made_by] == ["4300", "4301"]
    capsys.readouterr()
    main(_sweep(root, "--score-only"))
    assert capsys.readouterr().out.count("[0 run, 1 skipped, 0 cached]") == 2
    scores = root / "out" / "sweep.json"
    here = scores.read_bytes()
    scores.unlink()

    scheduler.answer("sbatch", ["Submitted batch job 4400"])
    main(_submit(root))
    lines = capsys.readouterr().out.splitlines()
    script = root / "out" / ".slurm" / "job.score.sbatch"
    assert lines[:3] == [
        "score job score-job: 2 cells, 1 CPU, 2 GB of memory, no GPU",
        "time limit: 04:00:00",
        f"wrote {script}",
    ]
    assert lines[-2:] == ["job 4400", f"submitted 1 score job for 2 cells; it writes {scores}"]
    assert scheduler.calls("sbatch")[-1] == f"sbatch {script}"
    assert not scores.exists()  # submitting scores nothing on this machine

    done = _run_script(root, script)
    assert done.returncode == 0, done.stderr
    assert done.stdout.count("[0 run, 1 skipped, 0 cached]") == 2
    assert scores.read_bytes() == here
    assert _jobs(root, tasks) == made_by
    # A second scoring gives the same file again.
    assert _run_script(root, script).returncode == 0 and scores.read_bytes() == here


def test_the_job_asks_for_one_cpu_and_no_gpu(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    scheduler: FakeScheduler,
) -> None:
    _finished_array(root, monkeypatch)
    before = scheduler.calls("sbatch")
    argv = [word for word in _submit(root) if word != "--submit"]
    main([*argv, "--slurm-time", "00:30:00"])
    text = (root / "out" / ".slurm" / "job.score.sbatch").read_text(encoding="utf-8")
    asked = re.findall(r"^#SBATCH (.*)$", text, flags=re.MULTILINE)
    assert "--cpus-per-task=1" in asked and "--mem=2G" in asked
    assert "--time=00:30:00" in asked and "--partition=test-partition" in asked
    assert "--job-name=score-job" in asked
    assert not [line for line in asked if line.startswith(("--gres", "--array", "--constraint"))]
    # Without --submit nothing is submitted and no record is written.
    assert scheduler.calls("sbatch") == before
    assert not (root / "out" / ".slurm" / "job.score.json").exists()
    assert "emitted 1 score job for 2 cells; no job submitted" in capsys.readouterr().out


def test_a_second_scoring_job_waits_for_the_first(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    scheduler: FakeScheduler,
) -> None:
    _finished_array(root, monkeypatch)
    main(_submit(root))
    record = root / "out" / ".slurm" / "job.score.json"
    assert json.loads(record.read_text(encoding="utf-8")) == {
        "format": "coperceive-sweep-score-job",
        "format_version": 1,
        "script": ".slurm/job.score.sbatch",
        "job_id": "4242",
    }
    submitted = scheduler.calls("sbatch")
    for state in ("PENDING", "RUNNING"):
        scheduler.answer("squeue", [state])
        capsys.readouterr()
        assert _code(_submit(root)) == 1
        said = capsys.readouterr().err
        assert f"Scoring job 4242 of run id 'job' is {state.lower()}" in said
        assert "scancel 4242" in said and scheduler.calls("sbatch") == submitted
    # Ended, or no longer known to a scheduler without accounting: it can be submitted again.
    scheduler.answer("squeue", [])
    scheduler.answer("sacct", ["FAILED"])
    assert _code(_submit(root)) == 0
    scheduler.answer("sacct", [], status=1)
    assert _code(_submit(root)) == 0
    assert len(scheduler.calls("sbatch")) == len(submitted) + 2


def _failing(scheduler: FakeScheduler, program: str, message: str) -> None:
    """``program`` ends with status 1 and ``message`` on standard error."""
    scheduler.answer(program, [], status=1)
    path = scheduler.folder / program
    text = path.read_text(encoding="utf-8")
    said = f"echo {shlex.quote(message)} >&2\nexit 1\n"
    path.write_text(text.replace("exit 1\n", said), encoding="utf-8")


#: What Slurm's programs print when the controller does not answer, and for a job it forgot.
NO_ANSWER = "slurm_load_jobs error: Unable to contact slurm controller (connect failure)"
FORGOTTEN = "slurm_load_jobs error: Invalid job id specified"


def test_a_scheduler_that_does_not_answer_is_not_a_job_that_ended(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    scheduler: FakeScheduler,
) -> None:
    """A second job is submitted only when the queue said that it does not hold the first one,
    or the accounting says how that one ended."""
    _finished_array(root, monkeypatch)
    main(_submit(root))
    submitted = scheduler.calls("sbatch")

    def refused(needle: str) -> None:
        capsys.readouterr()
        assert _code(_submit(root)) == 1
        assert needle in capsys.readouterr().err
        assert scheduler.calls("sbatch") == submitted

    not_known = "did not say whether scoring job 4242 of run id 'job' has ended"
    _failing(scheduler, "squeue", NO_ANSWER)
    _failing(scheduler, "sacct", "Slurm accounting storage is disabled")
    refused(not_known)
    scheduler.answer("sacct", [])
    refused(not_known)
    scheduler.answer("sacct", ["RUNNING"])
    refused("Scoring job 4242 of run id 'job' is running")
    scheduler.answer("squeue", ["SPECIAL_EXIT"])  # in the queue, in a state with no name here
    refused(not_known)

    # The accounting knows the end; or the queue forgot the job on a site without accounting.
    _failing(scheduler, "squeue", NO_ANSWER)
    scheduler.answer("sacct", ["COMPLETED"])
    assert _code(_submit(root)) == 0
    _failing(scheduler, "squeue", FORGOTTEN)
    _failing(scheduler, "sacct", "Slurm accounting storage is disabled")
    assert _code(_submit(root)) == 0
    assert len(scheduler.calls("sbatch")) == len(submitted) + 2


def test_a_submission_whose_job_id_was_not_recorded_stops_the_next_one(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    scheduler: FakeScheduler,
) -> None:
    _finished_array(root, monkeypatch)
    folder = root / "out" / ".slurm"
    marker = folder / "job.score.submitting"

    def stopped(needle: str) -> None:
        """This submission fails and leaves the marker; the next one never reaches sbatch."""
        capsys.readouterr()
        assert _code(_submit(root)) == 1
        said = capsys.readouterr().err
        assert needle in said and str(marker) in said and marker.exists()
        calls = scheduler.calls("sbatch")
        scheduler.answer("sbatch", ["Submitted batch job 4243"])
        assert _code(_submit(root)) == 1
        said = capsys.readouterr().err
        assert "Nothing was submitted. A submission of the scoring job" in said
        assert "Look for the job name score-job with squeue" in said and str(marker) in said
        assert scheduler.calls("sbatch") == calls
        marker.unlink()

    # sbatch ended well, but its answer cannot be read: a job may be queued.
    scheduler.answer("sbatch", ["a new wording"])
    stopped("sbatch gave no job id (unexpected sbatch output")
    # The job is queued, and its record cannot be put in place.
    (folder / "job.score.json").mkdir()
    scheduler.answer("sbatch", ["Submitted batch job 4242"])
    stopped("Scoring job 4242 was submitted, but its record")
    (folder / "job.score.json").rmdir()

    # sbatch itself refused: nothing is queued, so nothing is left behind.
    scheduler.answer("sbatch", [], status=1)
    assert _code(_submit(root)) == 1
    assert "sbatch failed" in capsys.readouterr().err and not marker.exists()
    scheduler.answer("sbatch", ["Submitted batch job 4244"])
    assert _code(_submit(root)) == 0 and not marker.exists()
    record = json.loads((folder / "job.score.json").read_text(encoding="utf-8"))
    assert record["job_id"] == "4244"


def test_of_two_commands_started_together_one_submits(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    scheduler: FakeScheduler,
) -> None:
    """Another command submits and records its job after this one saw none, and before this
    one is at its own ``sbatch``."""
    _finished_array(root, monkeypatch)
    before = scheduler.calls("sbatch")
    folder = root / "out" / ".slurm"
    record = {"format": "coperceive-sweep-score-job", "format_version": 1, "job_id": "4999"}

    def write(path: Path, text: str) -> None:
        write_text_atomic(path, text)
        if path.name == "job.score.sbatch":
            (folder / "job.score.json").write_text(json.dumps(record), encoding="utf-8")

    monkeypatch.setattr(score_job, "write_text_atomic", write)
    capsys.readouterr()
    assert _code(_submit(root)) == 1
    assert "Another command has just submitted scoring job 4999" in capsys.readouterr().err
    assert scheduler.calls("sbatch") == before
    # That job's record stays, and this command leaves no marker behind.
    assert json.loads((folder / "job.score.json").read_text(encoding="utf-8")) == record
    assert not (folder / "job.score.submitting").exists()


# --- the job's command repeats the user's sweep ---------------------------------------------


def _parsed(argv: list[str]) -> Namespace:
    return build_parser().parse_args(argv)


def test_every_option_of_the_sweep_is_repeated_refused_or_the_schedulers() -> None:
    """A new option of ``robustness sweep`` that the job would drop in silence fails here."""
    names = set(vars(_parsed(["robustness", "sweep", "d", "--scenes", "s", "--out", "o"])))
    slurm = {"slurm", "submit", "slurm_python", "slurm_partition", "slurm_time", "slurm_logs"}
    own = {"definition", "plugin", "force", "score_only"}
    parser = {"command", "robustness_command", "func"}
    repeated = {*score_job.VALUES, *score_job.LISTS, *score_job.SWITCHES}
    assert names - parser == repeated | set(score_job.REFUSED) | slurm | own


def test_the_jobs_command_is_this_sweep_whatever_its_values_contain() -> None:
    hostile = '-x it\'s "q" $HOME `id` ; true'
    argv = ["robustness", "sweep", f"--scenes={hostile}", f"--out={hostile}", "--score-only"]
    argv += [f"--option=a={hostile}", "--option=b=2", f"--media-root={hostile}", "--no-cache"]
    argv += ["--frame-timeout=1.5", "--max-cells=70", f"--config=n={hostile}", "--hash-inputs"]
    argv += ["--", "--a: [1]", "a-plugin"]
    given = _parsed(argv)
    line = " ".join(shlex.quote(word) for word in score_job.score_argv(given))
    assert vars(_parsed(shlex.split(line))) == vars(given)


@pytest.mark.parametrize("name", list(VECTORS["score_argv"]))
def test_the_apps_scoring_command_is_the_sweep_its_array_ran(name: str) -> None:
    """``score_argv`` is what the app renders (its Rust test compares word for word). Apart
    from the job's own flags it parses to the sweep whose array the app submitted, so the
    scored cells are the array's."""
    case = next(case for case in CASES["cases"] if case["name"] == name)
    prefix = len(CASES["profile"]["environment"]["coperceive_command"])
    scoring = vars(_parsed(VECTORS["score_argv"][name][prefix:]))
    array = vars(_parsed(case["app_argv"][prefix:]))
    assert scoring.pop("score_only") and scoring.pop("submit") and scoring["slurm"]
    assert scoring.pop("slurm_time") == score_job.DEFAULT_SCORE_TIME
    for key in ("score_only", "submit", "slurm_time"):
        array.pop(key)
    for key in score_job.REFUSED:
        assert not scoring.pop(key)
        array.pop(key)
    # The scoring job's logs are where the array's are, and the same partition runs it.
    assert scoring == array


# --- the file the app reads ------------------------------------------------------------------


def test_the_readers_document_is_one_coperceive_could_write() -> None:
    text = (REPO / "docs/spec/robustness-sweep.schema.json").read_text(encoding="utf-8")
    validate_schema(VECTORS["document"], cast(dict[str, object], json.loads(text)))
    for case in VECTORS["protocols"]:
        assert config_protocol_label(case["config"]) == case["label"], case
