# SPDX-License-Identifier: Apache-2.0
"""Plan parity of a sweep's job array: the desktop app's job is the command line's job.

The app renders the command ``coperceive robustness sweep <definition> ... --slurm
--slurm-array`` (``src-tauri/src/sweep_array.rs``) and the cluster's coperceive writes the
array from it. For each case of ``tests/fixtures/plan_parity/sweep_array_cases.json`` the
app's command (``app_argv``, which the Rust test holds the renderer to word for word) and the
same sweep as a user types it, with its definition in a sweep file, are run here on synthetic
scenes. The two must write the same script, task map, record and staging list byte for byte
and print the same lines, starting with the case's ``limits_lines``, which the app's parser
reads in its own test. The app's submission is the same command with ``--submit``: it submits
exactly the files the first step wrote. The app's command that scores the finished sweep
(``score_argv`` of ``tests/fixtures/sweep_scores/vectors.json``) is run the same way beside a
typed one. Only a stand-in ``sbatch`` is ever reached.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

import pyarrow.parquet as pq
import pytest
from coperceive.cli import build_parser, main
from coperceive.evaluation.predictions import BOX_SCHEMA
from coperceive.models.slurm import read_array_task_map
from coperceive.robustness.sweep import load_grid

from tests.fake_model_plugin import MANIFEST as FAKE
from tests.sweep_array_support import write_request_scene
from tests.test_sweep_array import FakeScheduler

REPO = Path(__file__).resolve().parents[1]
PARITY = REPO / "tests" / "fixtures" / "plan_parity"
CASES: dict[str, Any] = json.loads((PARITY / "sweep_array_cases.json").read_text(encoding="utf-8"))
RERUN: dict[str, Any] = json.loads((PARITY / "rerun_cases.json").read_text(encoding="utf-8"))
SCORES: dict[str, Any] = json.loads(
    (REPO / "tests/fixtures/sweep_scores/vectors.json").read_text(encoding="utf-8")
)
PREFIX: list[str] = CASES["profile"]["environment"]["coperceive_command"]


def _names() -> list[str]:
    return [case["name"] for case in CASES["cases"]]


def _case(name: str) -> dict[str, Any]:
    return next(case for case in CASES["cases"] if case["name"] == name)


def _mapped(words: list[str], root: Path) -> list[str]:
    """The case's logical words on this machine: the manifest is the fake plugin's, and
    every other ``/data/...`` path is a folder under ``root``."""
    out: list[str] = []
    for word in words:
        if word == CASES["manifest"]:
            out.append(str(FAKE))
        elif word.startswith("/data/"):
            out.append(str(root) + word)
        else:
            out.append(word)
    return out


def _app_words(case: dict[str, Any]) -> list[str]:
    """``app_argv`` without the profile's coperceive command, which runs it on the cluster."""
    argv: list[str] = case["app_argv"]
    assert argv[: len(PREFIX)] == PREFIX, argv[: len(PREFIX)]
    return argv[len(PREFIX) :]


def _typed_words(case: dict[str, Any], sweep_file: Path) -> list[str]:
    """The same sweep as a user types it: the definition in a sweep file."""
    words = _app_words(case)
    return [*words[:2], str(sweep_file), *words[3:]]


def _setup(case: dict[str, Any], root: Path) -> Path:
    """The case's folders under ``root`` with the synthetic scene; returns the sweep's out."""
    request = case["request"]
    write_request_scene(request, root / request["scenes"].lstrip("/"))
    if request.get("raw_root"):
        (root / request["raw_root"].lstrip("/")).mkdir(parents=True)
    if request.get("plugin_python"):
        # The override must be an executable file where the sweep is planned.
        interpreter = root / request["plugin_python"].lstrip("/")
        interpreter.parent.mkdir(parents=True)
        interpreter.write_text("", encoding="utf-8")
        interpreter.chmod(0o755)
    words = _app_words(case)
    return root / words[words.index("--out") + 1].lstrip("/")


