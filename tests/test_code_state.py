# SPDX-License-Identifier: Apache-2.0
"""A run records the coperceive commit that made it (``coperceive/code_state.py``).

Every repository here is made in the test's own folder, with no git configuration of this
machine; no test asks about the checkout the tests run in.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from coperceive import code_state
from coperceive.cli import main
from coperceive.code_state import (
    TRAINING_CODE_FILE,
    CodeState,
    joined_code,
    put_statement,
    recorded_code,
    rerun_notes,
    running_code,
    training_code,
    training_statement,
    tree_code,
    uncommitted_changes,
)
from coperceive.evaluation.predictions import read_run_meta
from coperceive.models import batch, cache
from coperceive.models.batch import BatchReport, RunOptions, run_batch
from coperceive.models.experiment_commands import run_record
from coperceive.models.spec import load_manifest
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.fake_trainer import MANIFEST as TRAINER

A, B = "a1" * 20, "b2" * 20
OWN = '[project]\nname = "coperceive"\nversion = "9.0.0"\n'
# Taken at import: tests/conftest.py replaces the function for the whole session.
REAL_CHANGES = uncommitted_changes


@pytest.fixture(autouse=True)
def really_look_for_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(code_state, "uncommitted_changes", REAL_CHANGES)


def _git(folder: Path, *args: str) -> str:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(folder),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    identity = ["-c", "user.name=coperceive-test", "-c", "user.email=coperceive-test"]
    done = subprocess.run(
        ["git", *identity, "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=folder,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _repository(root: Path, project: str = OWN) -> str:
    """A committed tree with a package, a plugin and a page of docs. Returns its commit."""
    files = {
        "pyproject.toml": project,
        ".gitignore": "*.pyc\n",
        "coperceive/code_state.py": "VALUE = 1\n",
        "plugins/one/worker.py": "VALUE = 1\n",
        "docs/page.md": "One\n",
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "synthetic")
    return _git(root, "rev-parse", "HEAD")


# -- which code a tree holds -------------------------------------------------------------------


def test_a_checkout_has_its_commit_and_says_whether_its_code_changed(tmp_path: Path) -> None:
    commit = _repository(tmp_path)
    assert tree_code(tmp_path) == CodeState(commit, False)
    # Neither runs: a page of docs and a file git ignores.
    (tmp_path / "docs" / "page.md").write_text("Two\n", encoding="utf-8")
    (tmp_path / "coperceive" / "code_state.pyc").write_bytes(b"compiled")
    assert tree_code(tmp_path) == CodeState(commit, False)
    worker = tmp_path / "plugins" / "one" / "worker.py"
    worker.write_text("VALUE = 2\n", encoding="utf-8")
    assert tree_code(tmp_path) == CodeState(commit, True)
    worker.write_text("VALUE = 1\n", encoding="utf-8")
    assert tree_code(tmp_path) == CodeState(commit, False)
    (tmp_path / "coperceive" / "new_module.py").write_text("VALUE = 1\n", encoding="utf-8")
    assert tree_code(tmp_path) == CodeState(commit, True)


# The second name holds the character that separates the folders of GIT_CEILING_DIRECTORIES, so
# git is not kept from looking above the folder it is asked about.
@pytest.mark.parametrize("folder", ["lab", f"lab{os.pathsep}one"], ids=["plain", "separator"])
def test_the_commit_of_another_repository_is_never_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    lab = tmp_path / folder
    lab.mkdir()
    other = _repository(lab, '[project]\nname = "lab-code"\n')
    assert _git(lab, "rev-parse", "HEAD") == other
    # The lab's repository holds a copy of the package.
    assert tree_code(lab) == CodeState()
    # The environment, with the package in it, lies inside the lab's repository.
    inside = lab / "env" / "site-packages"
    (inside / "coperceive").mkdir(parents=True)
    assert tree_code(inside) == CodeState()
    # A copy of coperceive's tree in it, without .git and with one that is no repository: git
    # would answer for the folder above.
    (inside / "pyproject.toml").write_text(OWN, encoding="utf-8")
    assert tree_code(inside) == CodeState()
    (inside / ".git").mkdir()
    assert tree_code(inside) == CodeState()
    # A git hook names its own repository to every program it starts.
    own = tmp_path / "own"
    own.mkdir()
    commit = _repository(own, OWN + "# another commit\n")
    monkeypatch.setenv("GIT_DIR", str(lab / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(lab))
    assert commit != other
    assert tree_code(own) == CodeState(commit, False)


def test_the_file_monitor_a_checkout_names_is_not_started(tmp_path: Path) -> None:
    """``core.fsmonitor`` in a checkout's own config names a program that git status starts."""
    root, marker, monitor = tmp_path / "tree", tmp_path / "started", tmp_path / "monitor"
    root.mkdir()
    commit = _repository(root)
    monitor.write_text(f"#!/bin/sh\n: > {shlex.quote(str(marker))}\nexit 1\n", encoding="utf-8")
    monitor.chmod(0o755)
    _git(root, "config", "core.fsmonitor", str(monitor))
    _git(root, "status")
    assert marker.exists()  # git by itself does start it
    marker.unlink()
    assert tree_code(root) == CodeState(commit, False)
    assert not marker.exists()


