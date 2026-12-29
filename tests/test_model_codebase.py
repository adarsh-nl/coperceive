# SPDX-License-Identifier: Apache-2.0
# pyright: reportPrivateUsage=false
"""Registering a model codebase by https address and full commit, and its clone command.

The cases in ``tests/fixtures/model_code/vectors.json`` are read by the desktop app's Rust
tests too (``src-tauri/src/model_code.rs``), so both sides accept, refuse and build the same
text. The clone command runs here only against a fake ``git`` on a temporary ``PATH`` that
records its arguments and makes the folders it is asked for: nothing touches the network.
"""

from __future__ import annotations

import dataclasses
import getpass
import json
import os
import re
import signal
import socket
import stat
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.models import codebase, commands
from coperceive.models.codebase import (
    BUILD_MESSAGES,
    BUILD_SCRIPT,
    CLONE_SCRIPT,
    MESSAGES,
    ClonePlan,
    CodeError,
    from_repository,
    plan_build,
    plan_clone,
    register,
    registered_python,
    shell_quote,
    work_area,
)
from coperceive.models.runner import check_plugin_python
from coperceive.models.spec import ModelSpecError
from coperceive.repro.experiment import Experiment, Repository
from coperceive.repro.schema import validate_experiment
from coperceive.repro.scrub import leaks

from tests.test_repro_capsule import capsule

REPO = Path(__file__).resolve().parents[1]
VECTORS: dict[str, Any] = json.loads(
    (REPO / "tests" / "fixtures" / "model_code" / "vectors.json").read_text(encoding="utf-8")
)
ACCEPTED: list[dict[str, Any]] = VECTORS["accepted"]
REFUSED: list[dict[str, Any]] = VECTORS["refused"]
BUILD_ACCEPTED: list[dict[str, Any]] = VECTORS["build_accepted"]
BUILD_REFUSED: list[dict[str, Any]] = VECTORS["build_refused"]
RECORDS: list[dict[str, Any]] = VECTORS["records"]
FIELDS = ("url", "commit", "package", "python", "results_root")
FAKE_SWITCHES = (
    "FAKE_GIT_CLONE_FAIL",
    "FAKE_GIT_CHECKOUT_FAIL",
    "FAKE_GIT_CHECKOUT_HEAD",
    "FAKE_GIT_REVPARSE_FAIL",
    "FAKE_GIT_STATUS",
    "FAKE_GIT_STATUS_FAIL",
)
URL = "https://github.com/example-lab/example-model"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"

FAKE_GIT = """#!/bin/sh
# Records each call, then plays the part of git the clone script uses. No network.
{
  for name in GIT_TERMINAL_PROMPT GIT_ASKPASS GIT_CONFIG_NOSYSTEM GIT_CONFIG_GLOBAL \\
      GIT_LFS_SKIP_SMUDGE GIT_DIR GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT; do
    eval "value=\\${$name-unset}"
    printf '%s=%s ' "$name" "$value"
  done
  printf 'ulimit=%s |' "$(ulimit -f)"
  for arg in "$@"; do printf '[%s]' "$arg"; done
  printf '\\n'
} >> "$FAKE_GIT_LOG"
dir=.
while [ $# -gt 0 ]; do
  case $1 in
    -c) shift 2 ;;
    -C) dir=$2; shift 2 ;;
    *) break ;;
  esac
done
command=$1; shift
for last in "$@"; do :; done
case $command in
  clone)
    [ -z "${FAKE_GIT_CLONE_FAIL-}" ] || exit 128
    mkdir -p "$last/.git"
    echo 1111111111111111111111111111111111111111 > "$last/.git/fake-head" ;;
  checkout)
    [ -z "${FAKE_GIT_CHECKOUT_FAIL-}" ] || exit 128
    echo "${FAKE_GIT_CHECKOUT_HEAD:-$last}" > "$dir/.git/fake-head" ;;
  rev-parse)
    [ -z "${FAKE_GIT_REVPARSE_FAIL-}" ] || exit 128
    cat "$dir/.git/fake-head" ;;
  status)
    [ -z "${FAKE_GIT_STATUS_FAIL-}" ] || exit 128
    printf '%s' "${FAKE_GIT_STATUS-}" ;;
  *) exit 2 ;;
esac
"""
OVERRIDES = [
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.askPass=",
    "-c",
    "credential.helper=",
    "-c",
    "http.extraHeader=",
    "-c",
    "protocol.allow=never",
    "-c",
    "protocol.https.allow=always",
    "-c",
    "submodule.recurse=false",
    "-c",
    "http.lowSpeedLimit=1000",
    "-c",
    "http.lowSpeedTime=60",
]


