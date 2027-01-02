# SPDX-License-Identifier: Apache-2.0
"""``robustness sweep --slurm --slurm-array``: one job array over the cells, the task map its
tasks read, the limits printed first, the record, ``sweep.json`` and ``robustness status``.

Nothing here reaches a scheduler. Every test runs with a ``PATH`` that holds only stand-in
``sbatch``, ``squeue`` and ``sacct`` programs which log their arguments; the tests that start
the job's own shell lines give that shell an environment of its own.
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
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from coperceive.cli import main
from coperceive.evaluation.predictions import read_run_meta, write_run
from coperceive.evaluation.schemautil import SchemaError, validate_schema
from coperceive.hpc import JobState, SchedulerError, SlurmAdapter, parse_array_task_states
from coperceive.models.batch import RunOptions
from coperceive.models.slurm import (
    ARRAY_LIMIT_MAX,
    ARRAY_TASKS_HEADER,
    ArrayJob,
    ArrayTask,
    EstimatePart,
    PinnedTime,
    SlurmError,
    SlurmPlan,
    array_select_lines,
    array_task_map,
    clock_seconds,
    estimate_from_runs,
    plan_sbatch,
    read_array_task_map,
    write_plan,
)
from coperceive.models.spec import parse_manifest, select_model
from coperceive.robustness import sweep as sweep_module
from coperceive.robustness.array import ArrayLimits, array_limits
from coperceive.store import read_scene
from coperceive.viewdata import pose_times

from tests.fake_model_plugin import MANIFEST as FAKE
from tests.sweep_array_support import (
    CELLS_2X2,
    FIXTURES,
    GRID_2X2,
    REPO,
    neutral,
    sweep_argv,
    write_coop,
)

# Found before any test narrows PATH to the stand-in programs.
BASH = shutil.which("bash")
RSYNC = shutil.which("rsync")
SCHEMA = cast(
    dict[str, object],
    json.loads((REPO / "docs/spec/robustness-sweep.schema.json").read_text(encoding="utf-8")),
)
ARRAY = ("--slurm-array",)
TWO_CELLS = "pose_noise_xy: [0.0, 1.0]"
#: The array form's last line: every flag that has to go for the scoring run is named.
COLLECT = (
    "when every cell is completed, run the same command without --slurm, --slurm-array, "
    "--slurm-array-limit and --submit to score the cells and write sweep.json"
)


class FakeScheduler:
    """Stand-in ``sbatch``, ``squeue`` and ``sacct`` in one folder that is the whole PATH.
    Each logs its arguments; ``answer`` sets what a program prints and its exit status."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.log = folder / "calls.log"
        folder.mkdir()
        self.answer("sbatch", ["Submitted batch job 4242"])
        self.answer("squeue", [])
        self.answer("sacct", [])

    def answer(self, program: str, lines: Sequence[str], status: int = 0) -> None:
        text = "#!/bin/sh\n" + f'echo "{program} $*" >> {shlex.quote(str(self.log))}\n'
        for line in lines:
            text += f"printf '%s\\n' {shlex.quote(line)}\n"
        path = self.folder / program
        path.unlink(missing_ok=True)  # a new file: a running copy is never written to
        path.write_text(text + f"exit {status}\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def calls(self, program: str | None = None) -> list[str]:
        if not self.log.exists():
            return []
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if program is None or line.split()[0] == program]


@pytest.fixture(autouse=True)
def scheduler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeScheduler:
    fake = FakeScheduler(tmp_path / "fake-scheduler")
    monkeypatch.setenv("PATH", str(fake.folder))
    return fake


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The test's folder, resolved, holding the synthetic scene under ``scenes``."""
    resolved = tmp_path.resolve()
    write_coop(resolved)
    return resolved


def _code(argv: list[str]) -> int:
    try:
        main(argv)
    except SystemExit as exit_:
        return int(cast(int, exit_.code))
    return 0


def _slurm(root: Path) -> Path:
    return root / "out" / ".slurm"


def _record(root: Path) -> dict[str, object]:
    text = (_slurm(root) / "job.array.json").read_text(encoding="utf-8")
    return cast(dict[str, object], json.loads(text))


def _tasks(root: Path) -> tuple[ArrayTask, ...]:
    return read_array_task_map((_slurm(root) / "job.array.tasks.txt").read_text(encoding="utf-8"))


def _array_files(root: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(_slurm(root).iterdir())}


# --- the script and the task map as text ------------------------------------------------


