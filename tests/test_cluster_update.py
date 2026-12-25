# SPDX-License-Identifier: Apache-2.0
"""``coperceive cluster update``: the update command and its read-only check.

The cases in ``tests/fixtures/cluster_update/vectors.json`` are read by the desktop app's
Rust tests too (``src-tauri/src/cluster_update.rs``), so the app and the CLI build the same
command text and read the check the same way. The rest runs the real check and the real
update with ``sh`` and ``git`` against a throwaway origin and checkout in ``tmp_path``,
in a folder whose name starts with ``-`` and has a space, quotes, ``$``, backticks and
non-ASCII letters; pip is a fake Python that only records its arguments. Nothing reaches a
network or a real coperceive copy.
"""

from __future__ import annotations

import codecs
import io
import json
import os
import shlex
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from coperceive import cluster_update
from coperceive.cli import main
from coperceive.cluster_update import (
    PRECHECK_SCRIPT,
    UpdateRefused,
    os_text,
    precheck_command,
    read_precheck,
    same_release,
    shell_quote,
    update_target,
)

REPO = Path(__file__).resolve().parents[1]
VECTORS: dict[str, Any] = json.loads(
    (REPO / "tests" / "fixtures" / "cluster_update" / "vectors.json").read_text(encoding="utf-8")
)
PRECHECKS: list[dict[str, Any]] = VECTORS["prechecks"]["cases"]
# The checkout's folder name: it starts with "-" and has a space, quotes, $, backticks and
# non-ASCII letters.
HOSTILE = '-x it\'s "q" $HOME `id` données'


@pytest.mark.parametrize("case", VECTORS["commands"], ids=[c["name"] for c in VECTORS["commands"]])
def test_the_update_and_the_check_are_the_shared_text(case: dict[str, Any]) -> None:
    target = update_target(case["coperceive_command"], case["location"], case["version"])
    assert target.command == case["update"]
    assert target.tag == case["tag"]
    assert target.location == case["location"]
    assert precheck_command(target.location, target.tag) == (
        f"{VECTORS['precheck_script']} sh {case['precheck_args']}"
    )


def test_the_check_script_is_the_shared_text() -> None:
    assert PRECHECK_SCRIPT == VECTORS["precheck_script"]


@pytest.mark.parametrize("case", VECTORS["refusals"], ids=[c["name"] for c in VECTORS["refusals"]])
def test_a_refused_profile_or_folder_gets_the_shared_message(case: dict[str, Any]) -> None:
    with pytest.raises(UpdateRefused) as refused:
        update_target(case["coperceive_command"], case["location"], case["version"])
    assert str(refused.value) == case["message"]


@pytest.mark.parametrize("case", PRECHECKS, ids=[c["name"] for c in PRECHECKS])
def test_the_check_output_reads_to_the_shared_outcome(case: dict[str, Any]) -> None:
    checks = VECTORS["prechecks"]
    read = read_precheck(case["stdout"], checks["location"], checks["tag"])
    assert (read.outcome, read.message, read.current) == (
        case["outcome"],
        case["message"],
        case["current"],
    )


@pytest.mark.parametrize(
    ("value", "quoted"),
    [
        ("", "''"),
        ("plain/path-1.2_x:y@z%+=,", "plain/path-1.2_x:y@z%+=,"),
        ("-leading", "-leading"),
        ("a b", "'a b'"),
        ("it's", "'it'\\''s'"),
        ('$HOME `id` "q"', "'$HOME `id` \"q\"'"),
        ("données", "'données'"),
    ],
)
def test_shell_quote_matches_the_app(value: str, quoted: str) -> None:
    assert shell_quote(value) == quoted
    assert shlex.split(quoted) == [value]


# The real check and update against a throwaway origin.


def _env(home: Path) -> dict[str, str]:
    """The environment of the test's git and sh commands: git reads no configuration of
    the user's (HOME, XDG_CONFIG_HOME and the global file are the test's own, the system
    file is skipped), and no GIT_ variable of the test process is passed on (under a git
    hook, GIT_DIR or GIT_INDEX_FILE would point git at another repository)."""
    config = home / "gitconfig"
    config.write_text("", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home),
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test",
        }
    )
    return env