def _plan(case: dict[str, Any]) -> ClonePlan:
    return plan_clone(*(case[field] for field in FIELDS))


def _name(case: dict[str, Any]) -> str:
    return f"{case.get('message', 'accepted')}: {case['name']}"


# -- the shared cases --------------------------------------------------------------------------


def test_the_script_and_the_messages_are_the_shared_ones() -> None:
    assert VECTORS["script"] == CLONE_SCRIPT
    assert VECTORS["messages"] == dict(MESSAGES)
    # One line, no single quote (it is quoted as one word) and no '!' (csh history).
    assert not any(character in CLONE_SCRIPT for character in "'!\n")


@pytest.mark.parametrize("case", ACCEPTED, ids=[_name(case) for case in ACCEPTED])
def test_accepted_cases_build_the_shared_folder_and_command(case: dict[str, Any]) -> None:
    plan = _plan(case)
    assert plan.target == case["target"]
    assert plan.registration.clone_url == case["clone_url"]
    assert plan.command == f"sh -c '{CLONE_SCRIPT}' sh {case['args']}"
    assert dataclasses.asdict(plan.registration.repository()) == case["code"]
    assert plan.registration.python == (case["python"] or None)
    work = work_area(case["results_root"])
    code = case["code"]
    assert plan.target.startswith(work + "/")
    assert plan.target[len(work) + 1 :].split("/") == [
        plan.registration.host,
        code["owner"],
        code["name"],
        code["commit"],
    ]


@pytest.mark.parametrize("case", REFUSED, ids=[_name(case) for case in REFUSED])
def test_refused_cases_give_the_shared_message(case: dict[str, Any]) -> None:
    with pytest.raises(CodeError) as caught:
        _plan(case)
    assert str(caught.value) == VECTORS["messages"][case["message"]]


def test_the_build_script_its_messages_limits_and_exit_codes_are_the_shared_ones() -> None:
    assert VECTORS["build_script"] == BUILD_SCRIPT
    assert VECTORS["build_messages"] == dict(BUILD_MESSAGES)
    assert VECTORS["limits"] == {"clone": commands.CLONE_LIMIT, "build": commands.BUILD_LIMIT}
    for step, script in (("clone", CLONE_SCRIPT), ("build", BUILD_SCRIPT)):
        # Exit 1 is only the subshell of the build that cannot enter its own folder.
        codes = {int(code) for code in re.findall(r"exit (\d+)", script)} - {1}
        assert VECTORS["exit_codes"][step] == sorted(codes), step


@pytest.mark.parametrize("case", BUILD_ACCEPTED, ids=lambda case: str(case["name"]))
def test_accepted_builds_give_the_shared_command(case: dict[str, Any]) -> None:
    plan = plan_build(case["folder"], case["setup"], case["python"])
    assert plan.build == case["build"]
    assert plan.command == f"sh -c '{BUILD_SCRIPT}' sh {case['args']}"


@pytest.mark.parametrize("case", BUILD_REFUSED, ids=lambda case: str(case["name"]))
def test_refused_builds_give_the_shared_message(case: dict[str, Any]) -> None:
    message = {**VECTORS["messages"], **VECTORS["build_messages"]}[case["message"]]
    with pytest.raises(CodeError) as caught:
        plan_build(case["folder"], case["setup"], case["python"])
    assert str(caught.value) == message