def test_a_slow_or_missing_git_costs_a_bounded_time_and_never_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = _repository(tmp_path)
    real: Any = subprocess.run
    limits: list[float] = []

    def slow_status(command: list[str], **options: Any) -> Any:
        limits.append(options["timeout"])
        if "status" in command:
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return real(command, **options)

    def missing(command: list[str], **_options: Any) -> Any:
        raise FileNotFoundError(command[0])

    monkeypatch.setattr(subprocess, "run", slow_status)
    assert tree_code(tmp_path) == CodeState(commit, None)
    assert len(limits) == 2 and sum(limits) <= 10
    monkeypatch.setattr(subprocess, "run", missing)
    assert tree_code(tmp_path) == CodeState()


@pytest.mark.parametrize(
    ("direct_url", "commit"),
    [
        ({"url": "https://example.org/c.git", "vcs_info": {"vcs": "git", "commit_id": A}}, A),
        ({"url": "https://example.org/c.git", "vcs_info": {"vcs": "git", "commit_id": "a1"}}, None),
        ({"url": "https://example.org/c", "vcs_info": {"vcs": "hg", "commit_id": A}}, None),
        ({"url": "file:///wheels/c.whl", "archive_info": {}}, None),
        (None, None),
    ],
)
def test_an_installed_package_has_a_commit_only_when_pip_built_it_from_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direct_url: object, commit: str | None
) -> None:
    site, copy = tmp_path / "site", tmp_path / "copy"
    for folder in (site, copy):
        (folder / "coperceive").mkdir(parents=True)
        (folder / "coperceive" / "code_state.py").write_text("", encoding="utf-8")
    info = site / "coperceive-9.0.0.dist-info"
    info.mkdir()
    about = "Metadata-Version: 2.1\nName: coperceive\nVersion: 9.0.0\n"
    (info / "METADATA").write_text(about, encoding="utf-8")
    if direct_url is not None:
        (info / "direct_url.json").write_text(json.dumps(direct_url), encoding="utf-8")
    monkeypatch.setattr(sys, "path", [str(site), *sys.path])
    monkeypatch.setattr(code_state, "__file__", str(site / "coperceive" / "code_state.py"))
    # Whether installed files were edited since is not known.
    assert running_code.__wrapped__() == CodeState(commit, None)
    # A copy on PYTHONPATH that hides the installed package is not what pip built.
    monkeypatch.setattr(code_state, "__file__", str(copy / "coperceive" / "code_state.py"))
    assert running_code.__wrapped__() == CodeState()