def _emit(words: list[str]) -> str:
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        main(words)
    return captured.getvalue()


def _files(out: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted((out / ".slurm").iterdir())}


@pytest.fixture(autouse=True)
def stand_ins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeScheduler:
    """Only stand-in scheduler programs on PATH; HOME (the default log folder) and the
    working folder inside the test."""
    fake = FakeScheduler(tmp_path / "fake-scheduler")
    monkeypatch.setenv("PATH", str(fake.folder))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    return fake


@pytest.mark.parametrize("name", _names())
def test_the_apps_command_writes_the_job_the_user_would_write(name: str, tmp_path: Path) -> None:
    case = _case(name)
    root = (tmp_path / "root").resolve()
    out = _setup(case, root)
    app = _mapped(_app_words(case), root)
    assert "--submit" not in app and app[:2] == ["robustness", "sweep"]
    sweep_file = tmp_path / "sweep.yaml"
    sweep_file.write_text(case["definition_yaml"], encoding="utf-8")
    typed = _mapped(_typed_words(case, sweep_file), root)

    # The same sweep: every parsed field but the definition's spelling is the same, and the
    # app's inline definition is the user's grid.
    parsed = {
        side: vars(build_parser().parse_args(words))
        for side, words in (("app", app), ("typed", typed))
    }
    definitions = {side: str(parsed[side].pop("definition")) for side in parsed}
    assert parsed["app"] == parsed["typed"]
    assert load_grid(definitions["app"]) == load_grid(case["definition_yaml"])

    app_printed = _emit(app)
    app_files = _files(out)
    shutil.rmtree(out / ".slurm")
    typed_printed = _emit(typed)
    typed_files = _files(out)
    assert app_files == typed_files
    assert app_printed == typed_printed
    run_id = app[app.index("--run-id") + 1]
    stem = f"{run_id}.array"
    expected = {f"{stem}.sbatch", f"{stem}.tasks.txt", f"{stem}.json"}
    assert expected <= set(app_files), sorted(app_files)
    # A job array writes no single run's job spec; its tasks' specs are in one file.
    assert not [file for file in app_files if file.endswith(".job.json")]
    assert f"{stem}.jobs.jsonl" in app_files
    # The limits come first, in the words the app reads.
    assert app_printed.splitlines()[:3] == case["limits_lines"]
    record = cast(dict[str, object], json.loads(app_files[f"{stem}.json"]))
    assert record["job_id"] is None
    # The task map has the shape the app's stricter reader (parse_task_map in sweep_array.rs)
    # asks for: one final line break, each cell id <run id>-<10 hex>, and every task with at
    # least one argument and no control character.
    task_map = app_files[f"{stem}.tasks.txt"].decode("utf-8")
    assert task_map.endswith("\n") and not task_map.endswith("\n\n")
    tasks = read_array_task_map(task_map)
    assert len(tasks) == int(case["limits_lines"][0].split(": ")[1].split(" ")[0])
    for task in tasks:
        assert re.fullmatch(rf"{re.escape(run_id)}-[0-9a-f]{{10}}", task.run_id), task.run_id
        assert task.argv and not any(re.search(r"[\x00-\x1f\x7f-\x9f]", w) for w in task.argv)


@pytest.mark.parametrize("name", _names())
def test_the_apps_submission_submits_the_files_the_first_step_wrote(
    name: str, tmp_path: Path, stand_ins: FakeScheduler
) -> None:
    case = _case(name)
    root = (tmp_path / "root").resolve()
    out = _setup(case, root)
    app = _mapped(_app_words(case), root)
    _emit(app)
    written = _files(out)
    assert stand_ins.calls("sbatch") == []
    printed = _emit([*app, "--submit"])
    assert "job 4242" in printed.splitlines()
    assert printed.splitlines()[:3] == case["limits_lines"]
    submitted = _files(out)
    run_id = app[app.index("--run-id") + 1]
    stem = f"{run_id}.array"
    for suffix in ("sbatch", "tasks.txt"):
        assert submitted[f"{stem}.{suffix}"] == written[f"{stem}.{suffix}"], suffix
    (call,) = stand_ins.calls("sbatch")
    assert call.endswith(f"{stem}.sbatch"), call
    record = cast(dict[str, object], json.loads(submitted[f"{stem}.json"]))
    assert record["job_id"] == "4242"