@pytest.mark.parametrize("case", RECORDS, ids=lambda case: str(case["name"]))
def test_each_state_of_the_interpreter_record_is_read_as_the_app_reads_it(
    case: dict[str, Any], tmp_path: Path
) -> None:
    """The app reads the record over SSH with a script of its own (``RECORD_SCRIPT`` in
    ``src-tauri/src/model_code_plan.rs``); its test reads the same states, and refuses the
    recorded interpreters that ``check_plugin_python`` refuses here."""
    owner = tmp_path / "coperceive-models" / "github.com" / "example-lab"
    folder = owner / "example-model" / ("0123456789" * 4)
    folder.mkdir(parents=True)
    for above in (folder.parent, *folder.parent.parents[:3]):
        above.chmod(0o755)
    record = Path(f"{folder}.python")
    interpreter = tmp_path / "interpreter"
    if case.get("interpreter") == "folder":
        interpreter.mkdir()
    elif case.get("interpreter") in ("runs", "not_executable"):
        interpreter.write_text("", encoding="utf-8")
        interpreter.chmod(0o755 if case["interpreter"] == "runs" else 0o644)
    if case["kind"] == "dir":
        record.mkdir()
    elif case["text"] is not None:
        written = tmp_path / "elsewhere" if case["kind"] == "link" else record
        text = case["text"].replace("{interpreter}", str(interpreter))
        written.write_text(text, encoding="utf-8")
        written.chmod(case["mode"])
        if case["kind"] == "link":
            record.symlink_to(written)
    owner.chmod(case.get("owner_mode", 0o755))
    if case["why"] is None:
        python = registered_python(str(folder))
        # As a Path, which is how the job line writes it.
        assert (python and str(Path(python))) == (case["python"] and str(interpreter))
        if "refused" in case:
            with pytest.raises(ModelSpecError) as refused:
                check_plugin_python(interpreter)
            assert str(refused.value) == case["refused"].format(interpreter=interpreter)
        elif python is not None:
            assert check_plugin_python(Path(python)) == interpreter
        return
    why = case["why"].format(record=record, owner=owner)
    with pytest.raises(CodeError) as caught:
        registered_python(str(folder))
    assert str(caught.value) == VECTORS["build_messages"]["record"].format(why=why)


def test_the_refused_cases_cover_the_shell_matrix_and_every_message() -> None:
    values = [case[field] for case in REFUSED for field in FIELDS if case[field]]
    for needle in (" ", "'", '"', "$", "`", "\\", "\n"):
        assert any(needle in value for value in values), needle
    assert any(value.startswith("-") for value in values)
    assert any(not value.isascii() for value in values)
    # The two messages no shared case reaches have their own tests below.
    assert {case["message"] for case in REFUSED} == set(MESSAGES) - {"url_long", "target"}


def test_a_long_address_is_refused() -> None:
    with pytest.raises(CodeError, match="longer than 300 characters"):
        register(f"https://github.com/o/{'r' * 290}", COMMIT, "pkg")


def test_the_folder_cannot_leave_the_work_area() -> None:
    work = "/data/runs/coperceive-models"
    for parts in (
        ("github.com", "..", "r", "c"),
        ("github.com", "o/../..", "r", "c"),
        ("", "o", "r", "c"),
        ("github.com", "o", ".", "c"),
    ):
        with pytest.raises(CodeError) as caught:
            codebase._inside(work, parts)
        assert str(caught.value) == MESSAGES["target"]
    assert codebase._inside(work, ("github.com", "o", "r", "c")) == f"{work}/github.com/o/r/c"


def test_words_are_quoted_as_the_app_quotes_them() -> None:
    assert shell_quote("") == "''"
    assert shell_quote("a-b_c./:@%+=,9") == "a-b_c./:@%+=,9"
    assert shell_quote("a b") == "'a b'"
    assert shell_quote("it's") == "'it'\\''s'"
    assert shell_quote("$x`y`") == "'$x`y`'"
    assert shell_quote("-n") == "-n"
    assert shell_quote("\u00e9") == "'\u00e9'"


def test_the_script_is_valid_posix_shell() -> None:
    checked = subprocess.run(["sh", "-n", "-c", CLONE_SCRIPT], capture_output=True, check=False)
    assert checked.returncode == 0, checked.stderr


# -- running the command against a fake git ----------------------------------------------------