def test_the_running_code_is_the_checkout_it_was_imported_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = _repository(tmp_path)
    monkeypatch.setattr(code_state, "__file__", str(tmp_path / "coperceive" / "code_state.py"))
    assert running_code.__wrapped__() == CodeState(commit, False)


# -- what a record says --------------------------------------------------------------------------


def test_a_record_of_an_earlier_coperceive_or_of_another_form_says_nothing() -> None:
    for record in (None, {}, {"coperceive_commit": None}, {"coperceive_commit": "a1b2c3"}):
        assert recorded_code(record) == CodeState()
    assert recorded_code({"coperceive_changed": True}) == CodeState()
    odd = {"coperceive_commit": A, "coperceive_changed": "no"}
    assert recorded_code(odd) == CodeState(A, None)
    for state in (CodeState(A, True), CodeState(A, False), CodeState(A), CodeState()):
        assert recorded_code(state.provenance()) == state
        assert recorded_code(state.run_code()) == state


def test_two_commands_share_one_statement_only_at_one_commit() -> None:
    assert joined_code(CodeState(A, False), CodeState(A, False)) == CodeState(A, False)
    assert joined_code(CodeState(A, False), CodeState(A, True)) == CodeState(A, True)
    assert joined_code(CodeState(A, None), CodeState(A, True)) == CodeState(A, True)
    assert joined_code(CodeState(A, False), CodeState(A, None)) == CodeState(A, None)
    assert joined_code(CodeState(A, False), CodeState(B, False)) == CodeState()
    assert joined_code(CodeState(A, False), CodeState()) == CodeState()
    assert joined_code(CodeState(), CodeState()) == CodeState()


def _run(
    scenes: Path, out: Path, code: CodeState, monkeypatch: pytest.MonkeyPatch, **options: Any
) -> tuple[BatchReport, object, object]:
    """One command with the fake plugin, as the coperceive ``code`` runs it: its report and
    the two values its run.json then holds."""
    monkeypatch.setattr(batch, "running_code", lambda: code)
    monkeypatch.setattr(cache, "running_code", lambda: code)
    environment = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    report = run_batch(
        load_manifest(FAKE),
        scenes,
        out,
        "r1",
        RunOptions(**options),
        created_utc="2026-12-30T12:00:00Z",
        parent_env=environment,
    )
    provenance = read_run_meta(out, "r1").provenance
    assert provenance is not None
    return report, provenance["coperceive_commit"], provenance["coperceive_changed"]


