# SPDX-License-Identifier: Apache-2.0
"""``coperceive cluster update``: move a git checkout of coperceive to a release.

The desktop app offers the same update for a server's copy ("Update on the cluster…" in
the version warning) and builds the same two commands in Rust
(``src-tauri/src/cluster_update.rs``); ``tests/fixtures/cluster_update/vectors.json``
holds both sides to the same text.

1. The check only reads. The folder must be a git checkout whose work tree has no
   changed or untracked files, on a branch or exactly at a tag, with a remote called
   ``origin`` that has the release tag. ``git status`` runs with ``GIT_OPTIONAL_LOCKS=0``
   so that, with git 2.15 or later, it does not even refresh the index, and
   ``git ls-remote`` asks the remote without writing anything.
2. The update is the command the version warning shows: fetch the tags, check out the
   release tag, and reinstall the checkout editable with the profile's Python.

Nothing is stashed, reset or removed, nothing runs with ``sudo``, the profile is never
written, and the update runs only with ``--run``.

The command is UTF-8 text end to end, as the app's is, whatever the cluster's locale:
values from the command line and the file system are read as their own bytes decoded as
UTF-8 (:func:`os_text`), the lines are written to stdout and stderr as UTF-8 bytes, and
``sh`` gets the UTF-8 bytes of the same text, so the command printed is byte for byte the
command run.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import string
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol, TextIO, cast

from coperceive.errors import CoperceiveError

# The read-only check, the same text as the app's. Its two arguments are the checkout
# folder and the tag; it prints KEY=value lines (read by :func:`read_precheck`).
PRECHECK_SCRIPT = r"""sh -c '# coperceive-check:update
dir=$1
tag=$2
export GIT_OPTIONAL_LOCKS=0 GIT_TERMINAL_PROMPT=0
if [ -e "$dir/.git" ] && [ "$(git -C "$dir" rev-parse --is-inside-work-tree 2>/dev/null)" = true ]; then echo REPO=1; else echo REPO=0; exit 0; fi
printf "HEAD=%s\n" "$(git -C "$dir" rev-parse --verify -q HEAD 2>/dev/null)"
printf "BRANCH=%s\n" "$(git -C "$dir" symbolic-ref -q --short HEAD 2>/dev/null)"
printf "AT_TAG=%s\n" "$(git -C "$dir" describe --exact-match --tags HEAD 2>/dev/null)"
if changes=$(git -C "$dir" status --porcelain 2>/dev/null); then printf "CHANGED=%s\n" "$(printf "%s" "$changes" | grep -c .)"; else echo CHANGED=unknown; fi
if git -C "$dir" config --get remote.origin.url >/dev/null 2>&1; then echo ORIGIN=1; git -C "$dir" ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null 2>&1; printf "REMOTE_TAG=%s\n" "$?"; else echo ORIGIN=0; fi
exit 0'"""  # noqa: E501

# The same limits as the app: the check is one wall clock, the update at most 10 minutes.
PRECHECK_TIMEOUT_S = 45
UPDATE_TIMEOUT_S = 600
# After the update is stopped, how long git and pip get to end before they are killed.
STOP_GRACE_S = 10

_BARE = frozenset(string.ascii_letters + string.digits + "_-./:@%+=,")

# A PEP 440 version in the spellings the app's version check reads: epoch, release, pre,
# post, dev; a local segment is allowed and ignored.
_VERSION = re.compile(
    r"v?(?:(\d+)!)?(\d+(?:\.\d+)*)"
    r"(?:[-_.]?(alpha|beta|preview|pre|rc|a|b|c)[-_.]?(\d*))?"
    r"(?:-(\d+)|[-_.]?(post|rev|r)[-_.]?(\d*))?"
    r"(?:[-_.]?dev[-_.]?(\d*))?"
    r"(?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?"
)
_PRE = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "c": 2, "pre": 2, "preview": 2, "rc": 2}


class UpdateRefused(CoperceiveError):
    """The checkout or the profile is not one this command updates; nothing was run."""


