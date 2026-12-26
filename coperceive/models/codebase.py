# SPDX-License-Identifier: Apache-2.0
"""A model codebase registered by git address and full commit, and the command that clones it.

A registration says where a model's code comes from: an https address on a known forge,
the full commit, the top-level Python package to import and, optionally, the interpreter
to run it with. Registering and cloning run no code from the repository; running a model
from the clone later does, under the user's own account.

The clone command is built from validated tokens only: a fixed script plus four
positional values, quoted with the rule of the desktop app's SSH layer. The app builds the
same text in ``src-tauri/src/model_code.rs``; ``tests/fixtures/model_code/vectors.json``
holds both to it, and to the same refusal messages. A checked clone gets the registered
interpreter recorded beside it (``<clone folder>.python``), so a run from that folder can
take it from there.

The build command builds a clone's compiled extensions without writing into the clone: it
checks the clone, copies its files into ``<clone folder>.build/src``, runs the repository's
setup script there with ``build_ext --inplace`` and checks the clone again. Building runs
the repository's setup script, so it runs that repository's code under the user's account.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from coperceive.repro.experiment import Repository

# The forges a repository can be registered on: host -> the short name the capsule stores
# (the capsule never holds a host name). The clone address is rebuilt from this table.
FORGES: Mapping[str, str] = {"github.com": "github"}
WORK_FOLDER = "coperceive-models"
CLONE_SECONDS = 600
MAX_URL = 300

_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,99}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_PACKAGE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
# Unicode's White_Space characters outside the control range (a fixed list, so that the app
# and the CLI refuse the same text whatever Unicode version each runtime knows).
_WHITE_SPACE = frozenset(
    "\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)
# '!' too: the interpreter is a value of the clone and build commands, which a csh login
# shell would expand even inside single quotes.
_PYTHON_FORBIDDEN = frozenset('$`"\\!')
_ROOT_FORBIDDEN = frozenset("$`\"\\'#!")
_QUOTE_SAFE = frozenset("_-./:@%+=,")

# One line of POSIX sh with no single quote and no '!' (a csh login shell would expand it
# even inside single quotes). $1 is the clone folder, $2 the address, $3 the commit, $4 the
# registered interpreter (empty for the plugin manifest's own), which a checked clone gets
# recorded beside it in <clone folder>.python. git sees none of the user's git configuration or
# askpass program and none of the variables that pick another repository; files are created
# writable by the user only, and each is at most 4194304 blocks of 512 bytes (2 GiB).
CLONE_SCRIPT = (
    "set -eu; umask 022; t=$1; u=$2; c=$3; p=$4; "
    "unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY "
    "GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_COMMON_DIR GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT; "
    "export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS= GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null "
    "GIT_LFS_SKIP_SMUDGE=1; ulimit -f 4194304 2>/dev/null || :; "
    "set -- git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c core.askPass= "
    "-c credential.helper= -c http.extraHeader= -c protocol.allow=never "
    "-c protocol.https.allow=always -c submodule.recurse=false "
    "-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60; "
    'if command -v timeout >/dev/null 2>&1; then set -- timeout 600 "$@"; fi; '
    'if [ -e "$t" ] || [ -L "$t" ]; then '
    '[ -d "$t/.git" ] || { echo "coperceive: $t exists and is not a git clone. Move it away, '
    'then run this command again." >&2; exit 3; }; '
    'echo "coperceive: checking the clone that is already in $t"; '
    'else mkdir -p -- "${t%/*}"; '
    '"$@" clone --quiet --no-checkout --no-recurse-submodules --filter=blob:none -- "$u" "$t" '
    '|| { echo "coperceive: cloning $u failed, took longer than 600 seconds or reached the file '
    "size limit (see the message above). Nothing was run; check the address and the network of "
    'this machine, then run this command again." >&2; exit 7; }; '
    '"$@" -C "$t" checkout --quiet --detach "$c" || { echo "coperceive: commit $c could not be '
    "checked out from $u (it is not in the repository, or downloading or writing its files "
    "failed). Nothing was run; remove the folder $t, check the commit and the network, then run "
    'this command again." >&2; exit 4; }; fi; '
    'i=$(id -u); w=$(find "${t%/*/*/*/*}" "${t%/*/*/*}" "${t%/*/*}" "${t%/*}" -prune '
    '-type l -print -o -perm -020 -print -o -perm -002 -print -o -user "$i" -o -print && '
    'find -H "$t" -type l -user "$i" -o -perm -020 -print -o -perm -002 -print -o -user "$i" '
    "-o -print) || w=unreadable; "
    '[ -z "$w" ] || { echo "coperceive: $t, or a folder above it up to coperceive-models, can be '
    "changed by another account (writable by the group or by others, or owned by another "
    "account), or a folder above it is a symbolic link. Nothing in it was run; remove that "
    "folder, make the folders above it real folders (not symbolic links) writable by you only "
    '(chmod go-w), then run this command again." >&2; exit 8; }; '
    'h=$("$@" -C "$t" rev-parse --verify HEAD) || h=unknown; '
    '[ "$h" = "$c" ] || { echo "coperceive: $t is at commit $h, not at the registered commit '
    '$c. Remove that folder and run this command again; nothing in it was run." >&2; exit 5; }; '
    's=$("$@" -C "$t" status --porcelain --untracked-files=all --ignored) || s=unreadable; '
    '[ -z "$s" ] || { echo "coperceive: $t has changed, added, deleted or ignored files, so it '
    "is not exactly the registered commit. Remove that folder and run this command again; "
    'nothing in it was run." >&2; exit 6; }; '
    'echo "$p" > "$t.python" || { echo "coperceive: the interpreter could not be recorded in '
    "$t.python. Make that path a file you can write, then run this command again; nothing in "
    'the clone was run." >&2; exit 9; }; '
    'echo "coperceive: $t is at commit $c with no changes."'
)

MESSAGES: Mapping[str, str] = {
    "url_empty": "No repository address was given. Give the repository's https address, for "
    "example https://github.com/<owner>/<repository>.",
    "url_long": "The repository address is longer than 300 characters. Give the repository's "
    "https address, for example https://github.com/<owner>/<repository>.",
    "url_space": "The repository address contains a space, a line break or another control "
    "character. Type the address without them.",
    "url_ascii": "The repository address contains a character outside ASCII. Type the address "
    "with plain ASCII characters, as the forge shows it.",
    "url_option": "The repository address starts with '-', which git would read as an option. "
    "Give the repository's https address, for example https://github.com/<owner>/<repository>.",
    "url_scheme": "Only https addresses can be registered, for example "
    "https://github.com/<owner>/<repository>. SSH, git, http, file and ext:: addresses are "
    "refused: cloning must not ask for a key, run a command or use a connection without "
    "encryption.",
    "url_credentials": "The repository address has an '@' before the host, which is how a user "
    "name or a token is put into an address. Remove it: only public repositories can be "
    "registered, and no credential is ever stored.",
    "url_port": "The repository address names a port. Give the address without one, for "
    "example https://github.com/<owner>/<repository>.",
    "url_host": "Only repositories on github.com can be registered in this version. Give the "
    "github.com address of the repository, or of a mirror of it there.",
    "url_path": "The repository address must have the form "
    "https://github.com/<owner>/<repository>, optionally ending in .git, with nothing after the "
    "repository name (no branch, folder, query or fragment).",
    "url_name": "The owner and the repository name may hold only ASCII letters, digits, '_' and "
    "'-', start with a letter or a digit (the repository name may also start with '_') and be at "
    "most 100 characters long. A name with a dot cannot be recorded in an experiment, so such a "
    "repository cannot be registered.",
    "commit": "The commit must be the full 40-character commit id in lowercase hexadecimal, as "
    "git rev-parse HEAD prints it. A branch, a tag or a short id is refused, because it can "
    "point to another commit later.",
    "package": "The package must be the top-level Python package to import from the "
    "repository, for example opencood: ASCII letters, digits and '_', not starting with a "
    "digit, at most 100 characters, without a dot.",
    "python": "The interpreter must be a full path on the cluster that starts with '/' and has "
    "no space, line break, control character, '$', backtick, double quote, backslash or '!'. "
    "Leave it empty to use the plugin's own interpreter.",
    "results_root": "The results folder must be a full path on the cluster that starts with "
    "'/', with no '..' segment and no space, control character, quote, '!', '#', '$', backtick "
    "or backslash. The clone goes into its coperceive-models folder.",
    "target": "The clone folder would not be inside the results folder's coperceive-models "
    "folder, so no command was built. Register the repository again.",
}


BUILD_SCRIPT = (
    "set -eu; umask 022; t=$1; b=$2; c=$3; p=$4; f=$5; "
    "unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY "
    "GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_COMMON_DIR GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT; "
    "export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS= GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null "
    "GIT_LFS_SKIP_SMUDGE=1 GIT_OPTIONAL_LOCKS=0; ulimit -f 4194304 2>/dev/null || :; "
    "set -- git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c core.askPass= "
    "-c credential.helper= -c http.extraHeader= -c protocol.allow=never "
    "-c protocol.https.allow=always -c submodule.recurse=false "
    "-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60; "
    'if command -v timeout >/dev/null 2>&1; then set -- timeout 600 "$@"; fi; '
    'n() { echo "coperceive: $t is not a clone made by coperceive model clone ($ph). Clone the '
    "codebase with coperceive model clone --run, then run this command again; nothing was "
    'built." >&2; exit 3; }; k() { if [ -L "$t/.git" ]; then n; fi; [ -d "$t/.git" ] || n; '
    "i=$(id -u); "
    'w=$(find "${t%/*/*/*/*}" "${t%/*/*/*}" "${t%/*/*}" "${t%/*}" -prune -type l -print -o '
    '-perm -020 -print -o -perm -002 -print -o -user "$i" -o -print && find -H "$t" -type l '
    '-user "$i" -o -perm -020 -print -o -perm -002 -print -o -user "$i" -o -print) || '
    'w=unreadable; [ -z "$w" ] || { echo "coperceive: $t, or a folder above it up to '
    "coperceive-models, can be changed by another account, or a folder above it is a symbolic "
    "link ($ph). Do not use the folder $b; remove it if it exists, make the folders real "
    'folders writable by you only (chmod go-w), then run this command again." >&2; exit 8; }; '
    'h=$("$@" -C "$t" rev-parse --verify HEAD) || h=unknown; [ "$h" = "$c" ] || { echo '
    '"coperceive: $t is at commit $h, not at commit $c ($ph). Remove that folder and the '
    "folder $b if it exists, run coperceive model clone --run again, then run this command "
    'again." >&2; exit 5; }; s=$("$@" -C "$t" status --porcelain --untracked-files=all '
    '--ignored) || s=unreadable; [ -z "$s" ] || { echo "coperceive: $t has changed, added, '
    "deleted or ignored files ($ph), so it is not exactly commit $c. Remove that folder and "
    "the folder $b if it exists, run coperceive model clone --run again, then run this command "
    'again." >&2; exit 6; }; }; ph="before the build"; k "$@"; '
    'q() { echo "coperceive: the clone $t has no setup script $f. Give the path of the setup '
    "script of the repository, inside the clone, with --setup, then run this command again; "
    'nothing was built." >&2; exit 10; }; if [ -L "$t/$f" ]; then q; fi; [ -f "$t/$f" ] || q; '
    'if [ -e "$b" ] || [ -L "$b" ]; then echo "coperceive: $b exists already. Remove it to '
    'build again, then run this command again; nothing was built." >&2; exit 13; fi; '
    'mkdir -- "$b"; "$p" -I -B -c "import shutil, sys; shutil.copytree(sys.argv[1], '
    'sys.argv[2], symlinks=True, ignore=shutil.ignore_patterns(sys.argv[3]))" "$t" "$b/src" '
    '.git || { ph="after the failed copy"; k "$@"; echo "coperceive: copying the clone into '
    "$b/src with $p failed (see the message above). Remove $b, check the interpreter, then "
    'run this command again; $t is still exactly commit $c." >&2; exit 11; }; '
    '(cd "$b/src" || exit 1; PYTHONDONTWRITEBYTECODE=1 "$p" "$f" build_ext --inplace) || { '
    'ph="after the failed build"; k "$@"; echo "coperceive: the build in $b/src failed (see '
    "the messages above). Remove $b, install what the build needs into the environment of "
    '$p, then run this command again; $t is still exactly commit $c." >&2; exit 11; }; '
    'ph="after the build"; k "$@"; '
    'm=$(find "$b/src" -type f -name "*.so" -print -o -type f -name "*.pyd" -print) || m=; '
    '[ -n "$m" ] || { echo "coperceive: the build made no compiled module (no .so or .pyd file '
    'in $b/src). Check --setup and remove $b before you build again." >&2; exit 12; }; '
    'echo "coperceive: compiled modules built in $b/src:"; echo "$m"; '
    'echo "coperceive: $t is still exactly commit $c."'
)
RECORD_SUFFIX = ".python"
BUILD_SUFFIX = ".build"
MAX_SETUP = 200
_SETUP = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*\.py")

# Refusals of the build step and of the interpreter record (the CLI's own for now).
BUILD_MESSAGES: Mapping[str, str] = {
    "clone_folder": "The code folder must be the clone folder that coperceive model clone "
    "printed: a full path ending in coperceive-models/<host>/<owner>/<repository>/<40-character "
    "commit>, written without '.' or '..' segments, a double '/' or a final '/'.",
    "setup": "The setup script must be a path inside the clone, relative to its top folder, "
    "for example <package>/utils/setup.py: segments of ASCII letters, digits, '_', '.' and "
    "'-' that do not start with '.' or '-', separated by '/', ending in .py, at most 200 "
    "characters.",
    "build_python": "No interpreter to build with: give --python with the full path of the "
    "interpreter the model runs with, or register it with coperceive model clone --python.",
    "record": "The interpreter recorded beside the clone cannot be used: {why}. Run coperceive "
    "model clone --run again with --python (or without it, for the plugin manifest's own "
    "interpreter), or give the interpreter with --plugin-python.",
}


class CodeError(ValueError):
    """A registration or a clone folder is refused. The message says what to change."""


def _refuse(key: str) -> CodeError:
    return CodeError(MESSAGES[key])


@dataclass(frozen=True)
class CodeRegistration:
    """A codebase to clone and import: where it is, the pinned commit, what to import."""

    forge: str
    host: str
    owner: str
    name: str
    commit: str
    package: str
    python: str | None

    @property
    def clone_url(self) -> str:
        """The address git is given, rebuilt from the checked parts (never the typed text)."""
        return f"https://{self.host}/{self.owner}/{self.name}.git"

    def repository(self) -> Repository:
        """What an experiment records (``experiment.model.code``): no address, no path."""
        return Repository(self.forge, self.owner, self.name, self.commit, self.package)


class ClonePlan(NamedTuple):
    registration: CodeRegistration
    target: str
    command: str


def register(url: str, commit: str, package: str, python: str | None = None) -> CodeRegistration:
    """A checked registration. ``python`` empty or ``None`` means the plugin's own interpreter."""
    forge, host, owner, name = _address(url)
    if _COMMIT.fullmatch(commit) is None:
        raise _refuse("commit")
    if _PACKAGE.fullmatch(package) is None:
        raise _refuse("package")
    return CodeRegistration(forge, host, owner, name, commit, package, _interpreter(python))