def test_a_run_records_the_code_that_made_its_scenes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One folder, filled by several commands of two coperceive versions. No command is
    refused and the cache still answers: the commit is no part of what a run is compared on."""
    scenes, out = tmp_path / "scenes", tmp_path / "predictions"
    for scene_id in ("one", "two"):
        write_scene(replace(cooperative_scene(), scene_id=scene_id), scenes / scene_id)

    def run(code: CodeState, **options: Any) -> tuple[BatchReport, object, object]:
        return _run(scenes, out, code, monkeypatch, **options)

    _, commit, changed = run(CodeState(A, False), scene_ids=("one",))
    assert (commit, changed) == (A, False)
    # Only skipped scenes: their boxes stay those of the first command.
    report, commit, changed = run(CodeState(B, True), scene_ids=("one",))
    assert report.skipped == ("one",)
    assert (commit, changed) == (A, False)
    # The other scene with the same commit, this time with changes: true for the folder.
    report, commit, changed = run(CodeState(A, True))
    assert report.completed == ("two",)
    assert (commit, changed) == (A, True)
    # Every scene from the cache of another commit: the command that reads them and the one that
    # computed them both count, and they are not at one commit.
    report, commit, changed = run(CodeState(B, False), force=True)
    assert report.cache_hits == 2 and report.frames_run == 0
    assert (commit, changed) == (None, None)
    # Every scene run again, without the cache, which keeps what the first commit computed.
    report, commit, changed = run(CodeState(B, False), force=True, cache=False)
    assert report.cache_hits == 0 and report.completed == ("one", "two")
    assert (commit, changed) == (B, False)
    # The folder names B now, and its boxes come from the cache of A again.
    report, commit, changed = run(CodeState(B, False), force=True)
    assert report.cache_hits == 2
    assert (commit, changed) == (None, None)
    # A's own cache, read by A.
    report, commit, changed = run(CodeState(A, False), force=True)
    assert report.cache_hits == 2
    assert (commit, changed) == (A, True)
    report, commit, changed = run(CodeState(B, False), force=True, cache=False)
    assert (commit, changed) == (B, False)
    # One of the two scenes run again by another commit.
    report, commit, changed = run(CodeState(A, False), force=True, cache=False, scene_ids=("one",))
    assert report.completed == ("one",)
    assert (commit, changed) == (None, None)


def test_a_run_of_an_installed_package_says_that_the_commit_is_not_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="one"), scenes / "one")
    _, commit, changed = _run(scenes, tmp_path / "out", CodeState(), monkeypatch)
    assert (commit, changed) == (None, None)


def test_the_run_record_of_an_experiment_takes_the_commit_from_the_run(tmp_path: Path) -> None:
    def code(**recorded: object) -> object:
        record = run_record("r1", "4242", {"status": "complete", **recorded}, tmp_path)
        return record.to_json()["code"]

    assert code() == {"coperceive_commit": None, "plugin_commit": None}
    assert code(coperceive_commit=A, coperceive_changed=True, git_commit=B) == {
        "coperceive_commit": A,
        "coperceive_changed": True,
        "plugin_commit": B,
    }


# -- trainings -----------------------------------------------------------------------------------


def _train(
    tmp_path: Path,
    run_id: str,
    code: CodeState,
    monkeypatch: pytest.MonkeyPatch,
    *extra: str,
    epochs: int = 1,
) -> object:
    """``coperceive model train`` with the fake trainer, as the coperceive ``code`` runs it.
    Returns the exit code."""
    monkeypatch.setattr(code_state, "running_code", lambda: code)
    config, data = tmp_path / "train.cfg", tmp_path / "data"
    config.write_text("iterations=2\nscores=0.5,0.9,0.7\n", encoding="utf-8")
    data.mkdir(exist_ok=True)
    words = ["model", "train", f"--manifest={TRAINER}", f"--config={config}"]
    words += [f"--train-root={data}", f"--validate-root={data}", f"--out={tmp_path / 'runs'}"]
    try:
        main([*words, f"--run-id={run_id}", f"--epochs={epochs}", *extra])
    except SystemExit as ended:
        return ended.code
    return 0


def test_a_training_folder_names_the_code_of_every_start_or_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = tmp_path / "runs"

    def train(run_id: str, code: CodeState, source: Path | None = None, epochs: int = 1) -> object:
        extra = [] if source is None else [f"--resume-from={source}"]
        assert _train(tmp_path, run_id, code, monkeypatch, *extra, epochs=epochs) == 0
        return training_code(runs / run_id)

    assert train("r1", CodeState(A, False)) == CodeState(A, False)
    # The same folder at the same commit, this time with changes: true for the folder.
    first, second = runs / "r1" / "ckpt-1.bin", runs / "r1" / "ckpt-2.bin"
    assert train("r1", CodeState(A, True), first, 2) == CodeState(A, True)
    # A new run that goes on from the checkpoint of another folder: that folder's code counts.
    assert train("r2", CodeState(A, False), second, 3) == CodeState(A, True)
    assert train("r3", CodeState(B, False), second, 3) == CodeState()
    assert training_code(runs / "r1") == CodeState(A, True)
    # A folder of a coperceive that wrote no such file.
    older = tmp_path / "older"
    older.mkdir()
    (older / "ckpt-1.bin").write_bytes(b"x")
    assert train("r4", CodeState(A, False), older / "ckpt-1.bin", 2) == CodeState()
    # A link counts as the file it leads to, not as a file of the folder that holds the link.
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "ckpt-1.bin").symlink_to(older / "ckpt-1.bin")
    (linked / TRAINING_CODE_FILE).write_bytes(training_statement(CodeState(A, False)))
    assert train("r5", CodeState(A, False), linked / "ckpt-1.bin", 2) == CodeState()
    # The first folder, continued by another commit.
    assert train("r1", CodeState(B, False), second, 3) == CodeState()


def test_a_resume_that_adds_nothing_leaves_what_the_folder_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "runs" / "r1"
    path = run_dir / TRAINING_CODE_FILE
    resume = f"--resume-from={run_dir / 'ckpt-1.bin'}"
    refuse, fail = "--option=mode=refuse", "--option=mode=fail"
    assert _train(tmp_path, "r1", CodeState(A, False), monkeypatch) == 0
    said = path.read_bytes()
    other = CodeState(B, True)
    assert _train(tmp_path, "r1", other, monkeypatch, resume, refuse, epochs=3) == 3
    assert path.read_bytes() == said
    # A folder without the file has none after such an attempt either.
    path.unlink()
    assert _train(tmp_path, "r1", other, monkeypatch, resume, refuse, epochs=3) == 3
    assert not path.exists()
    # An attempt that fails after it wrote a checkpoint did train in the folder.
    path.write_bytes(said)
    assert _train(tmp_path, "r1", other, monkeypatch, resume, fail, epochs=3) == 3
    assert (run_dir / "ckpt-2.bin").is_file()
    assert training_code(run_dir) == CodeState() and path.is_file()


def test_a_new_start_counts_the_curve_points_of_an_earlier_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither first start wrote a checkpoint, so both run ids can be used again. The first
    trained a step, which stays in the curve file; the second was refused and trained none."""
    runs, first = tmp_path / "runs", CodeState(A, False)
    assert _train(tmp_path, "r1", first, monkeypatch, "--option=mode=kill-self") == 3
    assert _train(tmp_path, "r2", first, monkeypatch, "--option=mode=refuse") == 3
    assert training_code(runs / "r1") == training_code(runs / "r2") == first
    for run_id, expected in (("r1", CodeState()), ("r2", CodeState(B, False))):
        assert _train(tmp_path, run_id, CodeState(B, False), monkeypatch) == 0
        assert training_code(runs / run_id) == expected