def shell_quote(arg: str) -> str:
    """One argument for a POSIX shell, exactly as the app's ``ssh::shell_quote``.

    Bare when every character is an ASCII letter, a digit or one of ``_-./:@%+=,``;
    otherwise in single quotes, with each ``'`` written as ``'\\''``. (``shlex.quote``
    writes ``'"'"'`` instead, so its bytes differ from the app's.)
    """
    if not arg:
        return "''"
    if all(character in _BARE for character in arg):
        return arg
    return "'" + arg.replace("'", "'\\''") + "'"


def os_text(value: str, what: str, todo: str) -> str:
    """A value from the command line or the file system as the text the app would hold.

    Python decodes ``sys.argv``, ``sys.executable`` and file names with the locale's
    encoding: under an ISO-8859-1 locale the UTF-8 folder name ``venv ü`` arrives as
    ``venv Ã¼``. The value's own bytes (:func:`os.fsencode`) decoded as UTF-8 give the name
    back. Raises :class:`UpdateRefused`, naming ``what`` and saying ``todo``, when those
    bytes are not UTF-8.
    """
    raw = os.fsencode(value)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise UpdateRefused(
            f"{what} ({raw.decode('utf-8', 'replace')}) is not UTF-8 text, so nothing was "
            "checked or run. The update command is written in UTF-8, as the app writes it. "
            f"{todo}"
        ) from None


def _say(text: str, *, err: bool = False) -> None:
    """Write one line as UTF-8 bytes, not in the locale's encoding, so the command shown
    is byte for byte the command run."""
    stream: TextIO = sys.stderr if err else sys.stdout
    stream.flush()
    buffer: BinaryIO | None = getattr(stream, "buffer", None)
    if buffer is None:
        stream.write(text + "\n")
        stream.flush()
        return
    buffer.write((text + "\n").encode("utf-8"))
    buffer.flush()


def target_ref(version: str) -> str:
    """The release tag an update checks out: ``v<version>``."""
    return f"v{version.strip()}"


def release_version(text: str) -> str:
    """The ``--to`` value as the version to move to. Refused when it starts with ``v``:
    the release tag adds the ``v`` itself, so ``--to v0.2.0`` would look for ``vv0.2.0``
    and report it as not published. The app passes its own version, which never has one.
    """
    version = text.strip()
    if version[:1] in ("v", "V"):
        raise UpdateRefused(
            f"--to {version} starts with {version[0]}, but the release tag adds the v itself, "
            f"so nothing was checked or run. Give the version without it: --to {version[1:]}"
        )
    return version