def from_repository(code: Repository, python: str | None = None) -> CodeRegistration:
    """The registration an experiment's ``model.code`` stands for, checked again."""
    hosts = [host for host, forge in FORGES.items() if forge == code.forge]
    if not hosts:
        raise _refuse("url_host")
    if code.package is None:
        raise _refuse("package")
    url = f"https://{hosts[0]}/{code.owner}/{code.name}"
    return register(url, code.commit, code.package, python)


def work_area(results_root: str) -> str:
    """``<results_root>/coperceive-models``, after the same checks the app applies."""
    if (
        not results_root.startswith("/")
        or any(_unsafe(ch) or ch in _ROOT_FORBIDDEN for ch in results_root)
        or ".." in results_root.split("/")
    ):
        raise _refuse("results_root")
    parts = [part for part in results_root.split("/") if part not in ("", ".")]
    return "/" + "/".join([*parts, WORK_FOLDER])


def clone_target(registration: CodeRegistration, results_root: str) -> str:
    """The clone folder: only the host, owner, name and commit, under the work area."""
    parts = (registration.host, registration.owner, registration.name, registration.commit)
    return _inside(work_area(results_root), parts)


def plan_clone(
    url: str, commit: str, package: str, python: str | None, results_root: str
) -> ClonePlan:
    """Check everything, then build the command. Nothing runs."""
    registration = register(url, commit, package, python)
    target = clone_target(registration, results_root)
    argv = (
        "sh",
        "-c",
        CLONE_SCRIPT,
        "sh",
        target,
        registration.clone_url,
        registration.commit,
        registration.python or "",
    )
    return ClonePlan(registration, target, " ".join(shell_quote(arg) for arg in argv))