def test_a_training_file_that_cannot_be_read_or_written_is_no_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / TRAINING_CODE_FILE).write_text("{", encoding="utf-8")
    assert training_code(tmp_path) == CodeState()
    assert capsys.readouterr().err == ""
    put_statement(tmp_path / "absent", training_statement(CodeState(A, False)))
    assert "The training itself is not affected." in capsys.readouterr().err


# -- the notes of a rerun ------------------------------------------------------------------------


def test_a_rerun_says_when_the_code_is_or_may_be_another() -> None:
    assert rerun_notes(CodeState(), CodeState(B, True)) == ()  # an older run: as before
    assert rerun_notes(CodeState(A, False), CodeState(A, False)) == ()
    assert rerun_notes(CodeState(A), CodeState(A)) == ()
    (other,) = rerun_notes(CodeState(A, False), CodeState(B, False))
    assert f"at commit {A}" in other and f"is at commit {B}" in other
    (unknown,) = rerun_notes(CodeState(A, False), CodeState())
    assert f"at commit {A}" in unknown and "is not known" in unknown
    (before,) = rerun_notes(CodeState(A, True), CodeState(A, False))
    assert before.startswith("the coperceive code of the capsule's run had changes")
    (now,) = rerun_notes(CodeState(A, False), CodeState(A, True))
    assert now.startswith("the coperceive tree bound here has changes")
