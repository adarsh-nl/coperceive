# SPDX-License-Identifier: Apache-2.0
"""Plan parity of a sweep over several models: the desktop app's job is the command line's job.

The app renders ``coperceive experiment grid <grid as JSON text> ...``
(``src-tauri/src/sweep_grid.rs``) and the cluster's coperceive writes the job array from it.
For each case of ``tests/fixtures/plan_parity/grid_array_cases.json`` the app's command
(``app_argv``, which the Rust test holds the renderer to word for word) and the same grid as a
user types it, in a grid file, run here on a synthetic scene: every file and every printed
line must be the same, and the first three lines are the case's ``limits_lines``. The
submission is the same command with ``--submit --yes --files-sha256 <sha256 of the files
shown>``: it submits exactly those files, and nothing when they would now be others. Only a
stand-in ``sbatch`` is ever reached.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import build_parser, main
from coperceive.models.experiment_commands import ExperimentError
from coperceive.models.experiment_grid import load_grid, read_grid
from coperceive.models.slurm import read_array_task_map
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.test_sweep_array import FakeScheduler

PARITY = Path(__file__).resolve().parent / "fixtures" / "plan_parity"
CASES: dict[str, Any] = json.loads((PARITY / "grid_array_cases.json").read_text(encoding="utf-8"))
PROFILE: dict[str, Any] = json.loads(
    (PARITY / "sweep_array_cases.json").read_text(encoding="utf-8")
)["profile"]
PREFIX: list[str] = PROFILE["environment"]["coperceive_command"]
NAMES: list[str] = [case["name"] for case in CASES["cases"]]
GRID_MANIFEST = FAKE.with_name("grid-model.yaml")


def _mapped(words: list[str], root: Path) -> list[str]:
    """The case's words on this machine: the manifest is the fixture's, and every other
    ``/data/...`` path, alone or after ``name=``, is one under ``root``."""
    out: list[str] = []
    for word in words:
        name, sign, path = word.partition("=/data/")
        if word == f"manifest={CASES['manifest']}":
            out.append(f"manifest={GRID_MANIFEST}")
        elif sign and re.fullmatch(r"[a-z_]+", name):
            out.append(f"{name}={root}/data/{path}")
        else:
            out.append(word)
    return out


class Side:
    """One case on this machine: its folders and files, the app's words and the typed ones."""

    def __init__(self, name: str, tmp_path: Path) -> None:
        self.case = next(case for case in CASES["cases"] if case["name"] == name)
        root = (tmp_path / "root").resolve()
        request = self.case["request"]
        scenes = root / request["scenes"].lstrip("/")
        write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
        for model in request["models"]:
            path = root / model["checkpoint"].lstrip("/")
            path.parent.mkdir(parents=True)
            path.write_bytes(f"weights of {model['key']}\n".encode())
        if request.get("raw_root"):
            (root / request["raw_root"].lstrip("/")).mkdir(parents=True)
        if request.get("plugin_python"):
            interpreter = root / request["plugin_python"].lstrip("/")
            interpreter.parent.mkdir(parents=True)
            interpreter.write_text("", encoding="utf-8")
            interpreter.chmod(0o755)
        argv: list[str] = self.case["app_argv"]
        assert argv[: len(PREFIX)] == PREFIX
        self.app = _mapped(argv[len(PREFIX) :], root)
        self.grid_file = tmp_path / "grid.yaml"
        self.grid_file.write_text(self.case["grid_yaml"], encoding="utf-8")
        self.typed = [*self.app[:2], str(self.grid_file), *self.app[3:]]
        self.run_id: str = request["run_id"]
        self.out = root / "data" / "results" / "sweeps" / self.run_id

    def files(self) -> dict[str, bytes]:
        """Every file of the grid's out folder, by its path there."""
        found = sorted(path for path in self.out.rglob("*") if path.is_file())
        return {str(path.relative_to(self.out)): path.read_bytes() for path in found}

    def shown_sha256(self) -> str:
        """What the app sends: the hash of the script and the task map it read back."""
        stem = self.out / ".slurm" / f"{self.run_id}.array"
        shown = [Path(f"{stem}.{suffix}").read_bytes() for suffix in ("sbatch", "tasks.txt")]
        return hashlib.sha256(b"".join(shown)).hexdigest()


def _emit(words: list[str]) -> str:
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        main(words)
    return captured.getvalue()


@pytest.fixture(autouse=True)
def stand_ins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeScheduler:
    """Only stand-in scheduler programs on PATH; HOME (the default log folder) and the
    working folder inside the test."""
    fake = FakeScheduler(tmp_path / "fake-scheduler")
    monkeypatch.setenv("PATH", str(fake.folder))
    for name in ("PARTITION", "GRES", "CONSTRAINT", "SCRATCH_TEMPLATE"):
        monkeypatch.delenv(f"COPERCEIVE_SLURM_{name}", raising=False)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    return fake