def _git(env: dict[str, str], *args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _sh(env: dict[str, str], command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", "-c", command], capture_output=True, text=True, env=env, timeout=60, check=False
    )


def _checkout(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """An origin with tags v9.9.8 and v9.9.9 and a checkout of it at v9.9.8."""
    env = _env(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    _git(env, "-C", str(source), "init", "-q")
    for version in ("9.9.8", "9.9.9"):
        (source / "VERSION").write_text(version + "\n", encoding="utf-8")
        _git(env, "-C", str(source), "add", "VERSION")
        _git(env, "-C", str(source), "commit", "-q", "-m", version)
        _git(env, "-C", str(source), "tag", f"v{version}")
    origin = tmp_path / "origin.git"
    _git(env, "clone", "-q", "--bare", str(source), str(origin))
    checkout = tmp_path / "home ü" / HOSTILE
    checkout.parent.mkdir()
    _git(env, "clone", "-q", str(origin), str(checkout))
    _git(env, "-C", str(checkout), "checkout", "-q", "v9.9.8")
    return checkout, env


def _check(checkout: Path, env: dict[str, str], tag: str = "v9.9.9") -> tuple[str, str, str]:
    result = _sh(env, precheck_command(str(checkout), tag))
    read = read_precheck(result.stdout, str(checkout), tag)
    return read.outcome, read.message, read.current


def _fake_python(tmp_path: Path, version: str = "9.9.9", on_pip: str = "") -> tuple[Path, Path]:
    """A Python that records its arguments, answers ``-m coperceive --version`` with
    ``version`` and runs the shell text ``on_pip`` for ``-m pip``."""
    log = tmp_path / "python-calls.txt"
    python = tmp_path / "py dir ü" / "python"
    python.parent.mkdir()
    python.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\n"
        f'if [ "$3" = "--version" ]; then echo "coperceive {version}"; fi\n'
        + (f'if [ "$2" = "pip" ]; then {on_pip}; fi\n' if on_pip else ""),
        encoding="utf-8",
    )
    python.chmod(python.stat().st_mode | stat.S_IXUSR)
    return python, log


def test_the_real_check_passes_on_a_clean_checkout_at_an_older_tag(tmp_path: Path) -> None:
    checkout, env = _checkout(tmp_path)
    outcome, message, current = _check(checkout, env)
    assert (outcome, message) == ("ready", "")
    assert current.startswith("at tag v9.9.8 (")


def test_the_real_check_refuses_each_problem_and_changes_nothing(tmp_path: Path) -> None:
    checkout, env = _checkout(tmp_path)
    head = _git(env, "-C", str(checkout), "rev-parse", "HEAD")
    assert _check(checkout, env, "v9.9.10")[0] == "tag_missing"

    (checkout / "notes.txt").write_text("mine\n", encoding="utf-8")
    outcome, message, _ = _check(checkout, env)
    assert outcome == "changes"
    assert "1 changed or untracked file," in message
    (checkout / "notes.txt").unlink()
    (checkout / "VERSION").write_text("edited\n", encoding="utf-8")
    assert _check(checkout, env)[0] == "changes"
    _git(env, "-C", str(checkout), "checkout", "-q", "--", "VERSION")

    _git(env, "-C", str(checkout), "commit", "-q", "--allow-empty", "-m", "local")
    assert _check(checkout, env)[0] == "unknown_commit"
    _git(env, "-C", str(checkout), "checkout", "-q", "v9.9.8")

    _git(env, "-C", str(checkout), "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    assert _check(checkout, env)[0] == "remote_unreachable"
    _git(env, "-C", str(checkout), "remote", "remove", "origin")
    assert _check(checkout, env)[0] == "no_origin"

    assert _check(tmp_path / "home ü", env)[0] == "not_a_checkout"
    assert _git(env, "-C", str(checkout), "rev-parse", "HEAD") == head
    assert _git(env, "-C", str(checkout), "status", "--porcelain") == ""


def test_the_real_update_moves_the_checkout_and_installs_it_with_the_profile_python(
    tmp_path: Path,
) -> None:
    checkout, env = _checkout(tmp_path)
    python, log = _fake_python(tmp_path)
    target = update_target([str(python), "-m", "coperceive"], str(checkout), "9.9.9")
    result = _sh(env, target.command)
    assert result.returncode == 0, result.stderr
    assert _git(env, "-C", str(checkout), "describe", "--exact-match", "--tags", "HEAD") == (
        "v9.9.9"
    )
    assert log.read_text(encoding="utf-8").splitlines() == [f"-m pip install -e {checkout}"]
    assert _check(checkout, env)[0] == "ready"


def _profile(tmp_path: Path, python: Path) -> Path:
    return _profile_with(tmp_path, [str(python), "-m", "coperceive"])


def _profile_with(tmp_path: Path, coperceive_command: list[str]) -> Path:
    path = tmp_path / "profile.json"
    profile = {
        "name": "cluster-a",
        "ssh_alias": "cluster-a",
        "data_roots": ["/data"],
        "scratch_template": "/scratch/$USER/$SLURM_JOB_ID",
        "results_root": "/results",
        "environment": {"kind": "none", "coperceive_command": coperceive_command},
    }
    path.write_text(json.dumps({"profile": profile}), encoding="utf-8")
    return path


def _git_home(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    """The in-process CLI, and the check and update it starts, see git as ``_env`` sets it."""
    for key in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(key)
    for key in ("HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
        monkeypatch.setenv(key, env[key])


def test_the_cli_prints_the_command_and_runs_nothing_without_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout, env = _checkout(tmp_path)
    python, log = _fake_python(tmp_path)
    _git_home(monkeypatch, env)
    head = _git(env, "-C", str(checkout), "rev-parse", "HEAD")
    profile = _profile(tmp_path, python)
    main(
        ["cluster", "update", "--to", "9.9.9", "--checkout", str(checkout)]
        + ["--profile", str(profile)]
    )
    lines = capsys.readouterr().out.splitlines()
    command = update_target([str(python), "-m", "coperceive"], str(checkout), "9.9.9").command
    assert lines[0] == f"Checkout: {checkout}"
    assert lines[1].startswith("Now: at tag v9.9.8 (")
    assert lines[2:] == [
        "Release: v9.9.9",
        "Command:",
        command,
        "Nothing was run. Run this again with --run to run the command above.",
    ]
    assert _git(env, "-C", str(checkout), "rev-parse", "HEAD") == head
    assert not log.exists()


def test_the_cli_without_a_profile_installs_with_the_python_running_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout, env = _checkout(tmp_path)
    _git_home(monkeypatch, env)
    main(["cluster", "update", "--to", "9.9.9", "--checkout", str(checkout)])
    out = capsys.readouterr().out
    expected = update_target([sys.executable, "-m", "coperceive"], str(checkout), "9.9.9")
    assert f"\n{expected.command}\n" in out


def test_the_cli_runs_the_command_with_run_and_reports_the_new_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout, env = _checkout(tmp_path)
    python, log = _fake_python(tmp_path)
    _git_home(monkeypatch, env)
    profile = _profile(tmp_path, python)
    main(
        ["cluster", "update", "--to", "9.9.9", "--checkout", str(checkout)]
        + ["--profile", str(profile), "--run"]
    )
    out = capsys.readouterr().out
    assert "Running the command above." in out
    assert out.rstrip().endswith(f"coperceive in {checkout} now reports 9.9.9.")
    assert _git(env, "-C", str(checkout), "describe", "--exact-match", "--tags", "HEAD") == (
        "v9.9.9"
    )
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"-m pip install -e {checkout}",
        "-m coperceive --version",
    ]


def test_the_cli_refuses_a_dirty_checkout_even_with_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout, env = _checkout(tmp_path)
    python, log = _fake_python(tmp_path)
    _git_home(monkeypatch, env)
    (checkout / "notes.txt").write_text("mine\n", encoding="utf-8")
    head = _git(env, "-C", str(checkout), "rev-parse", "HEAD")
    with pytest.raises(SystemExit) as stopped:
        main(
            ["cluster", "update", "--to", "9.9.9", "--checkout", str(checkout)]
            + ["--profile", str(_profile(tmp_path, python)), "--run"]
        )
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert "has 1 changed or untracked file, so nothing was run." in captured.err
    assert "Running" not in captured.out
    assert _git(env, "-C", str(checkout), "rev-parse", "HEAD") == head
    assert (checkout / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert not log.exists()


def test_the_cli_refuses_a_bare_command_profile_before_running_anything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "name": "cluster-a",
                "host": "login.example.edu",
                "data_roots": ["/data"],
                "scratch_template": "/scratch/$USER",
                "results_root": "/results",
                "environment": {"coperceive_command": ["coperceive"]},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as stopped:
        main(["cluster", "update", "--to", "9.9.9", "--checkout", "/x", "--profile", str(profile)])
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not known which Python to install into" in captured.err


@pytest.mark.parametrize(("given", "without"), [("v9.9.9", "9.9.9"), (" V0.2.0rc1", "0.2.0rc1")])
def test_the_cli_refuses_a_version_with_a_leading_v_before_checking_anything(
    given: str, without: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_command(*args: object, **kwargs: object) -> object:
        raise AssertionError(f"nothing may run: {args}")

    monkeypatch.setattr(cluster_update.subprocess, "run", no_command)
    monkeypatch.setattr(cluster_update.subprocess, "Popen", no_command)
    with pytest.raises(SystemExit) as stopped:
        main(["cluster", "update", "--to", given, "--checkout", "/x", "--run"])
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    letter = given.strip()[0]
    assert captured.err.strip() == (
        f"--to {given.strip()} starts with {letter}, but the release tag adds the v itself, so "
        f"nothing was checked or run. Give the version without it: --to {without}"
    )


@pytest.mark.parametrize(
    ("found", "wanted", "same"),
    [
        ("0.2.0", "0.2.0", True),
        ("0.2.0rc1", "0.2.0-rc.1", True),
        ("0.2", "0.2.0", True),
        ("0.2.0+local.7", "0.2.0", True),
        ("v0.2.0", "0.2.0", True),
        ("0.2.0.dev0", "0.2.0", False),
        ("0.2.0rc1", "0.2.0", False),
        ("0.1.9", "0.2.0", False),
        ("not a version", "0.2.0", False),
        ("", "0.2.0", False),
    ],
)
def test_same_release_compares_as_the_app_does(found: str, wanted: str, same: bool) -> None:
    assert same_release(found, wanted) is same


def test_the_cli_accepts_the_normalised_spelling_of_a_pre_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout, env = _checkout(tmp_path)
    _git(env, "-C", str(tmp_path / "origin.git"), "tag", "v9.9.9-rc.1", "v9.9.9")
    python, _ = _fake_python(tmp_path, version="9.9.9rc1")
    _git_home(monkeypatch, env)
    main(
        ["cluster", "update", "--to", "9.9.9-rc.1", "--checkout", str(checkout)]
        + ["--profile", str(_profile(tmp_path, python)), "--run"]
    )
    out = capsys.readouterr().out
    assert out.rstrip().endswith(f"coperceive in {checkout} now reports 9.9.9rc1.")


def test_an_update_over_its_time_limit_is_stopped_with_its_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout, env = _checkout(tmp_path)
    python, _ = _fake_python(tmp_path, on_pip="sleep 30")
    _git_home(monkeypatch, env)
    monkeypatch.setattr(cluster_update, "UPDATE_TIMEOUT_S", 1)
    started = time.monotonic()
    with pytest.raises(SystemExit) as stopped:
        main(
            ["cluster", "update", "--to", "9.9.9", "--checkout", str(checkout)]
            + ["--profile", str(_profile(tmp_path, python)), "--run"]
        )
    assert stopped.value.code == 1
    assert time.monotonic() - started < cluster_update.STOP_GRACE_S, "SIGTERM was enough"
    err = capsys.readouterr().err
    assert err.startswith("The update ran longer than 1 s, so it was stopped.")
    assert f"{checkout} may be half-updated." in err


class _Process:
    """A stand-in for the update's shell: its first wait runs into the time limit."""

    pid = 4242

    def __init__(self, argv: list[str | bytes], **options: object) -> None:
        self.argv = argv
        self.options = options
        self.waits = 0

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        if self.waits == 1:
            raise subprocess.TimeoutExpired("sh", timeout or 0)
        return -15


def test_a_stopped_update_signals_the_whole_group_it_started_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processes: list[_Process] = []
    signals: list[tuple[int, int]] = []

    def start(argv: list[str | bytes], **options: object) -> _Process:
        processes.append(_Process(argv, **options))
        return processes[-1]

    def killpg(pid: int, sig: int) -> None:
        signals.append((pid, sig))

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(os, "killpg", killpg)
    with pytest.raises(subprocess.TimeoutExpired):
        cluster_update.run_in_own_group("git fetch && pip install -e .", 5)
    assert [(p.argv, p.options) for p in processes] == [
        (["sh", "-c", b"git fetch && pip install -e ."], {"start_new_session": True})
    ]
    assert signals == [(4242, signal.SIGTERM)], "the group, not only the shell"
    assert processes[0].waits == 2


# The command is UTF-8 text end to end, as the app's is, whatever the locale: on a cluster
# whose locale is ISO-8859-1, Python reads the UTF-8 name "venv ü" from argv as "venv Ã¼"
# and would print the profile's "ü" as the single byte 0xfc, which names no file.


def _latin1_fsencode(value: str | bytes) -> bytes:
    """``os.fsencode`` as it is under an ISO-8859-1 locale."""
    return value if isinstance(value, bytes) else value.encode("latin-1", "surrogateescape")


def _utf8_fsencode(value: str | bytes) -> bytes:
    """``os.fsencode`` as it is under a UTF-8 locale."""
    return value if isinstance(value, bytes) else value.encode("utf-8", "surrogateescape")


def _read_under_latin1(text: str) -> str:
    """``text`` as Python reads a UTF-8 name from argv under an ISO-8859-1 locale."""
    return text.encode("utf-8").decode("latin-1")


def _latin1_streams(monkeypatch: pytest.MonkeyPatch) -> tuple[io.BytesIO, io.BytesIO]:
    """stdout and stderr as they are under an ISO-8859-1 locale; returns their bytes."""
    out, err = io.BytesIO(), io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(out, encoding="latin-1"))
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(err, encoding="latin-1"))
    return out, err


def test_a_command_line_value_is_read_as_its_own_utf8_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The file-system encoding of the process running the tests does not matter here.
    monkeypatch.setattr(os, "fsencode", _utf8_fsencode)
    assert os_text("/home/u/données", "The checkout folder", "Rename it.") == "/home/u/données"
    # Bytes that are not UTF-8 (here 0xfc) reach Python as a surrogate escape.
    with pytest.raises(UpdateRefused) as refused:
        os_text("/home/u/venv \udcfc", "The checkout folder", "Rename it.")
    assert str(refused.value) == (
        "The checkout folder (/home/u/venv \ufffd) is not UTF-8 text, so nothing was checked "
        "or run. The update command is written in UTF-8, as the app writes it. Rename it."
    )
    with monkeypatch.context() as latin1:
        latin1.setattr(os, "fsencode", _latin1_fsencode)
        given = _read_under_latin1("/home/u/venv ü/bin/python")
        assert given != "/home/u/venv ü/bin/python"
        assert os_text(given, "The Python", "Rename it.") == "/home/u/venv ü/bin/python"
        with pytest.raises(UpdateRefused):
            os_text("/home/u/venv \u00fc", "The checkout folder", "Rename it.")


@pytest.mark.parametrize("case", VECTORS["commands"], ids=[c["name"] for c in VECTORS["commands"]])
def test_under_a_latin1_locale_the_cli_prints_and_checks_the_shared_command_in_utf8(
    case: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = _profile_with(tmp_path, case["coperceive_command"])
    checks: list[list[str | bytes]] = []

    def check(argv: list[str | bytes], **options: object) -> subprocess.CompletedProcess[bytes]:
        checks.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=b"REPO=0\n", stderr=b"")

    monkeypatch.setattr(cluster_update.subprocess, "run", check)
    out, err = _latin1_streams(monkeypatch)
    monkeypatch.setattr(os, "fsencode", _latin1_fsencode)
    with pytest.raises(SystemExit) as stopped:
        main(
            ["cluster", "update", "--to", case["version"], "--profile", str(profile)]
            + ["--checkout", _read_under_latin1(case["location"])]
        )
    sys.stdout.flush()
    sys.stderr.flush()
    assert stopped.value.code == 1, "the made-up folder is not a checkout"
    assert out.getvalue().split(b"\n")[2:4] == [b"Command:", case["update"].encode("utf-8")]
    script = f"{VECTORS['precheck_script']} sh {case['precheck_args']}"
    assert checks == [["sh", "-c", script.encode("utf-8")]]
    assert f"The folder {case['location']} is not".encode() in err.getvalue()


def test_under_a_latin1_locale_the_cli_runs_the_bytes_it_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout, env = _checkout(tmp_path)
    python, log = _fake_python(tmp_path)
    profile = _profile(tmp_path, python)
    _git_home(monkeypatch, env)
    command = update_target([str(python), "-m", "coperceive"], str(checkout), "9.9.9").command
    with monkeypatch.context() as latin1:
        out, _ = _latin1_streams(latin1)
        latin1.setattr(os, "fsencode", _latin1_fsencode)
        main(
            ["cluster", "update", "--to", "9.9.9", "--profile", str(profile), "--run"]
            + ["--checkout", _read_under_latin1(str(checkout))]
        )
        sys.stdout.flush()
        lines = out.getvalue().split(b"\n")
    assert lines[0] == f"Checkout: {checkout}".encode()
    assert lines[3:6] == [b"Command:", command.encode(), b"Running the command above."]
    assert lines[-2] == f"coperceive in {checkout} now reports 9.9.9.".encode()
    assert _git(env, "-C", str(checkout), "describe", "--exact-match", "--tags", "HEAD") == (
        "v9.9.9"
    )
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"-m pip install -e {checkout}",
        "-m coperceive --version",
    ]


def _non_utf8_locale(env: dict[str, str]) -> dict[str, str] | None:
    """``env`` for a child Python whose file-name or stdout encoding is not UTF-8: an
    ISO-8859-1 locale where the machine has one, else the C locale, both with UTF-8 mode
    and locale coercion off and no PYTHONIOENCODING. None when every one still gives
    UTF-8 (as on macOS, whose file-name encoding is always UTF-8 and stdout too)."""
    dropped = {"LANG", "LANGUAGE", "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONCOERCECLOCALE"}
    base = {k: v for k, v in env.items() if k not in dropped and not k.startswith("LC_")}
    probe = "import sys; print(sys.getfilesystemencoding(), sys.stdout.encoding)"
    for name in ("en_US.ISO-8859-1", "C"):
        child = {**base, "LANG": name, "LC_ALL": name, "PYTHONUTF8": "0"}
        child["PYTHONCOERCECLOCALE"] = "0"
        found = subprocess.run(
            [sys.executable, "-c", probe],
            env=child,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        names = found.stdout.split()
        if len(names) == 2 and any(codecs.lookup(n).name != "utf-8" for n in names):
            return child
    return None


def test_under_a_non_utf8_locale_the_cli_prints_and_runs_the_utf8_command(
    tmp_path: Path,
) -> None:
    checkout, env = _checkout(tmp_path)
    python, log = _fake_python(tmp_path)
    profile = _profile(tmp_path, python)
    child = _non_utf8_locale(env)
    if child is None:
        pytest.skip(
            "Every locale tried gives Python UTF-8 for file names and stdout on this "
            "machine, so there is no non-UTF-8 locale to run the CLI under."
        )
    argv = [os.fsencode(sys.executable), b"-m", b"coperceive", b"cluster", b"update"]
    argv += [b"--to", b"9.9.9", b"--checkout", os.fsencode(checkout)]
    argv += [b"--profile", os.fsencode(profile)]
    command = update_target([str(python), "-m", "coperceive"], str(checkout), "9.9.9").command
    printed = subprocess.run(
        argv, env=child, cwd=REPO, capture_output=True, timeout=120, check=False
    )
    assert printed.returncode == 0, printed.stderr.decode("utf-8", "replace")
    assert printed.stdout.split(b"\n")[3:5] == [b"Command:", command.encode()]
    assert not log.exists()
    ran = subprocess.run(
        [*argv, b"--run"], env=child, cwd=REPO, capture_output=True, timeout=120, check=False
    )
    assert ran.returncode == 0, ran.stderr.decode("utf-8", "replace")
    lines = ran.stdout.split(b"\n")
    assert lines[3:6] == [b"Command:", command.encode(), b"Running the command above."]
    assert lines[-2] == f"coperceive in {checkout} now reports 9.9.9.".encode()
    assert _git(env, "-C", str(checkout), "describe", "--exact-match", "--tags", "HEAD") == (
        "v9.9.9"
    )
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"-m pip install -e {checkout}",
        "-m coperceive --version",
    ]