class BuildPlan(NamedTuple):
    folder: str  # the clone folder
    build: str  # <clone folder>.build; the build runs in its src folder
    python: str
    setup: str
    command: str


def clone_folder(folder: str) -> tuple[str, str, str, str]:
    """``(host, owner, name, commit)`` of a clone folder that ``plan_clone`` would build."""
    parts = folder.split("/")
    if (
        len(parts) < 6
        or parts[-5] != WORK_FOLDER
        or parts[-4] not in FORGES
        or _OWNER.fullmatch(parts[-3]) is None
        or _NAME.fullmatch(parts[-2]) is None
        or _COMMIT.fullmatch(parts[-1]) is None
    ):
        raise CodeError(BUILD_MESSAGES["clone_folder"])
    try:
        work = work_area("/".join(parts[:-5]) or "/")
    except CodeError:
        raise CodeError(BUILD_MESSAGES["clone_folder"]) from None
    if folder != "/".join([work, *parts[-4:]]):
        raise CodeError(BUILD_MESSAGES["clone_folder"])
    host, owner, name, commit = parts[-4:]
    return host, owner, name, commit


def registered_python(folder: str, *, uid: int | None = None) -> str | None:
    """The interpreter the clone command recorded beside ``folder``; ``None`` for none.

    ``None`` too when there is no record (a clone made before records existed). A record that
    another account could have written is refused, because the interpreter it names would run
    the worker: the record and the four folders from ``coperceive-models`` down to the one
    that holds the clone must be yours, writable by you only and not symbolic links.
    """
    clone_folder(folder)
    record = folder + RECORD_SUFFIX
    try:
        info = os.lstat(record)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _record(f"{record} cannot be read ({exc.strerror or exc})") from None
    me = os.getuid() if uid is None else uid
    parts = folder.split("/")
    for path in ["/".join(parts[:-depth]) for depth in (4, 3, 2, 1)]:
        try:
            above = os.lstat(path)
        except OSError as exc:
            raise _record(f"{path} cannot be read ({exc.strerror or exc})") from None
        if not stat.S_ISDIR(above.st_mode):
            raise _record(f"{path} is not a folder (or is a symbolic link)")
        _yours(path, above, me)
    if not stat.S_ISREG(info.st_mode):
        raise _record(f"{record} is not a plain file")
    _yours(record, info, me)
    with open(record, "rb") as handle:
        raw = handle.read(4097)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _record(f"{record} is not UTF-8 text") from None
    if len(raw) > 4096 or not text.endswith("\n") or "\n" in text[:-1]:
        raise _record(f"{record} is not one line")
    try:
        return _interpreter(text[:-1])
    except CodeError:
        raise _record(f"{record} does not hold a full interpreter path") from None


