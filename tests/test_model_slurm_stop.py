# SPDX-License-Identifier: Apache-2.0
"""The job of ``coperceive model run --slurm`` that is asked to stop: its finished scenes come
home, and the same job submitted again runs only the others. ``bash`` runs the emitted script
on this machine with the fake plugin; the signals come from the test. Nothing here calls a
scheduler."""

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
from collections.abc import Callable, Generator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.models.slurm import STOP_LINES, read_array_task_map
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE

BASH = shutil.which("bash")
RSYNC = shutil.which("rsync")
HOLDING = "holding the second scene"
FIRST_COPY = "--include=/*/boxes.parquet"


@pytest.fixture(autouse=True)
def _no_site_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """The machine's own Slurm settings never reach these tests."""
    for name in ("PARTITION", "GRES", "CONSTRAINT", "SCRATCH_TEMPLATE"):
        monkeypatch.delenv(f"COPERCEIVE_SLURM_{name}", raising=False)


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A folder whose name needs quoting, with two scenes and a plain launcher for this
    interpreter, so a job needs no interpreter module here."""
    root = tmp_path.resolve() / "a 'quoted' folder"
    for scene_id in ("coop", "coop2"):
        write_scene(replace(cooperative_scene(), scene_id=scene_id), root / "scenes" / scene_id)
    _program(root / "launcher" / "python", f'exec {shlex.quote(sys.executable)} "$@"\n')
    return root


def _program(path: Path, text: str) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _argv(
    site: Path, *more: str, command: tuple[str, ...] = ("model", "run"), run_id: str = "r1"
) -> list[str]:
    argv = [*command, "--manifest", str(FAKE), "--model", "default", "--run-id", run_id]
    argv += ["--scenes", str(site / "scenes"), "--out", str(site / "out")]
    argv += ["--option", "misbehave=hold-second", *more]
    argv += ["--slurm", "--slurm-partition", "test-partition"]
    # A scratch template takes no quoted folder: beside the site, in the test's own folder.
    argv += ["--slurm-scratch-template", f"{site.parent}/scratch/$SLURM_JOB_ID"]
    argv += ["--slurm-logs", str(site.parent / "logs"), "--slurm-results", str(site / "results")]
    return [*argv, "--slurm-python", str(site / "launcher" / "python")]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


@dataclass(frozen=True)
class _Job:
    """An emitted job script that ``bash`` runs in a session of its own, and its files."""

    process: subprocess.Popen[bytes]
    scratch: Path
    out: Path
    err: Path

    def wait_for(self, path: Path, text: str, count: int = 1) -> None:
        deadline = time.monotonic() + 60
        while True:
            # Asked before the file is read: a job may write the text and end in between.
            ended = self.process.poll() is not None
            if _read(path).count(text) >= count:
                return
            assert not ended, (_read(self.out), _read(self.err))
            assert time.monotonic() < deadline, f"no {text!r} in {path}: {_read(self.err)}"
            time.sleep(0.05)

    def wait_until(self, reached: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 60
        while not reached():
            assert self.process.poll() is None, (_read(self.out), _read(self.err))
            assert time.monotonic() < deadline, _read(self.err)
            time.sleep(0.02)

    def hold(self) -> None:
        """Until the first scene is finished and the model is in the second one."""
        self.wait_for(self.scratch / "work" / "plugin.log", HOLDING)

    def end(self) -> int:
        status = self.process.wait(timeout=90)
        assert not self.scratch.exists()
        return status


@contextlib.contextmanager
def _running(
    site: Path, job_id: int, script: str = "r1.sbatch", **scheduler: str
) -> Generator[_Job, None, None]:
    """The job of ``script`` as the scheduler starts it. Programs in ``site/tools`` come first."""
    assert BASH is not None and RSYNC is not None
    kept = ("HOME", "LD_LIBRARY_PATH")
    env = {name: os.environ[name] for name in kept if name in os.environ}
    env["PATH"] = os.pathsep.join([str(site / "tools"), os.environ.get("PATH", "")])
    env.update(SLURM_JOB_ID=str(job_id), USER="tester", PYTHONDONTWRITEBYTECODE="1", **scheduler)
    out, err = site / f"{job_id}.out", site / f"{job_id}.err"
    with out.open("wb") as stdout, err.open("wb") as stderr:
        process = subprocess.Popen(
            [BASH, str(site / "out" / ".slurm" / script)],
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            env=env,
            start_new_session=True,
        )
    job = _Job(process, site.parent / "scratch" / str(job_id), out, err)
    try:
        yield job
    finally:
        if process.poll() is None:
            # To model run itself as well: it ends the plugin, which has its own session.
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()


def _provenance(site: Path, run_id: str = "r1") -> dict[str, Any]:
    document = json.loads((site / "out" / run_id / "run.json").read_text(encoding="utf-8"))
    return cast(dict[str, Any], document["provenance"])


def _boxes(site: Path, run_id: str = "r1") -> dict[str, bytes]:
    paths = sorted((site / "out" / run_id).glob("*/boxes.parquet"))
    return {path.parent.name: path.read_bytes() for path in paths}


def test_a_job_stopped_at_its_time_limit_brings_its_finished_scenes_home_and_goes_on_later(
    site: Path,
) -> None:
    """The scheduler signals the job's shell alone. The run stops in its second scene, the
    first one comes home, nothing is scored, and the same command as a new job runs only the
    second scene and scores both."""
    main(_argv(site, "--evaluate"))
    with _running(site, 42) as job:
        job.hold()
        os.kill(job.process.pid, signal.SIGTERM)
        status = job.end()
    out, err = _read(job.out), _read(job.err)
    assert status == 4, (out, err)
    assert "model run exit 4" in out.splitlines()
    assert err.count("stop requested: this job ends early") == 1
    assert "Finished scenes are kept: 1. Run the same command again" in err
    assert "eval run skipped: the job was asked to stop" in err
    provenance = _provenance(site)
    assert (provenance["status"], provenance["completed_scenes"]) == ("partial", ["coop"])
    assert provenance["reason"].startswith("cancelled: the run was asked to stop")
    first = _boxes(site)
    assert list(first) == ["coop"]
    assert not (site / "out" / "r1" / "evaluation.json").exists()
    assert (site / "results" / "42" / "work" / "plugin.log").is_file()

    main(_argv(site, "--evaluate"))
    with _running(site, 43) as job:
        status = job.end()
    out, err = _read(job.out), _read(job.err)
    assert status == 0, (out, err)
    assert "scene coop: skipped, already written" in out
    assert HOLDING not in _read(site / "results" / "43" / "work" / "plugin.log")
    provenance = _provenance(site)
    assert (provenance["status"], provenance["reason"]) == ("complete", None)
    assert provenance["completed_scenes"] == ["coop", "coop2"]
    assert provenance["slurm_job_id"] == "43"
    after = _boxes(site)
    assert after["coop"] == first["coop"] and list(after) == ["coop", "coop2"]
    record = json.loads((site / "out" / "r1" / "evaluation.json").read_text(encoding="utf-8"))
    assert (record["status"], record["evaluated"]) == ("ok", ["coop", "coop2"])


def test_a_second_stop_during_the_copy_home_cuts_nothing_off(site: Path) -> None:
    """A cancel reaches the shell, the run and, the second time, the copy that is running. The
    first copy is the real rsync at 1 KiB/s: it ends on a signal that its shell ignores."""
    slow = site / "slow"
    _program(
        site / "tools" / "rsync",
        f'case "$*" in *{FIRST_COPY}*)\n'
        f'  if mkdir {shlex.quote(str(slow))}; then exec {RSYNC} --bwlimit=1 "$@"; fi;;\n'
        f'esac\nexec {RSYNC} "$@"\n',
    )
    main(_argv(site))
    with _running(site, 42) as job:
        job.hold()
        os.killpg(job.process.pid, signal.SIGTERM)
        # rsync writes the file under another name until it is whole.
        job.wait_until(lambda: any((site / "out" / "r1" / "coop").glob(".boxes.parquet.*")))
        os.killpg(job.process.pid, signal.SIGTERM)
        status = job.end()
    out, err = _read(job.out), _read(job.err)
    assert status == 4, (out, err)
    assert err.count("stop requested: this job ends early") == 2
    assert list(_boxes(site)) == ["coop"]
    assert _provenance(site)["completed_scenes"] == ["coop"]
    assert (site / "results" / "42" / "r1" / "coop" / "boxes.parquet").is_file()
    assert out.splitlines()[-1].endswith("(exit 4)")


def test_a_job_killed_after_the_first_copy_has_its_finished_scenes_at_home(site: Path) -> None:
    """The time after the signal was too short for all the copies. What is there is enough to go
    on: the command plans a job for it, and that job runs the other scene. The faulted inputs of
    the finished scene are there too, because no later job writes them again."""
    blocked = site / "blocked"
    _program(
        site / "tools" / "rsync",
        f'case "$*" in *{FIRST_COPY}*) exec {RSYNC} "$@";; *results*)\n'
        f"  echo blocked > {shlex.quote(str(blocked))}\n"
        f'  exec sleep 60;;\nesac\nexec {RSYNC} "$@"\n',
    )
    fault = ("--perturb", "pose_noise_xy=0.5,seed=3")
    main(_argv(site, *fault))
    with _running(site, 42) as job:
        job.hold()
        os.kill(job.process.pid, signal.SIGTERM)
        job.wait_for(blocked, "blocked")
        os.killpg(job.process.pid, signal.SIGKILL)
        job.process.wait()
    assert list(_boxes(site)) == ["coop"]
    assert (site / "out" / "r1" / "perturbed" / "coop" / "frames.json").is_file()
    (site / "tools" / "rsync").unlink()
    main(_argv(site, *fault))
    with _running(site, 43) as job:
        status = job.end()
    assert status == 0, (_read(job.out), _read(job.err))
    assert "scene coop: skipped, already written" in _read(job.out)
    assert _provenance(site)["completed_scenes"] == ["coop", "coop2"]


def test_a_first_copy_that_breaks_off_leaves_no_record_of_scenes_that_are_not_there(
    site: Path,
) -> None:
    _program(
        site / "tools" / "rsync",
        f'case "$*" in *{FIRST_COPY}*)\n'
        f'  {RSYNC} --exclude=boxes.parquet "$@"\n'
        f'  exit 23;;\nesac\nexec {RSYNC} "$@"\n',
    )
    main(_argv(site, "--scene-ids", "coop"))
    with _running(site, 42) as job:
        assert job.end() == 23, (_read(job.out), _read(job.err))
    assert "model run exit 0" in _read(job.out).splitlines()
    assert _boxes(site) == {}
    assert not (site / "out" / "r1" / "run.json").exists()


def test_a_scoring_at_home_while_the_job_runs_is_not_replaced(site: Path) -> None:
    """The job goes on with the run folder as it was when the job started."""
    scene = replace(cooperative_scene(), scene_id="coop3")
    write_scene(scene, site / "scenes" / "coop3")
    main(_argv(site, "--scene-ids", "coop", "--evaluate"))
    with _running(site, 42) as job:
        assert job.end() == 0, _read(job.err)
    main(_argv(site))
    home = site / "out" / "r1"
    names = ("evaluation.json", "coop/metrics.json", "coop/matches.parquet", "coop/outcomes.json")
    with _running(site, 43) as job:
        job.hold()
        for name in names:
            (home / name).write_text("scored meanwhile", encoding="utf-8")
        os.kill(job.process.pid, signal.SIGTERM)
        assert job.end() == 4, (_read(job.out), _read(job.err))
    assert list(_boxes(site)) == ["coop", "coop2"]
    assert {_read(home / name) for name in names} == {"scored meanwhile"}


def test_a_stopped_task_of_a_job_array_brings_its_own_cell_home(site: Path) -> None:
    sweep = ("robustness", "sweep", "pose_noise_xy: [0.0, 1.0]")
    main(_argv(site, "--slurm-array", command=sweep, run_id="job"))
    task_map = site / "out" / ".slurm" / "job.array.tasks.txt"
    other, cell = (task.run_id for task in read_array_task_map(task_map.read_text("utf-8")))
    for job_id, status, home in ((42, 4, ["coop"]), (43, 0, ["coop", "coop2"])):
        with _running(site, job_id, "job.array.sbatch", SLURM_ARRAY_TASK_ID="1") as job:
            if status:
                job.hold()
                os.kill(job.process.pid, signal.SIGTERM)
            assert job.end() == status, (_read(job.out), _read(job.err))
        assert _provenance(site, cell)["completed_scenes"] == home == list(_boxes(site, cell))
    assert "scene coop: skipped, already written" in _read(job.out)
    assert not (site / "out" / other).exists()


def test_a_job_keeps_the_finished_scenes_it_does_not_select(site: Path) -> None:
    """They stay in run.json as they are; the job neither runs nor scores them."""
    for job_id, scene_id in ((42, "coop2"), (43, "coop")):
        main(_argv(site, "--scene-ids", scene_id, "--evaluate"))
        before = _boxes(site)
        with _running(site, job_id) as job:
            assert job.end() == 0, (_read(job.out), _read(job.err))
    assert "scene coop2" not in _read(job.out)
    after = _boxes(site)
    assert list(before) == ["coop2"] and after["coop2"] == before["coop2"]
    assert _provenance(site)["completed_scenes"] == ["coop", "coop2"] == list(after)
    record = json.loads((site / "out" / "r1" / "evaluation.json").read_text(encoding="utf-8"))
    assert (record["status"], record["evaluated"]) == ("ok", ["coop"])


def test_a_scoring_that_fails_in_a_job_leaves_the_scores_at_home(site: Path) -> None:
    """The evaluation config was good when the job was planned. The next job scores the run and
    takes the record of the failure away. Each one has no scene left to run, hence its exit 1."""
    home, config = site / "out" / "r1", site / "eval.yaml"
    main(_argv(site, "--scene-ids", "coop", "--evaluate"))
    with _running(site, 42) as job:
        assert job.end() == 0, _read(job.err)
    names = ("evaluation.json", "coop/metrics.json", "coop/matches.parquet", "coop/outcomes.json")
    before = {name: (home / name).read_bytes() for name in names}
    for job_id, text in ((43, "thresholds: nope\n"), (44, "protocol: legacy\n")):
        config.write_text("protocol: legacy\n", encoding="utf-8")
        main(_argv(site, "--scene-ids", "coop", "--evaluate", "--eval-config", str(config)))
        config.write_text(text, encoding="utf-8")
        with _running(site, job_id) as job:
            assert job.end() == 1, _read(job.err)
        if job_id == 43:
            assert "eval run exit 1" in _read(job.out).splitlines(), _read(job.err)
            assert {name: (home / name).read_bytes() for name in names} == before
            failure = json.loads(_read(home / "evaluation.failed.json"))
            assert failure["status"] == "failed" and "thresholds" in failure["error"]
    assert "eval run exit 0" in _read(job.out).splitlines(), _read(job.err)
    record = json.loads(_read(home / "evaluation.json"))
    assert (record["status"], record["protocol"]) == ("ok", "legacy (pooled, ego-only)")
    assert not (home / "evaluation.failed.json").exists()


@pytest.mark.parametrize("fails", ["scoring", "plugin"])
def test_a_forced_job_whose_scoring_fails_leaves_the_scores_at_home(site: Path, fails: str) -> None:
    """Its folder starts empty. The evaluation config went bad for the one job, which computed
    another scene; the plugin of the other one ended before its first scene, so no boxes at home
    are replaced and none are scored."""
    home, config = site / "out" / "r1", site / "eval.yaml"
    main(_argv(site, "--scene-ids", "coop", "--evaluate"))
    with _running(site, 42) as job:
        assert job.end() == 0, _read(job.err)
    names = ("evaluation.json", "coop/metrics.json", "coop/matches.parquet", "coop/outcomes.json")
    before = {name: (home / name).read_bytes() for name in names}
    config.write_text("protocol: legacy\n", encoding="utf-8")
    _program(site / "launcher" / "ends", "exit 1\n")
    more, status, reason = {
        "scoring": (("coop2", "--eval-config", str(config)), 5, "thresholds"),
        "plugin": (
            ("coop", "--plugin-python", str(site / "launcher" / "ends")),
            3,
            "no scene of this run was scored: none of the selected scenes has boxes",
        ),
    }[fails]
    main(_argv(site, "--force", "--evaluate", "--scene-ids", *more))
    config.write_text("thresholds: nope\n", encoding="utf-8")
    with _running(site, 43) as job:
        assert job.end() == status, (_read(job.out), _read(job.err))
    assert "eval run exit 1" in _read(job.out).splitlines(), _read(job.err)
    assert {name: (home / name).read_bytes() for name in names} == before
    failure = json.loads(_read(home / "evaluation.failed.json"))
    assert failure["status"] == "failed" and reason in failure["error"]
    assert (site / "results" / "43" / "r1" / "evaluation.failed.json").is_file()


def test_a_forced_job_takes_the_record_of_the_boxes_it_replaces_away(site: Path) -> None:
    main(_argv(site, "--scene-ids", "coop", "--evaluate"))
    with _running(site, 42) as job:
        assert job.end() == 0, _read(job.err)
    record = site / "out" / "r1" / "evaluation.json"
    assert record.is_file()
    main(_argv(site, "--scene-ids", "coop", "--force"))
    with _running(site, 43) as job:
        assert job.end() == 0, _read(job.err)
    assert not record.exists()


def test_a_forced_job_starts_from_an_empty_folder(site: Path) -> None:
    """--force asks for every scene again, so nothing is staged that could be skipped."""
    main(_argv(site, "--scene-ids", "coop"))
    with _running(site, 42) as job:
        assert job.end() == 0, _read(job.err)
    main(_argv(site, "--scene-ids", "coop", "--force"))
    with _running(site, 43) as job:
        assert job.end() == 0, _read(job.err)
    assert "skipped" not in _read(job.out)
    assert "scene coop: " in _read(job.out)


@pytest.mark.parametrize("sent", ["TERM", "INT"])
def test_the_stop_lines_pass_a_signal_on_and_keep_the_steps_own_status(sent: str) -> None:
    """A step that had ended when the signal came keeps its status, and a step that is stopped
    gives the status it ends with."""
    assert BASH is not None
    stopped = f'trap "exit 4" TERM; kill -{sent} $PPID; while :; do sleep 0.05; done'
    script = [
        "set -euo pipefail",
        *STOP_LINES,
        # The signal comes right after the first wait has given the status of its step.
        "wait() {",
        "  local rc=0",
        '  builtin wait "$@" || rc=$?',
        f'  if [ -z "$STOPPED" ]; then kill -{sent} $$; fi',
        '  return "$rc"',
        "}",
        "set +e",
        "run_step sh -c 'exit 7'",
        'echo "ended $?"',
        "unset -f wait",
        "STOPPED=",
        f"run_step sh -c {shlex.quote(stopped)}",
        'echo "stopped $?"',
    ]
    # A shell cannot trap an INT that was ignored when it started, and tests started in the
    # background of a script have it ignored: the shell starts with the usual handling.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        done = subprocess.run(
            [BASH, "-c", "\n".join(script)], capture_output=True, text=True, timeout=50
        )
    finally:
        signal.signal(signal.SIGINT, before)
    assert done.stdout.splitlines() == ["ended 7", "stopped 4"], done.stderr
    assert done.stderr.count("stop requested: this job ends early") == 2