@pytest.fixture
def fake_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A fake ``git`` first on ``PATH``; yields the log file it appends to.

    The umask is pinned so that files the tests write themselves are not group-writable on a
    machine whose default umask is 002 (the script sets its own)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(FAKE_GIT, encoding="utf-8")
    git.chmod(git.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "git.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))
    for name in FAKE_SWITCHES:
        monkeypatch.delenv(name, raising=False)
    umask = os.umask(0o022)
    yield log
    os.umask(umask)


def _calls(log: Path) -> list[tuple[str, list[str]]]:
    if not log.exists():
        return []
    calls: list[tuple[str, list[str]]] = []
    for line in log.read_text(encoding="utf-8").splitlines():
        env, _, args = line.partition(" |")
        calls.append((env, args[1:-1].split("][") if args else []))
    return calls


def _subcommand(args: list[str]) -> str:
    rest = args
    while rest and rest[0] in ("-c", "-C"):
        rest = rest[2:]
    return rest[0]


def _clone(tmp_path: Path) -> tuple[ClonePlan, subprocess.CompletedProcess[str]]:
    plan = plan_clone(URL, COMMIT, "example_pkg", None, str(tmp_path / "results"))
    done = subprocess.run(
        ["sh", "-c", plan.command], capture_output=True, text=True, timeout=60, check=False
    )
    return plan, done


def test_the_clone_runs_git_without_prompts_askpass_user_config_hooks_submodules_or_lfs(
    tmp_path: Path, fake_git: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What a user's shell may hold: an editor's askpass helper, the user's own config file and
    # config from the environment, a prompt switched on, another repository.
    monkeypatch.setenv("GIT_ASKPASS", "/opt/editor/askpass.sh")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "user.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'url.https://x@github.com/.insteadof'='y'")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere" / ".git"))
    plan, done = _clone(tmp_path)
    assert done.returncode == 0, done.stderr
    expected = f"coperceive: {plan.target} is at commit {COMMIT} with no changes."
    assert done.stdout.strip() == expected
    calls = _calls(fake_git)
    assert [_subcommand(args) for _, args in calls] == ["clone", "checkout", "rev-parse", "status"]
    for env, _ in calls:
        seen = {key: value for key, _, value in (item.partition("=") for item in env.split())}
        assert seen == {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "",  # set and empty: git then asks no askpass program at all
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "GIT_DIR": "unset",
            "GIT_CONFIG_PARAMETERS": "unset",
            "GIT_CONFIG_COUNT": "unset",
            "ulimit": "4194304",
        }
    _, clone = calls[0]
    assert clone == [
        *OVERRIDES,
        "clone",
        "--quiet",
        "--no-checkout",
        "--no-recurse-submodules",
        "--filter=blob:none",
        "--",
        "https://github.com/example-lab/example-model.git",
        plan.target,
    ]
    for _, args in calls[1:]:
        assert args[: len(OVERRIDES)] == OVERRIDES
    assert calls[1][1][-3:] == ["--quiet", "--detach", COMMIT]
    assert (Path(plan.target) / ".git").is_dir()


def test_a_second_run_reuses_the_clone_and_clones_nothing(tmp_path: Path, fake_git: Path) -> None:
    _clone(tmp_path)
    plan, again = _clone(tmp_path)
    assert again.returncode == 0, again.stderr
    assert f"checking the clone that is already in {plan.target}" in again.stdout
    assert [_subcommand(args) for _, args in _calls(fake_git)][4:] == ["rev-parse", "status"]


def test_a_checkout_at_another_commit_is_refused(
    tmp_path: Path, fake_git: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GIT_CHECKOUT_HEAD", OTHER)
    plan, done = _clone(tmp_path)
    assert done.returncode == 5
    expected = f"{plan.target} is at commit {OTHER}, not at the registered commit {COMMIT}"
    assert expected in done.stderr
    assert "Remove that folder" in done.stderr


def test_an_existing_clone_at_another_commit_is_refused(tmp_path: Path, fake_git: Path) -> None:
    plan, _ = _clone(tmp_path)
    (Path(plan.target) / ".git" / "fake-head").write_text(f"{OTHER}\n", encoding="utf-8")
    _, again = _clone(tmp_path)
    assert again.returncode == 5
    assert "not at the registered commit" in again.stderr


def test_a_tree_with_changed_or_added_files_is_refused(
    tmp_path: Path, fake_git: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GIT_STATUS", "?? extra_module.py\n")
    _, done = _clone(tmp_path)
    assert done.returncode == 6
    assert "has changed, added, deleted or ignored files" in done.stderr
    status = [args for _, args in _calls(fake_git) if _subcommand(args) == "status"]
    assert status[0][-3:] == ["--porcelain", "--untracked-files=all", "--ignored"]


def test_a_folder_that_is_not_a_clone_is_refused_and_git_is_not_called(
    tmp_path: Path, fake_git: Path
) -> None:
    plan = plan_clone(URL, COMMIT, "example_pkg", None, str(tmp_path / "results"))
    Path(plan.target).mkdir(parents=True)
    _, done = _clone(tmp_path)
    assert done.returncode == 3
    assert "exists and is not a git clone" in done.stderr
    assert _calls(fake_git) == []


def test_a_commit_the_repository_does_not_have_is_refused(
    tmp_path: Path, fake_git: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GIT_CHECKOUT_FAIL", "1")
    _, done = _clone(tmp_path)
    assert done.returncode == 4
    assert f"commit {COMMIT} could not be checked out from" in done.stderr
    assert "or downloading or writing its files failed" in done.stderr


def test_a_head_git_cannot_read_is_refused(
    tmp_path: Path, fake_git: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GIT_REVPARSE_FAIL", "1")
    plan, done = _clone(tmp_path)
    assert done.returncode == 5
    expected = f"{plan.target} is at commit unknown, not at the registered commit {COMMIT}"
    assert expected in done.stderr


def test_a_status_git_cannot_read_is_refused(
    tmp_path: Path, fake_git: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GIT_STATUS_FAIL", "1")
    _, done = _clone(tmp_path)
    assert done.returncode == 6
    assert "has changed, added, deleted or ignored files" in done.stderr


@pytest.mark.parametrize("where", ["clone folder", "file in the clone", "coperceive-models"])
def test_a_clone_another_account_could_change_is_refused_before_git_runs(
    tmp_path: Path, fake_git: Path, where: str
) -> None:
    plan, first = _clone(tmp_path)
    assert first.returncode == 0, first.stderr
    target = Path(plan.target)
    path, bit = {
        "clone folder": (target, stat.S_IWGRP),
        "file in the clone": (target / ".git" / "fake-head", stat.S_IWOTH),
        "coperceive-models": (Path(work_area(str(tmp_path / "results"))), stat.S_IWGRP),
    }[where]
    path.chmod(path.stat().st_mode | bit)
    calls = len(_calls(fake_git))
    _, again = _clone(tmp_path)
    assert again.returncode == 8
    refusal = f"{plan.target}, or a folder above it up to coperceive-models, can be changed"
    assert refusal in again.stderr
    assert len(_calls(fake_git)) == calls  # no git call in a folder others may have changed


def test_a_symbolic_link_in_the_clone_is_not_taken_for_a_writable_file(
    tmp_path: Path, fake_git: Path
) -> None:
    plan, _ = _clone(tmp_path)
    (Path(plan.target) / "link-to-model.py").symlink_to("model.py")
    _, again = _clone(tmp_path)
    assert again.returncode == 0, again.stderr


def test_a_clone_folder_that_is_a_symbolic_link_is_followed_and_checked(
    tmp_path: Path, fake_git: Path
) -> None:
    plan, first = _clone(tmp_path)
    assert first.returncode == 0, first.stderr
    target = Path(plan.target)
    copy = tmp_path / "elsewhere" / COMMIT
    copy.parent.mkdir()
    target.rename(copy)
    target.symlink_to(copy, target_is_directory=True)
    # The user's own link to a folder only the user can change: followed, checked and accepted.
    _, linked = _clone(tmp_path)
    assert linked.returncode == 0, linked.stderr
    # A file behind the link that the group can change is found too, before git runs.
    head = copy / ".git" / "fake-head"
    head.chmod(head.stat().st_mode | stat.S_IWGRP)
    calls = len(_calls(fake_git))
    _, again = _clone(tmp_path)
    assert again.returncode == 8
    refusal = f"{plan.target}, or a folder above it up to coperceive-models, can be changed"
    assert refusal in again.stderr
    assert len(_calls(fake_git)) == calls


@pytest.mark.parametrize("where", ["coperceive-models", "folder holding the clone"])
def test_a_symbolic_link_above_the_clone_is_refused_before_git_runs(
    tmp_path: Path, fake_git: Path, where: str
) -> None:
    plan, first = _clone(tmp_path)
    assert first.returncode == 0, first.stderr
    folder = {
        "coperceive-models": Path(work_area(str(tmp_path / "results"))),
        "folder holding the clone": Path(plan.target).parent,
    }[where]
    moved = tmp_path / "elsewhere"
    folder.rename(moved)
    folder.symlink_to(moved, target_is_directory=True)
    calls = len(_calls(fake_git))
    _, again = _clone(tmp_path)
    assert again.returncode == 8
    assert "or a folder above it is a symbolic link" in again.stderr
    assert len(_calls(fake_git)) == calls


def test_the_clone_is_writable_by_the_user_only_whatever_the_umask(
    tmp_path: Path, fake_git: Path
) -> None:
    umask = os.umask(0o002)
    try:
        plan, done = _clone(tmp_path)
    finally:
        os.umask(umask)
    assert done.returncode == 0, done.stderr
    work = Path(work_area(str(tmp_path / "results")))
    for path in (work, Path(plan.target).parent, Path(plan.target), Path(plan.target) / ".git"):
        assert path.stat().st_mode & 0o022 == 0, path


def test_a_failed_clone_says_that_nothing_was_run(
    tmp_path: Path, fake_git: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GIT_CLONE_FAIL", "1")
    plan, done = _clone(tmp_path)
    assert done.returncode == 7
    assert "Nothing was run" in done.stderr
    assert not Path(plan.target).exists()


# -- the CLI -----------------------------------------------------------------------------------


def _cli(results: Path, *extra: str) -> list[str]:
    return [
        "model",
        "clone",
        "--url",
        URL,
        "--commit",
        COMMIT,
        "--package",
        "example_pkg",
        "--results-root",
        str(results),
        *extra,
    ]


def test_the_cli_prints_the_command_and_runs_nothing_without_run(
    tmp_path: Path, fake_git: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(_cli(tmp_path / "results"))
    out = capsys.readouterr().out
    plan = plan_clone(URL, COMMIT, "example_pkg", None, str(tmp_path / "results"))
    lines = out.splitlines()
    assert lines[lines.index("command:") + 1] == plan.command
    assert f"folder: {plan.target}" in lines
    assert "interpreter: the plugin manifest's own" in lines
    record = next(line for line in lines if line.startswith("experiment model.code: "))
    code = json.loads(record.removeprefix("experiment model.code: "))
    assert code == dataclasses.asdict(plan.registration.repository())
    assert "Nothing was run. Add --run" in out
    assert _calls(fake_git) == [] and not (tmp_path / "results").exists()


def test_the_cli_runs_the_printed_command_with_run(
    tmp_path: Path, fake_git: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    main(_cli(tmp_path / "results", "--run"))
    out = capfd.readouterr().out
    assert f"is at commit {COMMIT} with no changes." in out
    assert [_subcommand(args) for _, args in _calls(fake_git)][0] == "clone"


def test_the_cli_passes_on_a_refused_clone(
    tmp_path: Path,
    fake_git: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FAKE_GIT_STATUS", " M model.py\n")
    with pytest.raises(SystemExit) as caught:
        main(_cli(tmp_path / "results", "--run"))
    assert caught.value.code == 6
    assert "stopped with exit code 6" in capfd.readouterr().err


@pytest.mark.parametrize("step", ["clone", "build"])
def test_the_cli_says_the_shared_sentence_for_an_exit_code(
    step: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    def stopped(command: str, limit: int, what: str = "clone") -> int:
        assert (what, limit) == (step, VECTORS["limits"][step])
        return 8

    monkeypatch.setattr(commands, "_run_clone", stopped)
    case = BUILD_ACCEPTED[0]
    options = ("--code-dir", case["folder"], "--setup", case["setup"], "--python", case["python"])
    argv = _cli(tmp_path, "--run") if step == "clone" else ["model", "build", *options, "--run"]
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 8
    start, end = VECTORS["stopped"][step]
    assert f"{start}8; the line above says why.{end}\n" == capfd.readouterr().err


def test_the_cli_stops_the_whole_command_when_it_takes_too_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[dict[str, Any]] = []
    signals: list[tuple[int, int]] = []

    class SlowCommand:
        pid = 4242

        def __init__(self, argv: list[str], **options: Any) -> None:
            started.append({"argv": argv, **options})

        def wait(self, timeout: float | None = None) -> int:
            if not signals:
                raise subprocess.TimeoutExpired("sh", timeout or 0)
            return -signal.SIGTERM

    def killpg(pid: int, sig: int) -> None:
        signals.append((pid, sig))

    monkeypatch.setattr(subprocess, "Popen", SlowCommand)
    monkeypatch.setattr(os, "killpg", killpg)
    with pytest.raises(SystemExit) as caught:
        main(_cli(tmp_path / "results", "--run"))
    assert caught.value.code == 1
    assert started[0]["argv"][:2] == ["sh", "-c"]
    assert started[0]["start_new_session"] is True  # its own group, so killpg reaches git
    assert signals == [(4242, signal.SIGTERM)]
    err = capsys.readouterr().err
    assert f"did not finish within {commands.CLONE_LIMIT} seconds, so coperceive stopped it" in err


def test_the_cli_refuses_a_branch_with_the_message(
    tmp_path: Path, fake_git: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = _cli(tmp_path / "results", "--run")
    arguments[arguments.index(COMMIT)] = "main"
    with pytest.raises(SystemExit) as caught:
        main(arguments)
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert captured.err.strip() == MESSAGES["commit"]
    assert captured.out == "" and _calls(fake_git) == []


# -- the experiment record ---------------------------------------------------------------------


@pytest.fixture
def fixed_runtime_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the account, host and home the leak scan reads from the machine it runs on."""
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setenv("HOME", "/home/zz9999")  # what Path.home() reads on POSIX
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")


@pytest.mark.usefixtures("fixed_runtime_markers")
def test_a_registration_is_recorded_in_the_experiment_and_read_back() -> None:
    experiment = Experiment.from_json(capsule()["experiment"])
    registration = register(URL, COMMIT, "example_pkg", "/opt/envs/model/bin/python")
    recorded = replace(experiment, model=replace(experiment.model, code=registration.repository()))
    block = recorded.to_json()
    assert cast(dict[str, Any], block["model"])["code"] == {
        "forge": "github",
        "owner": "example-lab",
        "name": "example-model",
        "commit": COMMIT,
        "package": "example_pkg",
    }
    # No address and no interpreter path: the capsule stays clean for sharing.
    assert leaks(block) == []
    back = Experiment.from_json(block)
    assert back == recorded and back.id != experiment.id
    assert back.model.code is not None
    assert from_repository(back.model.code) == replace(registration, python=None)
    assert from_repository(back.model.code, "/opt/envs/model/bin/python") == registration


def test_a_capsule_without_a_package_keeps_its_json_and_its_id() -> None:
    block = capsule()["experiment"]
    assert "package" not in block["model"]["code"]
    experiment = Experiment.from_json(block)
    assert experiment.model.code is not None and experiment.model.code.package is None
    assert experiment.to_json() == block


def test_the_schema_takes_a_package_name_and_refuses_a_dotted_one() -> None:
    block = capsule()["experiment"]
    block["model"]["code"]["package"] = "example_pkg"
    assert validate_experiment(block) == []
    block["model"]["code"]["package"] = "a.b"
    problems = validate_experiment(block)
    assert len(problems) == 1 and problems[0].startswith("$.model.code.package")


def test_an_experiment_record_that_is_not_a_registration_is_refused() -> None:
    with pytest.raises(CodeError) as caught:
        from_repository(Repository("forge-a", "o", "r", COMMIT, "pkg"))
    assert str(caught.value) == MESSAGES["url_host"]
    with pytest.raises(CodeError) as caught:
        from_repository(Repository("github", "o", "r", COMMIT))
    assert str(caught.value) == MESSAGES["package"]