@pytest.mark.parametrize("name", list(SCORES["score_argv"]))
def test_the_apps_scoring_command_writes_the_job_the_user_would_write(
    name: str, tmp_path: Path, stand_ins: FakeScheduler
) -> None:
    """The app's scoring command and the same sweep as a user types it, options first and the
    definition in a sweep file, submit the same job: the same script, record and printed
    lines. Only the definition's word differs, because the job repeats it as it was typed."""
    case = _case(name)
    root = (tmp_path / "root").resolve()
    out = _setup(case, root)
    _emit(_mapped(_app_words(case), root))
    array_files = _files(out)
    # The finished array: every cell of its task map has the boxes of the one scene.
    (task_map,) = [text for file, text in array_files.items() if file.endswith(".array.tasks.txt")]
    for task in read_array_task_map(task_map.decode("utf-8")):
        boxes = out / task.run_id / "coop" / "boxes.parquet"
        boxes.parent.mkdir(parents=True)
        pq.write_table(BOX_SCHEMA.empty_table(), boxes)

    words: list[str] = SCORES["score_argv"][name]
    assert words[: len(PREFIX)] == PREFIX
    app = _mapped(words[len(PREFIX) :], root)
    sweep_file = tmp_path / "sweep.yaml"
    sweep_file.write_text(case["definition_yaml"], encoding="utf-8")
    typed = [*app[:2], *app[3:], str(sweep_file)]
    assert {"--slurm", "--score-only", "--submit"} <= set(typed)
    assert load_grid(app[2]) == load_grid(case["definition_yaml"])

    run_id = app[app.index("--run-id") + 1]
    script, record = f"{run_id}.score.sbatch", f"{run_id}.score.json"
    printed: list[str] = []
    written: list[dict[str, bytes]] = []
    for command in (app, typed):
        printed.append(_emit(command))
        files = _files(out)
        # The array's own files stay as they were, and nothing but the two is new.
        assert files == {**array_files, script: files[script], record: files[record]}
        written.append({script: files[script], record: files[record]})
        for file in (script, record):
            (out / ".slurm" / file).unlink()
    assert stand_ins.calls("sbatch") == [f"sbatch {out / '.slurm' / script}"] * 2
    assert json.loads(written[0][record])["job_id"] == "4242"

    def retyped(text: str) -> str:
        """The app's text with the definition as the user typed it."""
        inline = shlex.quote(app[2])
        assert text.count(inline) == 1
        return text.replace(inline, shlex.quote(str(sweep_file)))

    assert retyped(written[0][script].decode("utf-8")) == written[1][script].decode("utf-8")
    assert written[0][record] == written[1][record]
    assert retyped(printed[0]) == printed[1]
    assert "job 4242" in printed[0].splitlines()


def test_the_hostile_case_reaches_the_script_quoted_and_the_task_map_unchanged(
    tmp_path: Path,
) -> None:
    """The scene folder's space, quote and ``$`` and the option's leading ``-``, quotes,
    ``$``, backtick and non-ASCII letter are data in the job: ``bash -n`` passes and the
    script never names ``$HOME`` or `` `id` `` outside single quotes."""
    case = _case("hostile_values")
    root = (tmp_path / "root").resolve()
    out = _setup(case, root)
    _emit(_mapped(_app_words(case), root))
    script = (out / ".slurm" / "sweep-1790000001.array.sbatch").read_text(encoding="utf-8")
    bash = shutil.which("bash", path="/usr/bin:/bin")
    if bash is not None:
        done = subprocess.run(
            [bash, "-n", "-c", script], capture_output=True, text=True, check=False
        )
        assert done.returncode == 0, done.stderr
    option = next(word for word in case["request"]["options"] if word.startswith("misbehave="))
    assert "'" + option.replace("'", "'\"'\"'") + "'" in script
    tasks = (out / ".slurm" / "sweep-1790000001.array.tasks.txt").read_text(encoding="utf-8")
    assert tasks.startswith("coperceive-array-tasks 1\n")
    assert option not in tasks  # shared arguments stay in the script; the map holds the faults