def test_the_array_script_and_task_map_of_a_2_by_2_grid_are_the_golden_text(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    printed = capsys.readouterr().out
    run_ids = [task.run_id for task in _tasks(root)]
    script = (_slurm(root) / "job.array.sbatch").read_text(encoding="utf-8")
    task_map = (_slurm(root) / "job.array.tasks.txt").read_text(encoding="utf-8")
    golden_script = (FIXTURES / "array.sbatch").read_text(encoding="utf-8")
    golden_map = (FIXTURES / "array.tasks.txt").read_text(encoding="utf-8")
    assert neutral(script, root, run_ids) == golden_script
    assert neutral(task_map, root, run_ids) == golden_map
    # One script, its file list, the task map, the tasks' job specs and the record; no
    # per-cell script.
    assert sorted(_array_files(root)) == [
        "job.array.jobs.jsonl",
        "job.array.json",
        "job.array.sbatch",
        "job.array.scenes.txt",
        "job.array.tasks.txt",
    ]
    assert (_slurm(root) / "job.array.scenes.txt").read_text(encoding="utf-8") == (
        FIXTURES / "per_cell.scenes.txt"
    ).read_text(encoding="utf-8")
    assert [task.argv for task in _tasks(root)] == [(f"--perturb={cell}",) for cell in CELLS_2X2]
    # The command printed the script it wrote, and said that nothing was submitted.
    assert script in printed
    assert printed.splitlines()[-2:] == [
        "emitted 1 job array for 4 cells; no job submitted",
        COLLECT,
    ]
    assert scheduler.calls() == []
    assert not (root / "out" / "sweep.json").exists()
    assert BASH is not None
    assert subprocess.run([BASH, "-n", "-c", script], capture_output=True).returncode == 0

    # Emission is deterministic: the same command writes the same bytes.
    before = _array_files(root)
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    assert _array_files(root) == before


def test_the_array_differs_from_a_cells_own_script_only_where_the_task_decides(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Task 0's script lines against cell 0's per-cell script: the header's array and log
    lines, the lines that find the cell, and the cell's run id and perturbation."""
    main(sweep_argv(root, GRID_2X2))
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    capsys.readouterr()
    task = _tasks(root)[0]
    cell = (_slurm(root) / f"{task.run_id}.sbatch").read_text(encoding="utf-8").splitlines()
    array = (_slurm(root) / "job.array.sbatch").read_text(encoding="utf-8").splitlines()
    select = array_select_lines(
        _slurm(root) / "job.array.tasks.txt", 4, _slurm(root) / "job.array.json"
    )
    out = shlex.quote(str(root / "out"))
    expected: list[str] = []
    for line in cell:
        if line == f"RUN_ID={task.run_id}":
            expected.extend(select)
            continue
        if line.startswith(f"# model-fake-{task.run_id}: "):
            expected.append(line.replace(f"model-fake-{task.run_id}", "model-fake-job"))
            continue
        if line.startswith("#   0 s staging"):
            expected.append(line)
            expected.append(
                "# One job array of 4 tasks, at most 1 running at once. Every task has the "
                "--time of the slowest one, 00:20:00."
            )
            continue
        if line == f"#SBATCH --job-name=model-fake-{task.run_id}":
            expected.extend(["#SBATCH --job-name=model-fake-job", "#SBATCH --array=0-3%1"])
            continue
        line = line.replace("%x-%j.", "%x-%A_%a.")
        line = line.replace(f"{task.run_id}.scenes.txt", "job.array.scenes.txt")
        line = line.replace(f"--run-id {task.run_id} ", '--run-id "$RUN_ID" ')
        line = line.replace(f" --perturb {CELLS_2X2[0]}", ' "${CELL_ARGV[@]}"')
        line = line.replace(f"{out}/{task.run_id}", f'{out}/"$RUN_ID"')
        expected.append(line)
    assert array == expected


# --- the lines that find the cell, run by a real bash -------------------------------------

HOSTILE = (
    "--perturb=two words",
    'it\'s a "quoted" value',
    "$HOME $(touch EXPANDED) `touch EXPANDED` ${PATH}",
    "-rf",
    "--",
    "naïve ü 日本語 ✓",
    "back\\slash\\n and a trailing one\\",
    "* ? [a-z] ~ ; & | > EXPANDED < ( ) { } ! #",
    "  spaces before and after  ",
    "",
)


def _select(
    task_map: Path, tasks: int, cwd: Path, task: str | None
) -> subprocess.CompletedProcess[bytes]:
    """Run the selection lines as the job does, then print what they found, NUL-separated.
    The shell gets an environment of its own: no program on PATH, only the task index."""
    assert BASH is not None
    lines = [
        "set -euo pipefail",
        *array_select_lines(task_map, tasks, _record_beside(task_map)),
        'printf \'%s\\0\' "$RUN_ID" "${CELL_ARGV[@]}"',
    ]
    environment = {"PATH": str(cwd / "no-programs")}
    if task is not None:
        environment["SLURM_ARRAY_TASK_ID"] = task
    return subprocess.run(
        [BASH, "--noprofile", "--norc", "-c", "\n".join(lines)],
        env=environment,
        cwd=cwd,
        capture_output=True,
    )


def _record_beside(task_map: Path) -> Path:
    """The record the selection lines name: the array's ``.json`` beside its task map."""
    return task_map.with_name(task_map.name.removesuffix(".tasks.txt") + ".json")


#: What a task that cannot use its map tells the user to do: a submitted array's files are
#: not written again while its record holds the job id, so the record goes first.
AGAIN = "Once no task of this job array is waiting or running, delete its record "


def _found(done: subprocess.CompletedProcess[bytes]) -> list[str]:
    assert done.returncode == 0, done.stderr.decode("utf-8")
    assert done.stdout.endswith(b"\0")
    return done.stdout[:-1].decode("utf-8").split("\0")


def test_a_task_reads_its_values_as_data_whatever_they_contain(tmp_path: Path) -> None:
    """Spaces, both quotes, ``$``, backticks, a leading ``-``, non-ASCII, backslashes, glob
    and shell operators, an empty value: each arrives as the one word it was written as, and
    nothing in it is run. The map's own folder name has the same characters."""
    folder = tmp_path / "-a 'folder' with \"$HOME\" `touch EXPANDED` ü"
    folder.mkdir()
    array = ArrayJob(
        (
            ArrayTask("first", ("--perturb=pose_noise_xy=0,seed=0",)),
            ArrayTask("hostile.run-id_2", HOSTILE),
            ArrayTask("last", tuple(reversed(HOSTILE))),
        ),
        limit=1,
    )
    task_map = folder / "job.array.tasks.txt"
    task_map.write_text(array_task_map(array), encoding="utf-8", newline="\n")
    assert read_array_task_map(task_map.read_text(encoding="utf-8")) == array.tasks
    for index, task in enumerate(array.tasks):
        found = _found(_select(task_map, 3, tmp_path, str(index)))
        assert found == [task.run_id, *task.argv], index
    assert not (tmp_path / "EXPANDED").exists() and not (folder / "EXPANDED").exists()


@pytest.mark.parametrize(
    ("task", "message"),
    [
        ("3", "array task 3 is not in the task map"),
        ("17", "array task 17 is not in the task map"),
        (None, "SLURM_ARRAY_TASK_ID is not a task number"),
        ("", "SLURM_ARRAY_TASK_ID is not a task number"),
        ("-1", "SLURM_ARRAY_TASK_ID is not a task number"),
        ("1; touch EXPANDED", "SLURM_ARRAY_TASK_ID is not a task number"),
        ("$(touch EXPANDED)", "SLURM_ARRAY_TASK_ID is not a task number"),
        ("x[$(touch EXPANDED)]", "SLURM_ARRAY_TASK_ID is not a task number"),
    ],
)
def test_a_task_outside_the_map_stops_with_a_message(
    tmp_path: Path, task: str | None, message: str
) -> None:
    array = ArrayJob(tuple(ArrayTask(f"run-{n}", ("--perturb=seed=0",)) for n in range(3)), 1)
    task_map = tmp_path / "job.array.tasks.txt"
    task_map.write_text(array_task_map(array), encoding="utf-8", newline="\n")
    done = _select(task_map, 3, tmp_path, task)
    error = done.stderr.decode("utf-8")
    assert done.returncode == 1 and done.stdout == b"", error
    assert error.startswith("coperceive: ") and message in error
    assert "Nothing was run." in error
    # What the user can do, and for a task outside the map which tasks exist.
    assert "sbatch" in error or "emit the job again" in error
    if "not in the task map" in error:
        assert "lists tasks 0 to 2" in error and str(task_map) in error
        assert f"{AGAIN}{_record_beside(task_map)} and emit the job again." in error
    assert not (tmp_path / "EXPANDED").exists()


GOOD_MAP = array_task_map(ArrayJob((ArrayTask("run-0", ("--perturb=seed=0", "second")),), 1))
DAMAGED_MAPS = {
    "empty": "",
    "another header": GOOD_MAP.replace(ARRAY_TASKS_HEADER, "coperceive-array-tasks 2"),
    "no header": GOOD_MAP.split("\n", 1)[1],
    "another word": GOOD_MAP.replace("task\t0", "cell\t0"),
    "index not a number": GOOD_MAP.replace("task\t0", "task\tx[$(touch EXPANDED)]"),
    "count not a number": GOOD_MAP.replace("\t2\n", "\ta[$(touch EXPANDED)]\n"),
    "count of zero": GOOD_MAP.replace("\t2\n", "\t0\n").replace("--perturb=seed=0\nsecond\n", ""),
    "fewer lines than the count": GOOD_MAP.replace("second\n", ""),
    "a field too many": GOOD_MAP.replace("\t2\n", "\t2\textra\n"),
    "a run id that climbs": GOOD_MAP.replace("run-0", "../../elsewhere"),
    "a run id with a space": GOOD_MAP.replace("run-0", "run 0"),
    "a run id that expands": GOOD_MAP.replace("run-0", "$(touch EXPANDED)"),
}


@pytest.mark.parametrize("name", sorted(DAMAGED_MAPS))
def test_a_damaged_task_map_stops_the_task_and_is_refused_by_the_reader(
    tmp_path: Path, name: str
) -> None:
    text = DAMAGED_MAPS[name]
    task_map = tmp_path / "job.array.tasks.txt"
    task_map.write_text(text, encoding="utf-8", newline="\n")
    done = _select(task_map, 1, tmp_path, "0")
    error = done.stderr.decode("utf-8")
    assert done.returncode == 1 and done.stdout == b"", (name, error)
    assert "is not what coperceive wrote; do not edit it by hand." in error, name
    assert f"{AGAIN}{_record_beside(task_map)} and emit the job again." in error, name
    assert "Nothing was run." in error, name
    assert not (tmp_path / "EXPANDED").exists(), name
    with pytest.raises(SlurmError, match="not what coperceive writes"):
        read_array_task_map(text)


def test_a_missing_task_map_stops_the_task(tmp_path: Path) -> None:
    done = _select(tmp_path / "gone.tasks.txt", 1, tmp_path, "0")
    error = done.stderr.decode("utf-8")
    assert done.returncode == 1 and "cannot be read" in error
    assert f"{AGAIN}{tmp_path / 'gone.json'} and emit the job again." in error


@pytest.mark.parametrize(
    ("array", "message"),
    [
        (ArrayJob((), 1), "at least one task"),
        (ArrayJob((ArrayTask("a", ("x",)),), 0), "1 to 8 tasks at once"),
        (ArrayJob((ArrayTask("a", ("x",)),), ARRAY_LIMIT_MAX + 1), "1 to 8 tasks at once"),
        (ArrayJob((ArrayTask("a", ("x",)),), 1, "20 minutes"), "not HH:MM:SS"),
        (ArrayJob((ArrayTask("a b", ("x",)),), 1), "run id"),
        (ArrayJob((ArrayTask("../a", ("x",)),), 1), "run id"),
        (ArrayJob((ArrayTask("a", ("x",)), ArrayTask("a", ("y",))), 1), "repeats the run id"),
        (ArrayJob((ArrayTask("a", ()),), 1), "no arguments of its own"),
        (ArrayJob((ArrayTask("a", ("one\ntwo",)),), 1), "one argument per line"),
        (ArrayJob((ArrayTask("a", ("tab\there",)),), 1), "one argument per line"),
        (ArrayJob((ArrayTask("a", ("return\r",)),), 1), "one argument per line"),
    ],
)
def test_an_array_the_map_cannot_carry_is_refused_before_it_is_written(
    array: ArrayJob, message: str
) -> None:
    with pytest.raises(SlurmError, match=message):
        array_task_map(array)


def test_each_task_of_the_emitted_script_finds_its_own_cell(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The emitted script's own lines, up to the end of the selection, under a real bash."""
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    capsys.readouterr()
    assert BASH is not None
    script = (_slurm(root) / "job.array.sbatch").read_text(encoding="utf-8")
    head, found, _ = script.partition('\nmkdir -p "$SCRATCH"\n')
    assert found and "CELL_ARGV=()" in head
    tasks = _tasks(root)
    lines = head + '\nprintf \'%s\\0\' "$RUN_ID" "${CELL_ARGV[@]}"'
    for index in (*range(4), 4):
        environment = {"PATH": str(root / "none"), "SLURM_JOB_ID": "7"}
        environment["SLURM_ARRAY_TASK_ID"] = str(index)
        done = subprocess.run(
            [BASH, "--noprofile", "--norc", "-c", lines], env=environment, capture_output=True
        )
        if index == 4:
            assert done.returncode == 1 and b"array task 4 is not in the task map" in done.stderr
            assert not (root / "scratch").exists()  # stopped before the scratch folder
        else:
            assert _found(done) == [tasks[index].run_id, f"--perturb={CELLS_2X2[index]}"]


# --- the limits ---------------------------------------------------------------------------


def test_the_limits_are_printed_before_anything_is_written(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(sweep_argv(root, GRID_2X2, *ARRAY, "--slurm-array-limit", "3"))
    printed = capsys.readouterr().out.splitlines()
    # 0.01 s/sample is under ten minutes: 600 s doubled is 00:20:00. Four tasks of 1,200 s
    # on 1 CPU each: 4 x 1,200 / 3,600 = 1.333... CPU hours, rounded up to 1.34 (1.33 would
    # be below the bound).
    assert printed[:3] == [
        "array job model-fake-job: 4 cells, at most 3 running at once",
        "time limit per task: 00:20:00",
        "upper bound: 1.34 CPU hours (4 tasks x 00:20:00 x 1 CPU); a task that ends earlier "
        "uses less",
    ]
    assert printed[3:6] == [
        f"wrote {_slurm(root) / 'job.array.sbatch'}",
        f"wrote {_slurm(root) / 'job.array.tasks.txt'}",
        f"wrote {_slurm(root) / 'job.array.json'}",
    ]
    assert printed[6] == "#!/bin/bash"
    script = (_slurm(root) / "job.array.sbatch").read_text(encoding="utf-8")
    assert "#SBATCH --array=0-3%3\n" in script and "#SBATCH --time=00:20:00\n" in script
    record = _record(root)
    # What the cells were made from, for the scoring run (tests/test_sweep_array_scoring.py).
    assert set(cast(dict[str, str], record.pop("made_from"))) == {
        "coperceive",
        "manifest_sha256",
        "model",
        "scenes_root",
        "scenes",
        "agents",
        "source",
        "raw_root",
        "media_roots",
    }
    assert record == {
        "format": "coperceive-sweep-array",
        "format_version": 1,
        "script": ".slurm/job.array.sbatch",
        "task_map": ".slurm/job.array.tasks.txt",
        "tasks": 4,
        "limit": 3,
        "time_limit": "00:20:00",
        "job_id": None,
    }


def test_nothing_is_written_when_writing_is_what_fails(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order itself: the limits are on the screen when the first file would be written."""

    def no_write(*_args: object, **_kwargs: object) -> Path:
        assert "upper bound: 1.34 CPU hours" in capsys.readouterr().out
        raise OSError("stopped by the test before the first file")

    monkeypatch.setattr(sweep_module, "write_plan", no_write)
    assert _code(sweep_argv(root, GRID_2X2, *ARRAY)) == 1
    assert "stopped by the test" in capsys.readouterr().err
    assert not (root / "out").exists()


def _array_plan(
    root: Path,
    tasks: int,
    gres: str | None,
    *,
    source: Path = FAKE,
    model: str = "default",
    pinned: PinnedTime | None = None,
    **resources: object,
) -> SlurmPlan:
    """An array plan of a fake model with some of its manifest resources changed."""
    payload = cast(dict[str, Any], yaml.safe_load(source.read_text(encoding="utf-8")))
    payload["models"][model]["resources"].update(resources)
    manifest = parse_manifest(payload, source=source)
    array = ArrayJob(tuple(ArrayTask(f"run-{n}", ("--perturb=seed=0",)) for n in range(tasks)), 2)
    return plan_sbatch(
        manifest,
        select_model(manifest, model),
        scenes_root=root / "scenes",
        scenes={"coop": read_scene(root / "scenes" / "coop")},
        run_id="grid",
        out_root=root / "out",
        options=RunOptions(),
        python=Path("/opt/venv/bin/python"),
        logs_dir=root / "logs",
        results_dir=root / "results",
        partition="test-partition",
        scratch_template="/scratch/$USER/$SLURM_JOB_ID",
        gres=gres,
        constraint="feata|featb" if gres is not None else None,
        array=array,
        pinned=pinned,
    )


def test_the_upper_bound_counts_gpus_when_a_task_asks_for_one(root: Path) -> None:
    samples = len(pose_times(read_scene(root / "scenes" / "coop")))
    # 1,000 s per sample: an estimate of 1,000 x samples s, rounded up to ten minutes and
    # doubled. Three tasks holding two GPUs each for that long.
    plan = _array_plan(root, 3, "gpu:typea:2", gpu=True, cpus=8, seconds_per_sample=1000.0)
    seconds = -(-1000 * samples // 600) * 600 * 2
    assert clock_seconds(plan.time) == seconds
    limits = array_limits(plan)
    assert (limits.cells, limits.limit, limits.resource, limits.per_task) == (3, 2, "GPU", 2)
    assert limits.hours == pytest.approx(3 * seconds * 2 / 3600)
    # The scene has 7 samples: 7,000 s -> 7,200 s -> doubled, 14,400 s = 04:00:00 per task;
    # 3 tasks x 4 h x 2 GPUs = 24 GPU hours.
    assert (samples, plan.time) == (7, "04:00:00")
    assert limits.lines()[2] == (
        "upper bound: 24.00 GPU hours (3 tasks x 04:00:00 x 2 GPUs); "
        "a task that ends earlier uses less"
    )
    header = plan.script.splitlines()
    assert "#SBATCH --gres=gpu:typea:2" in header
    assert '#SBATCH --constraint="feata|featb"' in header
    assert "#SBATCH --array=0-2%2" in header and "#SBATCH --cpus-per-task=8" in header
    assert f"#SBATCH --output={root / 'logs'}/%x-%A_%a.out" in header
    assert f"#SBATCH --error={root / 'logs'}/%x-%A_%a.err" in header

    # The manifest's own default, gpu:1, counts one GPU; a CPU model counts its CPUs.
    assert array_limits(_array_plan(root, 3, None, gpu=True)).per_task == 1
    cpu = array_limits(_array_plan(root, 5, None, cpus=6))
    assert (cpu.resource, cpu.per_task) == ("CPU", 6)
    assert cpu.hours == pytest.approx(5 * 1200 * 6 / 3600)  # 10.00 CPU hours
    assert cpu.lines()[2].startswith("upper bound: 10.00 CPU hours (5 tasks x 00:20:00 x 6 CPUs)")


@pytest.mark.parametrize(
    ("cells", "time", "per_task", "printed"),
    [
        (1, "00:00:01", 1, "0.01"),  # 1 s is 0.00028 h: never printed as 0.00
        (1, "00:00:36", 1, "0.01"),  # exactly one hundredth of an hour
        (1, "00:00:37", 1, "0.02"),
        (4, "00:20:00", 1, "1.34"),  # 1.333...
        (2, "00:20:00", 1, "0.67"),  # 0.666...
        (1, "01:00:00", 1, "1.00"),
        (7, "00:10:00", 3, "3.50"),  # 12,600 s exactly
        (64, "100:00:00", 8, "51200.00"),
    ],
)
def test_the_upper_bound_is_rounded_up_never_down(
    cells: int, time: str, per_task: int, printed: str
) -> None:
    limits = ArrayLimits("model-fake-job", cells, 1, time, "CPU", per_task)
    assert limits.lines()[2].startswith(f"upper bound: {printed} CPU hours (")
    assert float(printed) >= limits.hours > float(printed) - 0.01


def test_an_array_of_a_model_with_a_dependency_keeps_the_estimate_together(root: Path) -> None:
    """The estimate's sentence runs over three lines for a model with a dependency; the
    array's own line comes after it. The dependency's run comes home under the task's run id."""
    plan = _array_plan(root, 2, None, source=FAKE.with_name("model-two.yaml"), model="b")
    lines = plan.script.splitlines()
    assert lines[1].startswith("# model-fake-grid: emitted by coperceive model run in Slurm mode;")
    assert lines[2].startswith("#   0 s staging + 0 s conversion + 0.02 s/sample x ")
    assert lines[2].endswith(" samples, rounded up to 10 min, doubled.")
    assert lines[3] == (
        "#   summed over the models this run needs: a 0 s staging + 0 s conversion + 0.01 "
        "s/sample; b 0 s staging + 0 s conversion + 0.01 s/sample."
    )
    assert lines[4] == (
        "# One job array of 2 tasks, at most 2 running at once. Every task has the --time of "
        "the slowest one, 00:20:00."
    )
    assert lines[5].startswith("# Compute nodes install nothing")
    out = shlex.quote(str(root / "out"))
    first = lines.index(f'rsync -a "$SCRATCH/out/$RUN_ID/" {out}/"$RUN_ID"/')
    dependency = f'{out}/"$RUN_ID-a"'
    assert lines[first : first + 11] == [
        f'rsync -a "$SCRATCH/out/$RUN_ID/" {out}/"$RUN_ID"/',
        'if [ -d "$SCRATCH/out/$RUN_ID-a" ]; then',
        f'  mkdir -p {out}/"$RUN_ID-a"',
        "  # Scores at home are those of the boxes that are replaced now: their record goes first.",
        '  for boxes in "$SCRATCH/out/$RUN_ID-a"/*/boxes.parquet; do',
        "    scene=${boxes%/boxes.parquet}",
        "    scene=${scene##*/}",
        f'    [ ! -e {dependency}/"$scene"/boxes.parquet ] || '
        f"rm -f {dependency}/evaluation.json {dependency}/evaluation.failed.json",
        "  done",
        f'  rsync -a "$SCRATCH/out/$RUN_ID-a/" {out}/"$RUN_ID-a"/',
        "fi",
    ]
    assert lines[first + 11].endswith("<<'PY' || true")  # environment.json, and then the results
    record = '"$SCRATCH/out/$RUN_ID/environment.json"'
    assert lines[-4:] == [
        f'[ ! -f {record} ] || rsync -a {record} {out}/"$RUN_ID"/',
        ")",
        f'echo "done:" {out}/"$RUN_ID" "(exit $RC)"',
        'exit "$RC"',
    ]
    assert BASH is not None
    assert subprocess.run([BASH, "-n", "-c", plan.script], capture_output=True).returncode == 0


def test_an_array_refuses_a_pinned_time_limit(root: Path) -> None:
    """A pinned limit is the job spec of one run; a job array has none, so the two are
    refused together, before anything is planned."""
    pinned = PinnedTime("00:20:00", 1, (EstimatePart("default", "manifest", 0.0, 0.0, 0.01),))
    with pytest.raises(SlurmError, match="A job array cannot take a pinned time limit"):
        _array_plan(root, 2, None, pinned=pinned)


def test_the_arrays_time_limit_is_the_slowest_cells(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real: Callable[..., SlurmPlan] = sweep_module.plan_sbatch
    seen: list[str] = []

    def slower_third(*args: Any, **kwargs: Any) -> SlurmPlan:
        plan = real(*args, **kwargs)
        if kwargs.get("array") is None:
            seen.append(plan.time)
            if len(seen) == 3:
                return replace(plan, time="01:30:00")
        return plan

    monkeypatch.setattr(sweep_module, "plan_sbatch", slower_third)
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    printed = capsys.readouterr().out.splitlines()
    assert seen == ["00:20:00"] * 4
    # Four tasks of 5,400 s on 1 CPU: 6.00 CPU hours.
    assert printed[1] == "time limit per task: 01:30:00"
    assert printed[2].startswith("upper bound: 6.00 CPU hours (4 tasks x 01:30:00 x 1 CPU)")
    script = (_slurm(root) / "job.array.sbatch").read_text(encoding="utf-8")
    assert "#SBATCH --time=01:30:00\n" in script
    assert "Every task has the --time of the slowest one, 01:30:00." in script
    assert _record(root)["time_limit"] == "01:30:00"


def test_a_limit_above_the_cell_count_is_the_cell_count(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(sweep_argv(root, "pose_noise_xy: [0.0, 1.0]", *ARRAY, "--slurm-array-limit", "8"))
    printed = capsys.readouterr().out.splitlines()
    assert printed[0] == "array job model-fake-job: 2 cells, at most 2 running at once"
    assert "#SBATCH --array=0-1%2\n" in (_slurm(root) / "job.array.sbatch").read_text(
        encoding="utf-8"
    )


def test_the_sweeps_own_request_and_plugin_interpreter_reach_both_forms(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--slurm-gres``, ``--slurm-constraint`` and ``--plugin-python`` are the sweep's own
    values in the array and in every per-cell script; outer whitespace is dropped."""
    own = ("--slurm-gres", " gpu:typea:1 ", "--slurm-constraint", "feata|featb")
    own += ("--plugin-python", sys.executable)
    main(sweep_argv(root, TWO_CELLS, *own))
    main(sweep_argv(root, TWO_CELLS, *ARRAY, *own))
    printed = capsys.readouterr().out
    # One GPU for 1,200 s, twice: 0.67 GPU hours.
    assert "upper bound: 0.67 GPU hours (2 tasks x 00:20:00 x 1 GPU)" in printed
    scripts = sorted(_slurm(root).glob("*.sbatch"))
    assert len(scripts) == 3
    for path in scripts:
        lines = path.read_text(encoding="utf-8").splitlines()
        assert "#SBATCH --gres=gpu:typea:1" in lines, path.name
        assert '#SBATCH --constraint="feata|featb"' in lines, path.name
        (run,) = [line for line in lines if " -m coperceive model run " in line]
        assert f" --plugin-python {shlex.quote(sys.executable)}" in run, path.name
    assert _code(sweep_argv(root, TWO_CELLS, "--plugin-python", "relative/python")) == 1
    assert "--plugin-python: give a full path" in capsys.readouterr().err


# --- refusals ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "needles"),
    [
        (("--max-cells", "3"), ("4 cells (4 perturbation combinations x 1 seed)", "--max-cells")),
        (("--slurm-array-limit", "9"), ("--slurm-array-limit must be 1 to 8", "got 9")),
        (("--slurm-array-limit", "0"), ("--slurm-array-limit must be 1 to 8", "got 0")),
        (("--slurm-array-limit", "-2"), ("--slurm-array-limit must be 1 to 8", "got -2")),
        (("--slurm-gres", "gpu:1; touch X"), ("--slurm-gres", "gpu:<count>")),
        (("--slurm-constraint", "a b"), ("--slurm-constraint", "feature names")),
    ],
)
def test_a_grid_or_a_limit_over_its_cap_is_refused_and_nothing_is_written(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    scheduler: FakeScheduler,
    extra: tuple[str, ...],
    needles: tuple[str, ...],
) -> None:
    assert _code(sweep_argv(root, GRID_2X2, *ARRAY, "--submit", *extra)) == 1
    captured = capsys.readouterr()
    for needle in needles:
        assert needle in captured.err
    assert "array job" not in captured.out and "wrote" not in captured.out
    assert not (root / "out").exists() and scheduler.calls() == []


def test_the_limit_refusal_says_what_to_change(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _code(sweep_argv(root, GRID_2X2, *ARRAY, "--slurm-array-limit", "64")) == 1
    assert capsys.readouterr().err.strip() == (
        "--slurm-array-limit must be 1 to 8 cells running at once, got 64. Choose a number in "
        "that range; for more at once leave out --slurm-array and submit the per-cell scripts "
        "under your site's own policy."
    )


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (("--slurm-array",), "--slurm-array needs --slurm"),
        (("--slurm-array-limit", "2"), "--slurm-array-limit needs --slurm-array"),
        (("--slurm", "--slurm-array-limit", "2"), "--slurm-array-limit needs --slurm-array"),
        (("--submit",), "--submit needs --slurm and --slurm-array"),
        (("--slurm", "--submit"), "--submit needs --slurm and --slurm-array"),
    ],
)
def test_the_array_flags_need_each_other(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    scheduler: FakeScheduler,
    flags: tuple[str, ...],
    message: str,
) -> None:
    argv = ["robustness", "sweep", GRID_2X2, "--manifest", str(FAKE)]
    argv += ["--scenes", str(root / "scenes"), "--out", str(root / "out"), *flags]
    assert _code(argv) == 1
    assert message in capsys.readouterr().err
    assert not (root / "out").exists() and scheduler.calls() == []


# --- submission -------------------------------------------------------------------------


def test_only_submit_submits_and_only_once(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    script = _slurm(root) / "job.array.sbatch"
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    assert "no job submitted" in capsys.readouterr().out
    assert scheduler.calls() == [] and _record(root)["job_id"] is None
    written = _array_files(root)

    main(sweep_argv(root, GRID_2X2, *ARRAY, "--submit"))
    printed = capsys.readouterr().out.splitlines()
    assert printed[0].startswith("array job model-fake-job: 4 cells")  # the limits come first
    assert printed[-3:] == [
        "job 4242",
        "submitted 1 job array for 4 cells; see it with robustness status",
        COLLECT,
    ]
    assert scheduler.calls() == [f"sbatch {script}"]
    assert _record(root)["job_id"] == "4242"
    submitted = _array_files(root)
    assert {name: data for name, data in submitted.items() if name != "job.array.json"} == {
        name: data for name, data in written.items() if name != "job.array.json"
    }

    # The same command without --submit again: the submitted files and the job id stay.
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    printed = capsys.readouterr().out.splitlines()
    assert printed[3:6] == [
        f"kept {script}",
        f"kept {_slurm(root) / 'job.array.tasks.txt'}",
        f"kept {_slurm(root) / 'job.array.json'}",
    ]
    assert printed[-2:] == [
        "already submitted as job array 4242; see it with robustness status",
        COLLECT,
    ]
    assert _array_files(root) == submitted and scheduler.calls() == [f"sbatch {script}"]

    # A second --submit would run every cell again: refused, with what to do instead.
    assert _code(sweep_argv(root, GRID_2X2, *ARRAY, "--submit")) == 1
    error = capsys.readouterr().err
    assert "already submitted as job array 4242" in error and "robustness status" in error
    assert str(_slurm(root) / "job.array.json") in error
    assert scheduler.calls() == [f"sbatch {script}"] and _array_files(root) == submitted

    # Another sweep under the same run id would change what a waiting task runs: refused.
    assert _code(sweep_argv(root, "pose_noise_xy: [0.0, 2.0]", *ARRAY)) == 1
    error = capsys.readouterr().err
    assert "Job array 4242 was submitted" in error and "another --run-id" in error
    assert _array_files(root) == submitted and scheduler.calls() == [f"sbatch {script}"]


def test_a_refused_submission_records_no_job(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    scheduler.answer("sbatch", [], status=1)
    assert _code(sweep_argv(root, GRID_2X2, *ARRAY, "--submit")) == 1
    assert "sbatch failed" in capsys.readouterr().err
    assert _record(root)["job_id"] is None
    scheduler.answer("sbatch", ["something else"])
    assert _code(sweep_argv(root, GRID_2X2, *ARRAY, "--submit")) == 1
    assert "unexpected sbatch output" in capsys.readouterr().err
    assert _record(root)["job_id"] is None
    assert not (_slurm(root) / "job.array.submitting").exists()


# --- sweep.json ---------------------------------------------------------------------------

SWEEP_KEYS = [
    "format",
    "format_version",
    "model",
    "dataset",
    "eval",
    "grid",
    "cells",
    "aggregates",
    "charts",
]


def _evaluate(
    root: Path, definition: str = TWO_CELLS, out: str = "out"
) -> tuple[bytes, dict[str, object]]:
    """The sweep itself (no Slurm flag), as it is run once the tasks have come home."""
    argv = ["robustness", "sweep", definition, "--manifest", str(FAKE), "--run-id", "job"]
    main([*argv, "--scenes", str(root / "scenes"), "--out", str(root / out)])
    data = (root / out / "sweep.json").read_bytes()
    return data, cast(dict[str, object], json.loads(data))


def test_sweep_json_is_unchanged_without_an_array(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(sweep_argv(root, TWO_CELLS))  # per-cell scripts under out/.slurm: no record
    per_cell_bytes, document = _evaluate(root)
    plain_bytes, _ = _evaluate(root, out="plain")  # a folder no script was ever written to
    capsys.readouterr()
    # The same bytes, with the nine keys of the format and nothing else.
    assert per_cell_bytes == plain_bytes
    assert list(document) == SWEEP_KEYS
    assert plain_bytes == (json.dumps(document, indent=2) + "\n").encode()
    validate_schema(document, SCHEMA)


def test_sweep_json_records_the_array_that_ran_its_cells(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(sweep_argv(root, TWO_CELLS, *ARRAY, "--submit"))
    _, document = _evaluate(root)
    capsys.readouterr()
    assert list(document) == [*SWEEP_KEYS, "slurm_array"]
    assert document["slurm_array"] == {
        "script": ".slurm/job.array.sbatch",
        "task_map": ".slurm/job.array.tasks.txt",
        "tasks": 2,
        "limit": 1,
        "time_limit": "00:20:00",
        "job_id": "4242",
    }
    validate_schema(document, SCHEMA)
    cells = cast(list[dict[str, object]], document["cells"])
    assert [cell["run_id"] for cell in cells] == [task.run_id for task in _tasks(root)]
    # Without the block the document is the one a sweep without an array writes.
    without = {key: value for key, value in document.items() if key != "slurm_array"}
    validate_schema(without, SCHEMA)

    # A sweep over other cells under the same run id, whose runs are complete, is not that
    # array's: no block. (tests/test_sweep_array_scoring.py: without those runs it is refused.)
    _evaluate(root, "pose_noise_xy: [0.0, 2.0]", out="elsewhere")
    for run in (root / "elsewhere").glob("job-*"):
        shutil.copytree(run, root / "out" / run.name, dirs_exist_ok=True)
    _, other = _evaluate(root, "pose_noise_xy: [0.0, 2.0]")
    capsys.readouterr()
    assert list(other) == SWEEP_KEYS


def test_the_schema_takes_documents_with_and_without_the_block_and_refuses_a_wrong_one(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(sweep_argv(root, TWO_CELLS, *ARRAY))
    _, document = _evaluate(root)
    capsys.readouterr()
    block = cast(dict[str, object], document["slurm_array"])
    assert block["job_id"] is None  # written, never submitted
    validate_schema(document, SCHEMA)
    # A document as every earlier release wrote it (no block) stays valid.
    validate_schema({key: document[key] for key in SWEEP_KEYS}, SCHEMA)
    changes: list[dict[str, object]] = [
        {"limit": 9},
        {"limit": 0},
        {"tasks": 0},
        {"job_id": 4242},
        {"job_id": ""},
        {"time_limit": "soon"},
        {"script": ""},
        {"extra": True},
        {"task_map": None},
    ]
    for change in changes:
        with pytest.raises(SchemaError, match="slurm_array"):
            validate_schema({**document, "slurm_array": {**block, **change}}, SCHEMA)
    for key in block:
        missing = {name: value for name, value in block.items() if name != key}
        with pytest.raises(SchemaError, match="slurm_array"):
            validate_schema({**document, "slurm_array": missing}, SCHEMA)


# --- status -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("word", "state"),
    [
        ("PENDING", JobState.PENDING),
        ("RUNNING", JobState.RUNNING),
        ("COMPLETED", JobState.COMPLETED),
        ("FAILED", JobState.FAILED),
        ("TIMEOUT", JobState.FAILED),
        ("NODE_FAIL", JobState.FAILED),
        ("CANCELLED", JobState.CANCELLED),
        ("CANCELLED by 1000", JobState.CANCELLED),
        ("CANCELLED+", JobState.CANCELLED),
        ("COMPLETING", JobState.RUNNING),
        ("OUT_OF_MEMORY", JobState.FAILED),
        ("SOMETHING_NEW", JobState.UNKNOWN),
    ],
)
def test_a_task_is_in_the_state_the_scheduler_wrote(word: str, state: JobState) -> None:
    found = parse_array_task_states(f"77_2|{word}\n", "77", 4)
    assert found == {2: (state, word.split()[0].rstrip("+"))}


def test_a_task_and_a_whole_job_share_one_mapping_of_slurm_states() -> None:
    """An array task's state word maps as experiment status maps a whole job's: every word
    of the app's ``map_slurm_state``, and a word it does not list, gives the same state."""
    rust = Path(__file__).parents[1] / "src-tauri" / "src" / "slurm_adapter.rs"
    source = rust.read_text(encoding="utf-8")
    body = source[source.index("pub fn map_slurm_state") :]
    body = body[: body.index("\n}\n")]
    words = re.findall(r'"([a-z_]+)"', body)
    assert len(words) >= 19 and "completing" in words and "out_of_memory" in words

    def whole_job(word: str) -> JobState:
        def runner(argv: Sequence[str], *, stdin: str | None = None) -> str:
            return f"{word}\n"

        return SlurmAdapter(runner).job_state("77")[0]

    for word in [*words, "revoked"]:
        for written in (word.upper(), f"{word.upper()}+", f"{word.upper()} by 1000"):
            task = parse_array_task_states(f"77_1|{written}\n", "77", 2)[1][0]
            assert task is whole_job(written), written


def test_only_this_arrays_own_task_lines_count() -> None:
    text = "\n".join(
        [
            "77_0|COMPLETED",
            " 77_1 | RUNNING ",
            "77_[2-3%1]|PENDING",
            "77_9|RUNNING",  # beyond the map
            "78_1|FAILED",  # another job
            "777_1|FAILED",
            "77|FAILED",  # no task index
            "77_1.batch|FAILED",  # a step, not a task
            "77_x|FAILED",
            "77_²|FAILED",
            "77_2",  # no state
            "77_3|",
            "",
            "garbage",
        ]
    )
    assert parse_array_task_states(text, "77", 4) == {
        0: (JobState.COMPLETED, "COMPLETED"),
        1: (JobState.RUNNING, "RUNNING"),
        2: (JobState.PENDING, "PENDING"),
        3: (JobState.PENDING, "PENDING"),
    }


@pytest.mark.parametrize(
    ("spec", "tasks"),
    [
        ("[0-3]", [0, 1, 2, 3]),
        ("[2-3%1]", [2, 3]),
        ("[1,3-7:2%2]", [1, 3, 5]),
        ("[5]", [5]),
        ("[4-99999999]", [4, 5]),
        ("[0-3", []),
        ("[a-b]", []),
        ("[0-3:0]", []),
        ("[]", []),
        ("[1,,2]", []),
    ],
)
def test_a_line_for_several_waiting_tasks_names_each_of_them(spec: str, tasks: list[int]) -> None:
    found = parse_array_task_states(f"77_{spec}|PENDING\n77_0|RUNNING\n", "77", 6)
    # A task with a line of its own keeps that line's state.
    expected = {index: (JobState.PENDING, "PENDING") for index in tasks}
    expected[0] = (JobState.RUNNING, "RUNNING")
    assert found == expected


class Answers:
    """A runner that answers by program name, or fails as a missing program would."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], *, stdin: str | None = None) -> str:
        self.calls.append(list(argv))
        if argv[0] not in self.answers:
            raise SchedulerError(f"{argv[0]} is not on PATH")
        return self.answers[argv[0]]


def test_the_queue_wins_over_the_accounting_and_either_may_be_silent() -> None:
    both = Answers(
        {
            "sacct": "77_0|COMPLETED\n77_1|RUNNING\n77_[2-3]|PENDING\n",
            "squeue": "77_1|COMPLETING\n77_2|RUNNING\n",
        }
    )
    answer = SlurmAdapter(both).array_task_states("77", 5)
    assert answer.states == {
        0: (JobState.COMPLETED, "COMPLETED"),
        1: (JobState.RUNNING, "COMPLETING"),
        2: (JobState.RUNNING, "RUNNING"),
        3: (JobState.PENDING, "PENDING"),
    }
    assert answer.unanswered == ()
    assert both.calls == [
        ["sacct", "-j", "77", "-n", "-X", "-P", "-o", "JobID,State"],
        ["squeue", "-h", "-r", "-j", "77", "-o", "%i|%T"],
    ]
    only_queue = SlurmAdapter(Answers({"squeue": "77_0|PENDING\n"})).array_task_states("77", 2)
    assert only_queue.states == {0: (JobState.PENDING, "PENDING")}
    assert only_queue.unanswered == ("sacct",)
    only_accounting = SlurmAdapter(Answers({"sacct": "77_1|FAILED\n"})).array_task_states("77", 2)
    assert only_accounting.states == {1: (JobState.FAILED, "FAILED")}
    assert only_accounting.unanswered == ("squeue",)
    with pytest.raises(SchedulerError, match="Neither sacct nor squeue answered for job 77"):
        SlurmAdapter(Answers({})).array_task_states("77", 2)
    silent = Answers({"sacct": "", "squeue": ""})
    for bad in ("", "77_1", "77; touch X", "-j", "７７"):
        with pytest.raises(SchedulerError, match="not a job id"):
            SlurmAdapter(silent).array_task_states(bad, 2)
    assert silent.calls == []


def _status(root: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, list[str], str]:
    capsys.readouterr()
    code = _code(["robustness", "status", "--out", str(root / "out"), "--run-id", "job"])
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err


def test_status_prints_the_schedulers_state_of_every_cell(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    six = "pose_noise_xy: [0.0, 1.0, 2.0]\nseeds: [0, 1]"
    main(sweep_argv(root, six, *ARRAY, "--slurm-array-limit", "2", "--submit"))
    run_ids = [task.run_id for task in _tasks(root)]
    scheduler.answer(
        "sacct",
        [
            "4242_0|COMPLETED",
            "4242_1|FAILED",
            "4242_2|CANCELLED by 1000",
            "4242_3|RUNNING",
            "4242_[4-5%2]|PENDING",
            "4243_0|FAILED",
        ],
    )
    scheduler.answer("squeue", ["4242_3|RUNNING", "4242_4|PENDING", "4242_5|PENDING"])
    code, lines, error = _status(root, capsys)
    assert (code, error) == (0, "")
    assert lines == [
        "array job 4242: 6 cells",
        f"cell 0: completed {run_ids[0]}",
        f"cell 1: failed {run_ids[1]}",
        f"cell 2: cancelled {run_ids[2]}",
        f"cell 3: running {run_ids[3]}",
        f"cell 4: pending {run_ids[4]}",
        f"cell 5: pending {run_ids[5]}",
        "pending 2, running 1, completed 1, failed 1, cancelled 1",
    ]
    assert scheduler.calls()[-2:] == [
        "sacct -j 4242 -n -X -P -o JobID,State",
        "squeue -h -r -j 4242 -o %i|%T",
    ]

    # Words map as experiment status maps a whole job's, and a word that is not the state's
    # own name is shown beside it; a task the scheduler does not list is unknown.
    scheduler.answer("sacct", ["4242_0|TIMEOUT", "4242_1|OUT_OF_MEMORY", "4242_2|COMPLETED"])
    scheduler.answer("squeue", ["4242_3|COMPLETING"], status=0)
    code, lines, error = _status(root, capsys)
    assert (code, error) == (0, "")
    assert lines == [
        "array job 4242: 6 cells",
        f"cell 0: failed {run_ids[0]} (the scheduler says TIMEOUT)",
        f"cell 1: failed {run_ids[1]} (the scheduler says OUT_OF_MEMORY)",
        f"cell 2: completed {run_ids[2]}",
        f"cell 3: running {run_ids[3]} (the scheduler says COMPLETING)",
        f"cell 4: unknown {run_ids[4]} (the scheduler lists no such task)",
        f"cell 5: unknown {run_ids[5]} (the scheduler lists no such task)",
        "running 1, completed 1, failed 2, unknown 2",
    ]

    # A word the mapping does not list: unknown, with the scheduler's own word.
    scheduler.answer("sacct", ["4242_0|REVOKED", "4242_1|COMPLETED"])
    scheduler.answer("squeue", [], status=0)
    code, lines, error = _status(root, capsys)
    assert (code, error) == (0, "")
    assert lines[1:3] == [
        f"cell 0: unknown {run_ids[0]} (the scheduler says REVOKED)",
        f"cell 1: completed {run_ids[1]}",
    ]


def test_status_says_when_the_scheduler_gives_no_or_half_an_answer(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    main(sweep_argv(root, TWO_CELLS, *ARRAY, "--submit"))
    run_ids = [task.run_id for task in _tasks(root)]
    # A finished array has left the queue: squeue fails, the accounting still answers.
    scheduler.answer("squeue", [], status=1)
    scheduler.answer("sacct", ["4242_0|COMPLETED", "4242_1|COMPLETED"])
    code, lines, _ = _status(root, capsys)
    assert code == 0 and lines[1:] == [
        f"cell 0: completed {run_ids[0]}",
        f"cell 1: completed {run_ids[1]}",
        "completed 2",
    ]
    # No accounting: a task that left the queue cannot be told apart, and status says so.
    scheduler.answer("sacct", [], status=1)
    scheduler.answer("squeue", ["4242_1|RUNNING"])
    code, lines, _ = _status(root, capsys)
    assert code == 0 and lines[1:] == [
        f"cell 0: unknown {run_ids[0]} (the scheduler lists no such task)",
        f"cell 1: running {run_ids[1]}",
        "running 1, unknown 1",
        "sacct gave no answer: a task that has left the queue shows as unknown, whatever its "
        "result",
    ]
    scheduler.answer("squeue", [], status=1)
    code, lines, error = _status(root, capsys)
    assert code == 1 and lines == []
    assert "Neither sacct nor squeue answered for job 4242" in error and "try again" in error
    (scheduler.folder / "sacct").unlink()
    (scheduler.folder / "squeue").unlink()
    code, _, error = _status(root, capsys)
    assert code == 1 and "sacct is not on PATH" in error and "squeue is not on PATH" in error


def test_status_needs_a_submitted_array(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    code, lines, error = _status(root, capsys)
    assert code == 1 and lines == []
    assert "No job array is recorded for run id 'job'" in error and "--slurm-array" in error
    main(sweep_argv(root, TWO_CELLS, *ARRAY))
    code, lines, error = _status(root, capsys)
    assert code == 1 and lines == []
    assert "was written but not submitted" in error and "--submit" in error
    # A record that is not a record, and a record without its task map, are named.
    record = _slurm(root) / "job.array.json"
    good = record.read_text(encoding="utf-8")
    record.write_text(good.replace("null", '"4242; touch X"'), encoding="utf-8")
    code, _, error = _status(root, capsys)
    assert code == 1 and "is not a coperceive-sweep-array version 1 record" in error
    # A record whose paths are not this run's own is refused, not followed.
    elsewhere = good.replace(".slurm/job.array.tasks.txt", "../scenes/coop/scene.json")
    record.write_text(elsewhere.replace("null", '"4242"'), encoding="utf-8")
    code, _, error = _status(root, capsys)
    assert code == 1 and "is not a coperceive-sweep-array version 1 record" in error
    code = _code(["robustness", "status", "--out", str(root / "out"), "--run-id", "../x"])
    assert code == 1 and "run id" in capsys.readouterr().err
    # Numbers the writer cannot write: more at once than the maximum, no task, no time.
    changes = (('"limit": 1', '"limit": 99'), ('"tasks": 2', '"tasks": 0'), ("00:20:00", "soon"))
    for old, new in changes:
        assert old in good
        record.write_text(good.replace(old, new).replace("null", '"4242"'), encoding="utf-8")
        code, _, error = _status(root, capsys)
        assert code == 1 and "is not a coperceive-sweep-array version 1 record" in error, new
    # While a cell has no complete run, a sweep that cannot read the record runs no model.
    argv = ["robustness", "sweep", TWO_CELLS, "--manifest", str(FAKE), "--run-id", "job"]
    assert _code([*argv, "--scenes", str(root / "scenes"), "--out", str(root / "out")]) == 1
    assert "Nothing was run or scored. " in capsys.readouterr().err
    damaged = record.read_text(encoding="utf-8")
    record.write_text(good, encoding="utf-8")
    _evaluate(root)
    record.write_text(damaged, encoding="utf-8")
    # Such a record never reaches sweep.json, which would then fail its own schema.
    _, document = _evaluate(root)
    assert list(document) == SWEEP_KEYS
    # Emission stops at a damaged record too (it may belong to a submitted array), and the
    # advice it gives works: delete the file, emit again.
    assert _code(sweep_argv(root, TWO_CELLS, *ARRAY)) == 1
    error = capsys.readouterr().err
    assert "is not a coperceive-sweep-array version 1 record" in error
    assert "delete that file and emit the job again" in error and "another --run-id" in error
    assert str(record) in error
    record.unlink()
    assert _code(sweep_argv(root, TWO_CELLS, *ARRAY)) == 0
    assert _record(root)["job_id"] is None
    # A record of a submitted array without its task map: status and emission both stop.
    record.write_text(good.replace("null", '"4242"'), encoding="utf-8")
    (_slurm(root) / "job.array.tasks.txt").unlink()
    code, _, error = _status(root, capsys)
    assert code == 1 and "cannot be read" in error and "emit the job again" in error
    # Emitting again is refused while the record of a submitted array is there: the advice
    # says what has to come first.
    assert "once no task of this job array is waiting or running, delete the record" in error
    assert _code(sweep_argv(root, TWO_CELLS, *ARRAY)) == 1
    error = capsys.readouterr().err
    assert "Job array 4242 was submitted" in error and "missing or damaged" in error
    assert "another --run-id" in error
    assert scheduler.calls() == []


# --- every task runs its own cell: the whole script, task by task -------------------------


def _run_task(root: Path, script: Path, index: int) -> subprocess.CompletedProcess[bytes]:
    """Run the emitted script as task ``index`` of array job 4242, as a scheduler would: a
    real bash with the job's variables. Its shell has the system's own programs and a
    stand-in ``module`` (the interpreter of a virtual environment is loaded as a module);
    the script itself calls no scheduler program."""
    assert BASH is not None and RSYNC is not None
    tools = root / "tools"
    if not tools.exists():
        tools.mkdir()
        module = tools / "module"
        module.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        module.chmod(module.stat().st_mode | stat.S_IEXEC)
    # The test's own environment (the interpreter may need it), without a `module` function
    # a submitting shell exported, and with the variables of this task.
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("BASH_FUNC_")
    }
    environment.update(
        {
            "PATH": os.pathsep.join([str(tools), str(Path(RSYNC).parent), "/usr/bin", "/bin"]),
            "HOME": str(root),
            "USER": "tester",
            "PYTHONDONTWRITEBYTECODE": "1",  # the job imports the checkout: leave it clean
            "SLURM_JOB_ID": str(4242 + index),
            "SLURM_ARRAY_JOB_ID": "4242",
            "SLURM_ARRAY_TASK_ID": str(index),
        }
    )
    return subprocess.run(
        [BASH, "--noprofile", "--norc", str(script)], env=environment, cwd=root, capture_output=True
    )


def test_the_tasks_of_the_array_run_their_cells_and_the_sweep_collects_them(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    """The emitted script, run once per task index by a real bash with the job's variables,
    as a scheduler would: each task writes the run of its own cell, and the sweep run again
    without the Slurm flags scores those runs without running a model."""
    argv = sweep_argv(root, TWO_CELLS, *ARRAY, "--submit", python=sys.executable)
    main(argv)
    tasks = _tasks(root)
    script = _slurm(root) / "job.array.sbatch"
    for index, task in enumerate(tasks):
        done = _run_task(root, script, index)
        assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
        run = json.loads((root / "out" / task.run_id / "run.json").read_text(encoding="utf-8"))
        assert run["provenance"]["perturbation"]["pose_noise_xy"] == float(index)
        assert (root / "results" / str(4242 + index) / task.run_id / "run.json").is_file()
        assert not (root / "scratch" / str(4242 + index)).exists()  # the trap removed it
    runs = sorted(path.name for path in (root / "out").iterdir() if path.name != ".slurm")
    assert runs == sorted(task.run_id for task in tasks)

    capsys.readouterr()
    _, document = _evaluate(root)
    printed = capsys.readouterr().out
    assert printed.count("[0 run, 1 skipped, 0 cached]") == 2  # scored, no model work
    cells = cast(list[dict[str, object]], document["cells"])
    assert [cell["run_id"] for cell in cells] == [task.run_id for task in tasks]
    assert cast(dict[str, object], document["slurm_array"])["job_id"] == "4242"
    validate_schema(document, SCHEMA)
    assert scheduler.calls() == [f"sbatch {script}"]


#: A folder name with a space, both quotes, ``$``, a command substitution, backticks and
#: non-ASCII. No colon: rsync reads a colon in a source as a remote host.
ODD_FOLDER = "-an 'odd' folder with \"$HOME\" $(touch EXPANDED) `touch EXPANDED` ü"


def test_a_run_comes_home_to_folders_with_any_characters_in_their_names(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--scenes``, ``--out`` and ``--slurm-results`` under a folder whose name has every
    character a shell treats specially: each line of the script that names them is the words
    it should be, and a task run by a real bash brings its run home to exactly that folder."""
    odd = root / ODD_FOLDER
    write_coop(odd)
    argv = sweep_argv(root, TWO_CELLS, *ARRAY, python=sys.executable)
    for flag in ("--scenes", "--out", "--slurm-results"):
        place = argv.index(flag) + 1
        argv[place] = str(odd / Path(argv[place]).name)
    main(argv)
    capsys.readouterr()
    out, results, slurm = odd / "out", odd / "results", odd / "out" / ".slurm"
    script = slurm / "job.array.sbatch"
    lines = script.read_text(encoding="utf-8").splitlines()
    assert BASH is not None
    assert subprocess.run([BASH, "-n", str(script)], capture_output=True).returncode == 0

    # As a POSIX shell splits them (shlex), with "$RUN_ID" and the other variables left as
    # they are: the folder and what follows it are one word each time.
    def words(start: str) -> list[list[str]]:
        return [shlex.split(line) for line in lines if line.startswith(start)]

    assert words("TASK_MAP=") == [[f"TASK_MAP={slurm}/job.array.tasks.txt"]]
    assert ["mkdir", "-p", f"{results}/$SLURM_JOB_ID"] in words("mkdir -p ")
    assert ["mkdir", "-p", f"{out}/$RUN_ID"] in words("mkdir -p ")
    copies = words("rsync -a ")
    files_from = f"--files-from={slurm}/job.array.scenes.txt"
    assert ["rsync", "-a", files_from, f"{odd}/scenes/", "$SCRATCH/scenes/"] in copies
    assert ["rsync", "-a", "$SCRATCH/out/", f"{results}/$SLURM_JOB_ID/"] in copies
    assert ["rsync", "-a", "$SCRATCH/out/$RUN_ID/", f"{out}/$RUN_ID/"] in copies
    assert [copy[-2:] for copy in copies if copy[-1].endswith("/work/")] == [
        ["$SCRATCH/work/", f"{results}/$SLURM_JOB_ID/work/"]
    ]
    finished = ["--include=/*/", "--include=/*/boxes.parquet", "--exclude=*"]
    finished += ["--prune-empty-dirs"]
    first = ["rsync", "-a", *finished, "$SCRATCH/out/$RUN_ID/", f"{out}/$RUN_ID/"]
    assert first in copies
    assert len(copies) == 5
    assert [line[-4:] for line in words("[ ! -f ")] == [
        ["rsync", "-a", f"$SCRATCH/out/$RUN_ID/{name}.json", f"{out}/$RUN_ID/"]
        for name in ("run", "environment")
    ]
    scores = [f"--exclude=/{name}" for name in ("evaluation.json", "evaluation.failed.json")]
    scores += [f"--exclude=/*/{name}" for name in ("metrics.json", "matches.parquet")]
    scores += ["--exclude=/*/outcomes.json", f"{out}/$RUN_ID/", "$SCRATCH/out/$RUN_ID/"]
    assert words("  rsync -a ") == [["rsync", "-a", *scores]]
    assert words('echo "done:"') == [["echo", "done:", f"{out}/$RUN_ID", "(exit $RC)"]]

    task = read_array_task_map((slurm / "job.array.tasks.txt").read_text(encoding="utf-8"))[1]
    done = _run_task(root, script, 1)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    run = json.loads((out / task.run_id / "run.json").read_text(encoding="utf-8"))
    assert run["provenance"]["perturbation"]["pose_noise_xy"] == 1.0
    assert (results / "4243" / task.run_id / "run.json").is_file()
    assert b"done: " + os.fsencode(str(out / task.run_id)) + b" (exit 0)\n" in done.stdout
    # The run is the only new thing: nothing in a name was run, and nothing went elsewhere.
    assert sorted(path.name for path in out.iterdir()) == sorted([".slurm", task.run_id])
    assert sorted(path.name for path in odd.iterdir()) == ["out", "results", "scenes"]
    assert not list(root.rglob("EXPANDED")) and not (REPO / "EXPANDED").exists()


# --- a submitted array stays what it is -----------------------------------------------------


def test_a_submitted_array_is_still_this_sweep_when_a_cell_has_come_home(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    """The time estimate follows the newest run under ``--out`` that has a timing split, as
    every cell's run has. The script this command would write then differs from the one that
    was submitted; the array is this sweep's all the same, and it keeps its own time limit."""
    script = _slurm(root) / "job.array.sbatch"
    main(sweep_argv(root, GRID_2X2, *ARRAY, "--submit"))
    submitted = _array_files(root)
    assert b"#SBATCH --time=00:20:00\n" in submitted["job.array.sbatch"]
    # A run of the same plugin and model comes home with its timings: 100 s staging + 200 s
    # conversion + 400 s/sample x 7 samples = 3,100 s -> 3,600 s -> doubled: 02:00:00.
    out = root / "out"
    single = ["model", "run", "--manifest", str(FAKE), "--run-id", "home"]
    main([*single, "--scenes", str(root / "scenes"), "--out", str(out)])
    meta = read_run_meta(out, "home")
    assert meta.provenance is not None
    split = {
        "staging_s": 100.0,
        "conversion_s": 200.0,
        "inference_s": 2800.0,
        "per_sample_s": 400.0,
        "wall_s": 3100.0,
    }
    timed = replace(meta, provenance={**meta.provenance, "timings": split})
    write_run(out, "home", timed, [], force=True)
    assert estimate_from_runs(out, "fake", "default") == (400.0, 100.0, 200.0)

    capsys.readouterr()
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    printed = capsys.readouterr().out
    lines = printed.splitlines()
    # The limits are the submitted array's own; nothing of the new estimate is shown.
    assert lines[:3] == [
        "array job model-fake-job: 4 cells, at most 1 running at once",
        "time limit per task: 00:20:00",
        "upper bound: 1.34 CPU hours (4 tasks x 00:20:00 x 1 CPU); a task that ends earlier "
        "uses less",
    ]
    assert lines[3:6] == [
        f"kept {script}",
        f"kept {_slurm(root) / 'job.array.tasks.txt'}",
        f"kept {_slurm(root) / 'job.array.json'}",
    ]
    assert submitted["job.array.sbatch"].decode("utf-8") in printed
    assert "02:00:00" not in printed and "provenance.timings" not in printed
    assert lines[-2:] == [
        "already submitted as job array 4242; see it with robustness status",
        COLLECT,
    ]
    assert _array_files(root) == submitted and scheduler.calls() == [f"sbatch {script}"]

    # A second --submit is refused as what it is, not as another sweep.
    assert _code(sweep_argv(root, GRID_2X2, *ARRAY, "--submit")) == 1
    captured = capsys.readouterr()
    assert "already submitted as job array 4242" in captured.err
    assert "robustness status" in captured.err and "not replaced" not in captured.err
    assert captured.out == ""
    assert _array_files(root) == submitted and scheduler.calls() == [f"sbatch {script}"]

    # An array that was only written is written again, now with the newer estimate.
    record = _slurm(root) / "job.array.json"
    unsubmitted = record.read_text(encoding="utf-8").replace('"4242"', "null")
    record.write_text(unsubmitted, encoding="utf-8")
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    assert capsys.readouterr().out.splitlines()[1] == "time limit per task: 02:00:00"
    assert "#SBATCH --time=02:00:00\n" in script.read_text(encoding="utf-8")
    assert _record(root)["time_limit"] == "02:00:00"


def _full_disk(monkeypatch: pytest.MonkeyPatch, name: str, *, after: int = 0) -> None:
    """Make moving a file into place as ``name`` fail as a full disk does, once ``after``
    such moves have gone through. Every other move is the real one."""
    real = os.replace
    through = [after]

    def move(source: Any, target: Any, **kwargs: Any) -> None:
        if Path(target).name == name:
            if through[0] == 0:
                raise OSError(28, "No space left on device", str(target))
            through[0] -= 1
        real(source, target, **kwargs)

    monkeypatch.setattr(os, "replace", move)


ARRAY_FILE_ORDER = (
    "job.array.scenes.txt",
    "job.array.tasks.txt",
    "job.array.sbatch",
    "job.array.jobs.jsonl",
    "job.array.json",
)


@pytest.mark.parametrize("name", ARRAY_FILE_ORDER)
def test_a_write_that_fails_leaves_the_earlier_file_whole(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Every file of the array is written beside its place and moved into it. When the move
    of one fails, that file and the ones written after it are the earlier files, byte for
    byte; no half-written file and no temporary file is left."""
    main(sweep_argv(root, TWO_CELLS, *ARRAY))
    before = _array_files(root)
    with monkeypatch.context() as patch:
        _full_disk(patch, name)
        assert _code(sweep_argv(root, GRID_2X2, *ARRAY)) == 1  # four cells where two were
    error = capsys.readouterr().err
    assert "No space left on device" in error and name in error
    after = _array_files(root)
    assert sorted(after) == sorted(ARRAY_FILE_ORDER)
    place = ARRAY_FILE_ORDER.index(name)
    for later in ARRAY_FILE_ORDER[place:]:
        assert after[later] == before[later], later
    # What was moved before it is the new file, whole: the task map first, the script after.
    if place > 1:
        assert len(_tasks(root)) == 4
    if place > 2:
        assert b"#SBATCH --array=0-3%1\n" in after["job.array.sbatch"]
        assert after["job.array.sbatch"].endswith(b'exit "$RC"\n')
    # Run again once the folder can be written: everything is the four-cell array.
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    assert _record(root)["tasks"] == 4 and len(_tasks(root)) == 4
    assert sorted(_array_files(root)) == sorted(ARRAY_FILE_ORDER)


def test_nothing_is_submitted_when_the_folder_cannot_be_written(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    scheduler: FakeScheduler,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The marker of a submission is written before ``sbatch`` runs: a folder that takes no
    new file is found out before anything is queued."""
    with monkeypatch.context() as patch:
        _full_disk(patch, "job.array.submitting")
        assert _code(sweep_argv(root, TWO_CELLS, *ARRAY, "--submit")) == 1
    error = capsys.readouterr().err
    assert "Nothing was submitted" in error and "No space left on device" in error
    assert "run the command again" in error
    assert scheduler.calls() == [] and _record(root)["job_id"] is None
    assert sorted(_array_files(root)) == sorted(ARRAY_FILE_ORDER)
    main(sweep_argv(root, TWO_CELLS, *ARRAY, "--submit"))
    assert _record(root)["job_id"] == "4242"
    assert sorted(_array_files(root)) == sorted(ARRAY_FILE_ORDER)  # the marker is gone


def test_a_submitted_array_whose_record_cannot_be_written_is_not_lost(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    scheduler: FakeScheduler,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``sbatch`` succeeds and the record then cannot be written. The job id is on the
    screen, the error names it and says what to do, and until the user has done it no command
    writes, submits or reports this array: it cannot be submitted a second time."""
    script = _slurm(root) / "job.array.sbatch"
    record = _slurm(root) / "job.array.json"
    marker = _slurm(root) / "job.array.submitting"
    with monkeypatch.context() as patch:
        _full_disk(patch, "job.array.json", after=1)  # the emission's own record is written
        assert _code(sweep_argv(root, TWO_CELLS, *ARRAY, "--submit")) == 1
    captured = capsys.readouterr()
    assert "job 4242" in captured.out.splitlines()
    assert "submitted 1 job array" not in captured.out
    for needle in (
        "Job array 4242 was submitted, but its record",
        "No space left on device",
        "scancel 4242",
        '"job_id": "4242"',
        str(record),
        f"delete {marker}",
    ):
        assert needle in captured.err, needle
    assert scheduler.calls() == [f"sbatch {script}"]
    # The earlier record, whole, and the marker beside it.
    assert _record(root)["job_id"] is None and marker.is_file()
    files = _array_files(root)
    assert sorted(files) == sorted([*ARRAY_FILE_ORDER, "job.array.submitting"])

    for extra in (("--submit",), ()):
        assert _code(sweep_argv(root, TWO_CELLS, *ARRAY, *extra)) == 1
        captured = capsys.readouterr()
        assert "was started and did not finish" in captured.err and captured.out == ""
        assert str(marker) in captured.err and "squeue" in captured.err
    code, lines, error = _status(root, capsys)
    assert code == 1 and lines == [] and "was started and did not finish" in error
    assert scheduler.calls() == [f"sbatch {script}"] and _array_files(root) == files

    # The user does what the message says: the id into the record, the marker away.
    with_id = record.read_text(encoding="utf-8").replace("null", '"4242"')
    record.write_text(with_id, encoding="utf-8")
    marker.unlink()
    main(sweep_argv(root, TWO_CELLS, *ARRAY))
    assert "already submitted as job array 4242" in capsys.readouterr().out
    scheduler.answer("squeue", ["4242_0|RUNNING", "4242_1|PENDING"])
    code, lines, _ = _status(root, capsys)
    assert code == 0 and lines[0] == "array job 4242: 2 cells"
    assert scheduler.calls("sbatch") == [f"sbatch {script}"]


def test_the_scoring_run_refuses_while_a_submission_is_open(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    """While the marker of a started submission is there, a job may be queued whose id is in
    no record. The scoring run then scores nothing: it runs no model here for cells that are
    not home, and it copies no record without that job id into sweep.json."""
    main(sweep_argv(root, TWO_CELLS, *ARRAY))
    marker = _slurm(root) / "job.array.submitting"
    marker.write_text("A submission of this job array was started.\n", encoding="utf-8")
    capsys.readouterr()
    argv = ["robustness", "sweep", TWO_CELLS, "--manifest", str(FAKE), "--run-id", "job"]
    argv += ["--scenes", str(root / "scenes"), "--out", str(root / "out")]
    assert _code(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    # The fake plugin's manifest does not say what its model reads from a frame, so every
    # sweep first prints that one warning line; the refusal follows it.
    warning, error = captured.err.split("\n", 1)
    assert warning.startswith("warning: the manifest of model fake default does not say what")
    assert error.startswith(
        "Nothing was scored. A submission of the job array of run id 'job' was started and "
        "did not finish"
    )
    assert str(marker) in error and "squeue" in error
    assert sorted(path.name for path in (root / "out").iterdir()) == [".slurm"]  # no run
    assert scheduler.calls() == []
    # Nothing was queued after all: the user deletes the marker, and the sweep scores.
    marker.unlink()
    _, document = _evaluate(root)
    capsys.readouterr()
    assert cast(dict[str, object], document["slurm_array"])["job_id"] is None
    validate_schema(document, SCHEMA)


# --- names ------------------------------------------------------------------------------


def test_a_single_job_cannot_take_the_names_of_an_arrays_files(
    root: Path, capsys: pytest.CaptureFixture[str], scheduler: FakeScheduler
) -> None:
    """``job.array.sbatch`` and ``job.array.scenes.txt`` are the array of sweep ``job``. A
    single run named ``job.array`` would write the same two files, so its job is refused."""
    main(sweep_argv(root, TWO_CELLS, *ARRAY, "--submit"))
    before = _array_files(root)
    capsys.readouterr()
    single = ["model", "run", "--manifest", str(FAKE), "--scenes", str(root / "scenes")]
    single += ["--out", str(root / "out"), "--slurm", "--slurm-partition", "test-partition"]
    single += ["--slurm-scratch-template", f"{root}/scratch/$SLURM_JOB_ID"]
    single += ["--slurm-logs", str(root / "logs"), "--slurm-results", str(root / "results")]
    assert _code([*single, "--run-id", "job.array"]) == 1
    captured = capsys.readouterr()
    assert "run id 'job.array' ends in '.array'" in captured.err
    assert "Choose a run id that does not end in '.array'" in captured.err
    assert captured.out == "" and _array_files(root) == before
    # The writer refuses it as well, whoever planned the job.
    plan = replace(_array_plan(root, 2, None), array=None)
    with pytest.raises(SlurmError, match="ends in '.array'"):
        write_plan(plan, root / "out", "job.array")
    assert _array_files(root) == before
    # Any other run id is a single job as before, beside the array's files, with the job
    # spec every single job gets.
    assert _code([*single, "--run-id", "job.arrays"]) == 0
    new = sorted(set(_array_files(root)) - set(before))
    assert new == ["job.arrays.job.json", "job.arrays.sbatch", "job.arrays.scenes.txt"]
    # A sweep's own run id may end in the word: its array's files are another name again.
    argv = sweep_argv(root, TWO_CELLS, *ARRAY)
    argv[argv.index("--run-id") + 1] = "job.array"
    assert _code(argv) == 0
    assert (_slurm(root) / "job.array.array.sbatch").is_file()
    assert {name: data for name, data in _array_files(root).items() if name in before} == before
    assert scheduler.calls() == [f"sbatch {_slurm(root) / 'job.array.sbatch'}"]


def test_the_rows_of_a_grid_are_the_cells_of_the_grid(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A cell's run id and arguments do not depend on the grid it is part of, so a grid can
    be submitted row by row as smaller arrays and scored as one sweep afterwards."""
    main(sweep_argv(root, GRID_2X2, *ARRAY))
    whole = _tasks(root)
    rows: list[ArrayTask] = []
    for latency in (0, 1):
        row = f"pose_noise_xy: [0.0, 1.0]\nlatency_frames: [{latency}]\nseeds: [0]"
        main(sweep_argv(root, row, *ARRAY))
        rows.extend(_tasks(root))
    capsys.readouterr()
    assert tuple(rows) == whole and len(whole) == 4