@pytest.mark.parametrize("name", NAMES)
def test_the_apps_command_writes_the_grid_the_user_would_write(name: str, tmp_path: Path) -> None:
    side = Side(name, tmp_path)
    assert side.app[:2] == ["experiment", "grid"] and "--submit" not in side.app
    # The app's one word is the user's grid file.
    assert read_grid(side.app[2]) == load_grid(side.grid_file)
    parsed = [vars(build_parser().parse_args(words)) for words in (side.app, side.typed)]
    for arguments in parsed:
        arguments.pop("grid")
    assert parsed[0] == parsed[1]

    app_printed = _emit(side.app)
    app_files = side.files()
    shutil.rmtree(side.out)
    typed_printed = _emit(side.typed)
    assert app_files == side.files()
    assert app_printed == typed_printed
    assert app_printed.splitlines()[:3] == side.case["limits_lines"]
    stem = f".slurm/{side.run_id}.array"
    assert {f"{stem}.sbatch", f"{stem}.tasks.txt", f"{side.run_id}.grid.json"} <= set(app_files)

    # The task map has the shape the app's reader (parse_task_map in sweep_array.rs) asks for.
    task_map = app_files[f"{stem}.tasks.txt"].decode("utf-8")
    assert task_map.startswith("coperceive-array-tasks 2\n") and task_map.endswith("\n")
    tasks = read_array_task_map(task_map)
    models = {model["key"]: model["checkpoint"] for model in side.case["request"]["models"]}
    values = max(1, len(side.case["request"]["axes"].get("pose_noise_xy", [])))
    assert len(tasks) == len(models) * values
    for index, task in enumerate(tasks):
        assert re.fullmatch(rf"{side.run_id}-[0-9a-f]{{12}}", task.run_id), task.run_id
        key = list(models)[index // values]  # the models are the outermost axis
        assert task.argv[0] == f"--model={key}"
        assert task.checkpoint is not None and task.checkpoint.endswith(models[key])
        assert not any(re.search(r"[\x00-\x1f\x7f-\x9f]", word) for word in task.argv)


@pytest.mark.parametrize("name", NAMES)
def test_the_apps_submission_submits_the_files_it_showed_and_no_others(
    name: str, tmp_path: Path, stand_ins: FakeScheduler, capsys: pytest.CaptureFixture[str]
) -> None:
    side = Side(name, tmp_path)
    _emit(side.app)
    written = side.files()
    submission = [*side.app, "--submit", "--yes", "--files-sha256"]

    for wrong, message in (("0" * 64, "not the one you read"), ("abc", "64 hexadecimal digits")):
        with pytest.raises(SystemExit) as stopped:
            main([*submission, wrong])
        assert stopped.value.code == 1
        printed = capsys.readouterr()
        assert message in printed.err and printed.out == ""
        assert stand_ins.calls("sbatch") == [] and side.files() == written

    printed_lines = _emit([*submission, side.shown_sha256()]).splitlines()
    assert "job 4242" in printed_lines
    assert printed_lines[:3] == side.case["limits_lines"]
    (call,) = stand_ins.calls("sbatch")
    assert call.endswith(f"{side.run_id}.array.sbatch"), call
    submitted = side.files()
    for suffix in ("sbatch", "tasks.txt"):
        file = f".slurm/{side.run_id}.array.{suffix}"
        assert submitted[file] == written[file], suffix


@pytest.mark.parametrize("changes", ("the manifest", "the size of a checkpoint"))
def test_the_same_command_is_refused_when_the_files_would_now_be_others(
    changes: str,
    tmp_path: Path,
    stand_ins: FakeScheduler,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """What the hash is for: every word of the command is the one that was confirmed, and
    something it reads has changed since the files were shown. The size of a checkpoint counts
    for a model other than the base experiment's, whose cells record it."""
    side = Side("models_alone", tmp_path)
    plugin = tmp_path / "root" / "plugin"
    shutil.copytree(FAKE.parent, plugin, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = plugin / GRID_MANIFEST.name
    words = [
        f"manifest={manifest}" if word == f"manifest={GRID_MANIFEST}" else word
        for word in side.app
    ]
    assert words != side.app
    _emit(words)
    written, shown = side.files(), side.shown_sha256()

    if changes == "the manifest":
        text = manifest.read_text(encoding="utf-8")
        assert "memory_gb: 2\n" in text
        manifest.write_text(text.replace("memory_gb: 2\n", "memory_gb: 3\n"), encoding="utf-8")
    else:
        (weights,) = [Path(word[2:]) for word in words if word.startswith("a=/")]
        weights.write_bytes(weights.read_bytes() + b"and more\n")

    with pytest.raises(SystemExit) as stopped:
        main([*words, "--submit", "--yes", "--files-sha256", shown])
    assert stopped.value.code == 1
    printed = capsys.readouterr()
    assert "Nothing was submitted" in printed.err and "not the one you read" in printed.err
    assert "without --submit, read the new files" in printed.err and printed.out == ""
    assert stand_ins.calls("sbatch") == [] and side.files() == written


def test_the_hash_needs_a_submission(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    side = Side("models_alone", tmp_path)
    with pytest.raises(SystemExit):
        main([*side.app, "--files-sha256", "0" * 64])
    assert "only with --submit" in capsys.readouterr().err
    assert not side.out.exists()


def test_a_grid_given_as_text_is_read_as_one_and_a_mistake_in_it_is_named() -> None:
    case = cast(dict[str, Any], CASES["cases"][0])
    text = cast(str, case["app_argv"][len(PREFIX) + 2])
    assert read_grid(f"  {text}") == read_grid(text)
    with pytest.raises(ExperimentError, match="starts with { and is not JSON"):
        read_grid(text[:-1])
    with pytest.raises(ExperimentError, match="is not a grid axis"):
        read_grid(text.replace('"name":"model"', '"name":"comm_range"'))
    with pytest.raises(ExperimentError, match="the grid on the command line is larger"):
        read_grid(text + " " * (1024 * 1024))