def _version_key(text: str) -> tuple[object, ...] | None:
    match = _VERSION.fullmatch(text.strip().lower())
    if match is None:
        return None
    epoch, release, pre, pre_number, post_bare, post, post_number, dev = match.groups()
    parts = [int(part) for part in release.split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    pre_key = (_PRE[pre], int(pre_number or 0)) if pre else None
    if post_bare:
        post_key: int | None = int(post_bare)
    else:
        post_key = int(post_number or 0) if post else None
    dev_key = None if dev is None else int(dev or 0)
    return (int(epoch or 0), tuple(parts), pre_key, post_key, dev_key)


def same_release(found: str, wanted: str) -> bool:
    """Whether two version texts name the same release, as the app's version check
    compares them (PEP 440): ``0.2.0rc1`` is ``0.2.0-rc.1``, ``0.2`` is ``0.2.0``, and a
    local segment such as ``+abc`` is ignored. Text that is not a version is never the same.
    """
    key = _version_key(found)
    return key is not None and key == _version_key(wanted)


@dataclass(frozen=True)
class UpdateTarget:
    """What one update moves, and the exact command that moves it."""

    location: str
    tag: str
    command: str


def update_target(coperceive_command: Sequence[str], location: str, version: str) -> UpdateTarget:
    """The update of the checkout at ``location`` to release ``version``, run with the
    Python of ``coperceive_command`` (a profile's ``environment.coperceive_command``).

    Raises :class:`UpdateRefused` when the folder is not a full path, when the command
    is not ``<python> -m coperceive`` (the Python to install into is then unknown), or
    when that Python starts with ``-``.
    """
    argv = list(coperceive_command) or ["coperceive"]
    if not location.startswith("/"):
        raise UpdateRefused(
            f"The checkout folder {location} is not a full path, so it is not updated from "
            "here. Update that copy by hand."
        )
    if len(argv) < 3 or argv[1] != "-m":
        raise UpdateRefused(
            f"The profile starts coperceive with {argv[0]}, not with <python> -m coperceive, "
            "so it is not known which Python to install into. Run the update by hand in the "
            f"environment that provides {argv[0]}."
        )
    if argv[0].startswith("-"):
        raise UpdateRefused(
            f"The Python {argv[0]} starts with '-', so it is not run from here. Put the "
            "Python's full path first in the profile's coperceive command."
        )
    tag = target_ref(version)
    folder = shell_quote(location)
    command = (
        f"git -C {folder} fetch --tags origin && git -C {folder} checkout {shell_quote(tag)}"
        f" && {shell_quote(argv[0])} -m pip install -e {folder}"
    )
    return UpdateTarget(location=location, tag=tag, command=command)


def precheck_command(location: str, tag: str) -> str:
    """The read-only check of the checkout at ``location`` for ``tag``."""
    return f"{PRECHECK_SCRIPT} sh {shell_quote(location)} {shell_quote(tag)}"


@dataclass(frozen=True)
class Precheck:
    """What the check found. ``outcome`` is ``ready`` or the reason nothing may run,
    ``message`` says it in words (empty when ready), ``current`` names where the
    checkout is now (empty when that is not known)."""

    outcome: str
    message: str
    current: str


def _field(lines: Sequence[str], key: str) -> str | None:
    for line in lines:
        if line.startswith(key):
            return line[len(key) :].strip()
    return None


def read_precheck(stdout: str, location: str, tag: str) -> Precheck:
    """Read :func:`precheck_command`'s output; lines it does not print are ignored."""
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    folder = shell_quote(location)
    no_answer = (
        "The update check printed nothing Coperceive can read, so nothing was run. Check "
        "that sh and git run in a shell on the cluster, then try again."
    )
    repo = _field(lines, "REPO=")
    if repo is None:
        return Precheck("no_answer", no_answer, "")
    if repo != "1":
        return Precheck(
            "not_a_checkout",
            f"The folder {location} is not a git checkout, so it cannot be updated from here. "
            "Update that copy by hand.",
            "",
        )
    head = (_field(lines, "HEAD=") or "")[:7]
    branch = _field(lines, "BRANCH=") or ""
    at_tag = _field(lines, "AT_TAG=") or ""
    at = f" at {head}" if head else ""
    if branch:
        current = f"on branch {branch}{at}"
    elif at_tag:
        current = f"at tag {at_tag} ({head})" if head else f"at tag {at_tag}"
    else:
        current = f"at commit {head}" if head else ""
    changed = _field(lines, "CHANGED=")
    if changed is None:
        return Precheck("no_answer", no_answer, current)
    if not (changed.isascii() and changed.isdigit()):
        return Precheck(
            "status_unreadable",
            f"Git could not read the state of {location}, so nothing was run. Run git -C "
            f"{folder} status on the cluster to see why, then try again.",
            current,
        )
    if int(changed) > 0:
        files = "file" if int(changed) == 1 else "files"
        return Precheck(
            "changes",
            f"The checkout {location} has {int(changed)} changed or untracked {files}, so "
            "nothing was run. The update never stashes, resets or removes anything: commit, "
            f"move or remove the changes yourself (git -C {folder} status lists them), then "
            "try again.",
            current,
        )
    if not branch and not at_tag:
        return Precheck(
            "unknown_commit",
            f"The checkout {location} is at a commit with no branch or tag, so the update "
            "would leave that commit behind. Check out a branch or a release tag there, then "
            "try again.",
            current,
        )
    if _field(lines, "ORIGIN=") == "0":
        return Precheck(
            "no_origin",
            f"The checkout {location} has no remote called origin, so the release cannot be "
            "fetched. Add the project's repository as origin there, then try again.",
            current,
        )
    remote = _field(lines, "REMOTE_TAG=")
    if remote is None:
        return Precheck("no_answer", no_answer, current)
    if remote == "0":
        return Precheck("ready", "", current)
    if remote == "2":
        return Precheck(
            "tag_missing",
            f"Release {tag} is not published in the origin repository of {location} yet, so "
            "there is nothing to update to. Try again once it is published.",
            current,
        )
    return Precheck(
        "remote_unreachable",
        f"The cluster could not reach the origin repository of {location} to look for {tag}, "
        f"so nothing was run. Check that git -C {folder} ls-remote origin works on the "
        "cluster, then try again.",
        current,
    )


class _Commands(Protocol):
    """The one method of argparse's subcommand table that this module calls."""

    def add_parser(
        self, name: str, *, help: str | None = ..., description: str | None = ...
    ) -> argparse.ArgumentParser: ...


def add_parser(sub: _Commands) -> None:
    cluster = sub.add_parser(
        "cluster",
        help="Keep the cluster's copy of coperceive at the desktop app's release.",
        description="Keep the cluster's copy of coperceive at the desktop app's release.",
    )
    commands = cluster.add_subparsers(dest="cluster_command", required=True)
    update = commands.add_parser(
        "update",
        help=(
            "Check a git checkout of coperceive and print, or run, the command that moves it "
            "to a release."
        ),
        description=(
            "Run this on the cluster, in a shell on the machine that holds the checkout. "
            "It first checks the checkout without changing anything: it must be a git "
            "checkout with no changed or untracked files, on a branch or exactly at a tag, "
            "and its remote called origin must have the release tag v<VERSION>. Then it "
            "prints the exact command the desktop app's version warning shows: git fetch of "
            "the tags, git checkout of the tag, and pip install -e of the checkout with the "
            "profile's Python. Nothing runs without --run. The command never uses sudo, "
            "never stashes, resets or removes changes, and never writes the profile."
        ),
    )
    update.add_argument(
        "--to",
        required=True,
        metavar="VERSION",
        help="The release to move to: the desktop app's version, such as 0.2.0.",
    )
    update.add_argument(
        "--checkout",
        default=None,
        metavar="DIR",
        help=(
            "The git checkout to update. Default: the folder that holds the coperceive running "
            "this command."
        ),
    )
    update.add_argument(
        "--profile",
        default=None,
        metavar="FILE",
        help=(
            "Server profile JSON. Its environment.coperceive_command names the Python, as in "
            "the app. Default: the Python running this command."
        ),
    )
    update.add_argument(
        "--run",
        action="store_true",
        help="Run the printed command after the check passes. Without it nothing changes.",
    )
    update.set_defaults(func=_update)


def _coperceive_command(profile_path: str | None) -> tuple[str, ...]:
    if profile_path is None:
        python = os_text(
            sys.executable,
            "The path of the Python running this command",
            "Pass --profile with a profile whose coperceive command names a Python in a "
            "folder with a UTF-8 name.",
        )
        return (python, "-m", "coperceive")
    import json

    from coperceive.hpc.profile import ProfileError, ServerProfile

    shown = os.fsencode(profile_path).decode("utf-8", "replace")
    try:
        loaded: object = json.loads(Path(profile_path).read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ProfileError("the file is not a JSON object")
        data = cast(dict[str, object], loaded)
        inner = data.get("profile")
        if isinstance(inner, dict):
            data = cast(dict[str, object], inner)
        profile = ServerProfile.from_json(data)
    except (OSError, ValueError) as exc:
        raise UpdateRefused(
            f"Could not read the server profile {shown}: {exc}. Pass the profile's JSON "
            "file, or leave --profile out to use the Python running this command."
        ) from exc
    command = profile.environment.coperceive_command
    if not all(_is_utf8_text(part) for part in command):
        raise UpdateRefused(
            f"The coperceive command in the server profile {shown} holds a \\u escape that is "
            "not a character, so nothing was checked or run. Correct "
            "environment.coperceive_command in the profile."
        )
    return command


def _is_utf8_text(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _update(args: argparse.Namespace) -> None:
    try:
        version = release_version(
            os_text(args.to, "The --to value", "Give the version as plain text: --to 0.2.0.")
        )
        command = _coperceive_command(args.profile)
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        location = os_text(
            os.path.abspath(args.checkout) if args.checkout else here,
            "The checkout folder",
            "Give the folder a UTF-8 name (and the folders above it), or update that copy by hand.",
        )
        target = update_target(command, location, version)
    except UpdateRefused as exc:
        _say(str(exc), err=True)
        raise SystemExit(1) from None
    _say(f"Checkout: {target.location}")
    try:
        checked = subprocess.run(
            ["sh", "-c", precheck_command(target.location, target.tag).encode("utf-8")],
            capture_output=True,
            timeout=PRECHECK_TIMEOUT_S,
            check=False,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        _say(f"The update check could not finish ({exc}), so nothing was run.", err=True)
        raise SystemExit(1) from None
    precheck = read_precheck(checked, target.location, target.tag)
    if precheck.current:
        _say(f"Now: {precheck.current}")
    _say(f"Release: {target.tag}")
    _say("Command:")
    _say(target.command)
    if precheck.outcome != "ready":
        _say(precheck.message, err=True)
        raise SystemExit(1)
    if not args.run:
        _say("Nothing was run. Run this again with --run to run the command above.")
        return
    _say("Running the command above.")
    half = (
        f"{target.location} may be half-updated. Read the output above, fix the problem, then "
        "run the command above to finish."
    )
    try:
        returncode = run_in_own_group(target.command, UPDATE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        stopped = f"The update ran longer than {UPDATE_TIMEOUT_S} s, so it was stopped."
        _say(f"{stopped} {half}", err=True)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        _say(f"Stopped. {half}", err=True)
        raise SystemExit(130) from None
    if returncode != 0:
        failed = f"The update command failed (exit status {returncode})."
        _say(f"{failed} {half}", err=True)
        raise SystemExit(1)
    _report_version(command, target)


def run_in_own_group(command: str, timeout: float) -> int:
    """Run ``command`` with ``sh`` in a process group of its own; return its exit status.

    ``sh`` gets the UTF-8 bytes of ``command``, the bytes :func:`_say` prints. On the time
    limit or Ctrl+C the whole group is stopped, so git or pip started by the shell stop
    with it, and then the exception goes on. Ctrl+C reaches only this process: the group
    is not the terminal's.
    """
    process = subprocess.Popen(["sh", "-c", command.encode("utf-8")], start_new_session=True)
    try:
        return process.wait(timeout=timeout)
    except BaseException:
        _stop_group(process)
        raise


def _stop_group(process: subprocess.Popen[bytes]) -> None:
    """SIGTERM to the process group, then SIGKILL if its shell is still there after
    :data:`STOP_GRACE_S`."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            continue
        return


def _report_version(command: Sequence[str], target: UpdateTarget) -> None:
    """Ask the updated copy its version, as the app's re-check does."""
    wanted = target.tag.removeprefix("v")
    try:
        printed = subprocess.run(
            [*(part.encode("utf-8") for part in command), b"--version"],
            capture_output=True,
            timeout=120,
            check=False,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        printed = ""
    found = printed.strip().removeprefix("coperceive ").strip()
    if same_release(found, wanted):
        _say(f"coperceive in {target.location} now reports {found}.")
        return
    shown = found or "no version"
    _say(
        f"The update finished, but coperceive now reports {shown}, not {wanted}. Run "
        f"{shell_quote(command[0])} -m coperceive --version to check it.",
        err=True,
    )
    raise SystemExit(1)