def test_a_hostile_agent_id_reaches_each_task_as_it_is_and_the_repair_every_task(
    tmp_path: Path,
) -> None:
    """The agent id's quotes, ``$HOME``, backticks, space and non-ASCII letter are data: the
    app's command has them inside one quoted word, the array's script does not hold them at
    all, and each task's fault spec names the agent and its sensor as the scene does. The
    repair is an argument that all tasks share, so it stands in the script once."""
    case = _case("agents_and_a_repair")
    root = (tmp_path / "root").resolve()
    out = _setup(case, root)
    app = _mapped(_app_words(case), root)
    agent = next(axis["agent"] for axis in case["request"]["agents"] if "q" in axis["agent"])
    assert all(part in agent for part in ("'", '"', "$HOME", "`id`", " ", "\u00fc"))
    line = shlex.join(app)
    (quoted,) = re.findall(r"'\{(?:[^']|'\"'\"')*\}'", line)
    assert "$HOME" in quoted and "`id`" in quoted
    assert "$HOME" not in line.replace(quoted, "") and "`" not in line.replace(quoted, "")
    assert shlex.split(line) == app

    _emit(app)
    script = (out / ".slurm" / "sweep-1790000003.array.sbatch").read_text(encoding="utf-8")
    bash = shutil.which("bash", path="/usr/bin:/bin")
    if bash is not None:
        for text in (script, line):
            done = subprocess.run(
                [bash, "-n", "-c", text], capture_output=True, text=True, check=False
            )
            assert done.returncode == 0, done.stderr
    assert "`id`" not in script and "li dar" not in script
    assert script.count(" --repair=bev-grid-search --repair-option=cell_m=0.5") == 1
    tasks = (out / ".slurm" / "sweep-1790000003.array.tasks.txt").read_text(encoding="utf-8")
    assert "--repair" not in tasks
    offsets: list[tuple[float, float | None]] = []
    for task in read_array_task_map(tasks):
        (perturb,) = task.argv
        spec = json.loads(perturb.removeprefix("--perturb="))
        assert set(spec["agents"]) == {agent, "uav"}
        faults = spec["agents"][agent]
        assert faults["sensor_dropout"] == {"li dar's": 0.5}
        assert faults["lidar_calibration"]["li dar's"]["drift_per_s"]["yaw"] == 0.1
        assert spec["agents"]["uav"] == {"time_offset_ms": 100.0}
        offsets.append((spec["pose_noise_xy"], faults.get("pose_offset_x")))
    # An offset of 0 is no fault of that agent, so the spec leaves it out.
    assert offsets == [(0.0, None), (0.0, 1.5), (0.2, None), (0.2, 1.5)]


def test_one_case_passes_a_definition_longer_than_a_file_name() -> None:
    """The app always passes the definition inline as one word. One name has at most 255
    bytes on common systems, so one case is longer: the tests above run it through the
    command line, and the Rust test renders it."""
    lengths = {case["name"]: len(_app_words(case)[2].encode("utf-8")) for case in CASES["cases"]}
    assert max(lengths.values()) > 255, lengths


def test_an_array_case_is_not_a_rerun_case_because_an_array_has_no_job_spec() -> None:
    """Every plan parity case of cases.json is replayed from a capsule (rerun_cases.json). An
    array case is not: a capsule describes one run, so none holds a whole array. The rerun
    list says so, and it names no array case (tests/test_array_cell_parity.py replays one
    task)."""
    rerun = [item["case"] for item in RERUN["cases"]]
    assert not set(_names()) & set(rerun)
    assert any("sweep_array_cases.json" in line for line in RERUN["about"])