def plan_build(folder: str, setup: str, python: str | None) -> BuildPlan:
    """Check everything, then build the build command. Nothing runs or is read but the record.

    ``python`` empty or ``None`` takes the interpreter recorded beside the clone.
    """
    commit = clone_folder(folder)[3]
    if len(setup) > MAX_SETUP or _SETUP.fullmatch(setup) is None:
        raise CodeError(BUILD_MESSAGES["setup"])
    interpreter = _interpreter(python) or registered_python(folder)
    if interpreter is None:
        raise CodeError(BUILD_MESSAGES["build_python"])
    build = folder + BUILD_SUFFIX
    argv = ("sh", "-c", BUILD_SCRIPT, "sh", folder, build, commit, interpreter, setup)
    command = " ".join(shell_quote(arg) for arg in argv)
    return BuildPlan(folder, build, interpreter, setup, command)


def _record(why: str) -> CodeError:
    return CodeError(BUILD_MESSAGES["record"].format(why=why))


def _yours(path: str, info: os.stat_result, me: int) -> None:
    if info.st_uid != me:
        raise _record(f"{path} is owned by another account")
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise _record(f"{path} is writable by the group or by others")


def shell_quote(arg: str) -> str:
    """One word for a POSIX shell, byte for byte as the app's ``shell_quote`` writes it."""
    if not arg:
        return "''"
    if all(ch.isascii() and (ch.isalnum() or ch in _QUOTE_SAFE) for ch in arg):
        return arg
    return "'" + arg.replace("'", "'\\''") + "'"


def _address(url: str) -> tuple[str, str, str, str]:
    if not url:
        raise _refuse("url_empty")
    if len(url) > MAX_URL:
        raise _refuse("url_long")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in url):
        raise _refuse("url_space")
    if not url.isascii():
        raise _refuse("url_ascii")
    if url.startswith("-"):
        raise _refuse("url_option")
    if url[:8].lower() != "https://":
        raise _refuse("url_scheme")
    authority, _, path = url[8:].partition("/")
    if "@" in authority:
        raise _refuse("url_credentials")
    if ":" in authority:
        raise _refuse("url_port")
    host = authority.lower()
    forge = FORGES.get(host)
    if forge is None:
        raise _refuse("url_host")
    path = path.removesuffix("/").removesuffix(".git")
    parts = path.split("/")
    if len(parts) != 2 or "?" in path or "#" in path:
        raise _refuse("url_path")
    owner, name = parts
    if _OWNER.fullmatch(owner) is None or _NAME.fullmatch(name) is None:
        raise _refuse("url_name")
    return forge, host, owner, name


def _interpreter(python: str | None) -> str | None:
    if not python:
        return None
    if not python.startswith("/") or any(_unsafe(ch) or ch in _PYTHON_FORBIDDEN for ch in python):
        raise _refuse("python")
    return python


def _unsafe(ch: str) -> bool:
    """A control character (C0, DEL, C1) or a white-space character."""
    code = ord(ch)
    return code < 0x20 or 0x7F <= code <= 0x9F or ch in _WHITE_SPACE


def _inside(work: str, parts: Sequence[str]) -> str:
    """``work`` joined with ``parts``, refused unless every part is one plain segment."""
    if any(part in ("", ".", "..") or "/" in part for part in parts):
        raise _refuse("target")
    target = "/".join((work, *parts))
    if not target.startswith(work + "/"):
        raise _refuse("target")
    return target


__all__ = [
    "BUILD_MESSAGES",
    "BUILD_SCRIPT",
    "BUILD_SUFFIX",
    "CLONE_SCRIPT",
    "FORGES",
    "MESSAGES",
    "RECORD_SUFFIX",
    "BuildPlan",
    "ClonePlan",
    "CodeError",
    "CodeRegistration",
    "clone_folder",
    "clone_target",
    "from_repository",
    "plan_build",
    "plan_clone",
    "register",
    "registered_python",
    "shell_quote",
    "work_area",
]
