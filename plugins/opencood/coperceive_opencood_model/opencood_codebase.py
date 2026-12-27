# SPDX-License-Identifier: Apache-2.0
"""Run a model from a codebase that ``coperceive model clone`` cloned: check it, then import.

Two options of the plugin name the code. ``code_package`` is the top-level package with
OpenCOOD's layout to import (``opencood`` when empty, for example ``v2xvit``). ``code_dir``
is a clone folder that ``coperceive model clone`` made and printed,
``<results>/coperceive-models/<host>/<owner>/<repository>/<commit>``; when it is empty, the
package comes from the plugin's environment, as before.

With a code folder, ``prepare`` runs just before anything is imported from it. It repeats the
clone command's own check (stricter about ``.git``), so a folder that was changed or swapped
after the clone is refused:

1. ``coperceive-models`` and the three folders below it down to the clone folder are real
   folders (not symbolic links), owned by this account and not writable by the group or by
   others;
2. the clone folder (followed when it is a symbolic link) and everything in it are owned by
   this account and not writable by the group or by others; a symbolic link inside it is
   judged by its owner only and never followed;
3. ``.git`` in the clone folder is a real folder (not a file that points to a git folder
   elsewhere, not a symbolic link), so git never checks another repository;
4. ``git rev-parse --verify HEAD`` is the commit the folder is named after, and
   ``git status --porcelain --untracked-files=all --ignored`` is empty: nothing changed,
   deleted, added or ignored.

git runs with the clone command's switches: no hooks, no file-system monitor, no askpass or
credential helper, no configuration file of the system or the user, https as the only
transport, and no optional lock (so the check writes nothing, not even git's index). It
also never looks for a repository above the clone folder; git's list of folders to stop at
cannot name a folder with ':' in its path, so a clone in such a folder is refused before any
git call.

Then the folder goes on the import path right after the plugin's own folder (the plugin's
modules still win; the clone wins over the environment), bytecode writing is switched off (a
``__pycache__`` in the clone would make the next check refuse it), the package is imported and
it is refused unless its files are inside the folder. After the model is built,
``check_modules`` refuses any module of the package that was loaded from elsewhere.

With ``code_build`` the compiled extension modules of the package come from the build folder
that ``coperceive model build`` made beside the clone, ``<code_dir>.build/src``: that folder
and everything in it are checked like the clone (yours, writable by you only), and an import
finder placed after every other one serves a module of the package from there only when it
is a compiled extension the clone itself does not provide. Nothing is ever built here. A
clone that holds build products itself is refused by the check, naming them.

``checked_commit`` runs the check without importing anything, for ``hello``: the commit it
returns is the one every later import comes from, because each import checks again first.

Importing the package runs that repository's code under the user's account, by design.
Standard library only, and Python 3.7, like the rest of the plugin.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import os
import re
import stat
import subprocess
import sys
from typing import Any, Callable, NamedTuple, Sequence

DEFAULT_PACKAGE = "opencood"
WORK_FOLDER = "coperceive-models"
# The forges ``coperceive model clone`` accepts (its own table), as the host folder it writes.
FORGE_HOSTS = ("github.com",)
GIT_SECONDS = 300
BUILD_SUFFIX = ".build"  # coperceive model build builds in <code_dir>.build/src
# Files a build writes next to its sources, as git status names them when untracked or ignored.
_BUILD_PRODUCTS = (".so", ".pyd", ".o", ".c", ".cpp")

_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,99}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_PACKAGE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")

# The switches of the clone command, on every git call of the check.
GIT_SWITCHES = (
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
)
GIT_UNSET = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
)
GIT_SET = (
    ("GIT_TERMINAL_PROMPT", "0"),
    ("GIT_ASKPASS", ""),
    ("GIT_CONFIG_NOSYSTEM", "1"),
    ("GIT_CONFIG_GLOBAL", "/dev/null"),
    ("GIT_LFS_SKIP_SMUDGE", "1"),
    ("GIT_OPTIONAL_LOCKS", "0"),
)

_CLONE_AGAIN = (
    "Remove that folder and run coperceive model clone --run again, then start the run again; "
    "nothing from the folder was imported."
)


class CodebaseError(ValueError):
    """The code options are refused, or the code folder failed its check. Says what to do."""


class Code(NamedTuple):
    """What a run imports: the package and, with a code folder, the clone it must come from."""

    package: str
    folder: str  # "" when the package comes from the plugin's environment
    host: str
    owner: str
    name: str
    commit: str
    build: bool = False  # compiled extension modules from <folder>.build/src


def from_options(code_dir: str, code_package: str, code_build: bool = False) -> Code:
    """The checked code options. Nothing is read or imported."""
    if code_build and not code_dir:
        raise CodebaseError(
            "--option code_build=true needs --option code_dir: the compiled modules come from "
            "the build folder beside a clone. Give the clone folder too, or leave code_build "
            "out."
        )
    package = code_package or DEFAULT_PACKAGE
    if _PACKAGE.fullmatch(package) is None:
        raise CodebaseError(
            "--option code_package must be the name of a top-level Python package, for "
            "example v2xvit: ASCII letters, digits and '_', not starting with a digit, at most "
            "100 characters and without a dot. Leave it empty for opencood."
        )
    if not code_dir:
        return Code(package, "", "", "", "", "")
    shape = (
        "--option code_dir must be the clone folder that coperceive model clone printed: a "
        "full path ending in coperceive-models/<host>/<owner>/<repository>/<40-character "
        "commit>, written without '.' or '..' segments, a double '/' or a final '/'. Clone the "
        "codebase with coperceive model clone --run and pass the folder it prints."
    )
    if not code_dir.startswith("/") or "//" in code_dir or os.path.normpath(code_dir) != code_dir:
        raise CodebaseError(shape)
    parts = code_dir.split("/")
    if len(parts) < 6 or parts[-5] != WORK_FOLDER:
        raise CodebaseError(shape)
    host, owner, name, commit = parts[-4:]
    if (
        host not in FORGE_HOSTS
        or _OWNER.fullmatch(owner) is None
        or _NAME.fullmatch(name) is None
        or _COMMIT.fullmatch(commit) is None
    ):
        raise CodebaseError(shape)
    return Code(package, code_dir, host, owner, name, commit, bool(code_build))


def build_sources(code: Code) -> str:
    """The folder the build ran in, where the compiled modules are: ``<folder>.build/src``."""
    return code.folder + BUILD_SUFFIX + "/src"


def checked_commit(
    code: Code, *, uid: int | None = None, run: Callable[..., Any] = subprocess.run
) -> str:
    """The clone check without any import; the commit the folder is at (its name)."""
    check_clone(code, uid=uid, run=run)
    return code.commit


def prepare(
    code: Code,
    plugin_dir: str,
    *,
    uid: int | None = None,
    run: Callable[..., Any] = subprocess.run,
) -> str:
    """Check the code folder, then import the package from it; the package's location.

    Raises :class:`CodebaseError` when the folder fails the check (before anything from it is
    on the import path) or the package does not come from the folder.
    """
    check_clone(code, uid=uid, run=run)
    if code.build:
        check_build(code, uid=uid)
    sys.dont_write_bytecode = True  # a __pycache__ in the clone would fail the next check
    put_on_path(code.folder, plugin_dir)
    if code.build:
        use_built_modules(code)
    try:
        module = importlib.import_module(code.package)
    except Exception as exc:  # noqa: BLE001 - the repository's own import error, reported
        raise CodebaseError(
            f"cannot import {code.package} from the code folder {code.folder}: "
            f"{type(exc).__name__}: {exc}. Check --option code_package (the folder must hold "
            f"{code.package}/__init__.py at its top level) and that this environment has the "
            "packages the repository needs."
        ) from None
    return _location(module, code)


def check_clone(
    code: Code, *, uid: int | None = None, run: Callable[..., Any] = subprocess.run
) -> None:
    """The clone command's check of ``code.folder``, repeated. Raises :class:`CodebaseError`."""
    me = os.getuid() if uid is None else uid
    folder = code.folder
    above = [folder]
    for _ in range(4):
        above.append(os.path.dirname(above[-1]))
    for path in reversed(above[1:]):  # coperceive-models, <host>, <owner>, <repository>
        try:
            info = os.lstat(path)
        except OSError as exc:
            raise CodebaseError(_missing(code, path, exc)) from None
        if stat.S_ISLNK(info.st_mode):
            raise CodebaseError(_changeable(code, path, "is a symbolic link"))
        if not stat.S_ISDIR(info.st_mode):
            raise CodebaseError(_changeable(code, path, "is not a folder"))
        _owned_by_me_only(code, path, info, me)
    try:
        info = os.stat(folder)  # followed, as git and the clone command follow it
    except OSError as exc:
        raise CodebaseError(_missing(code, folder, exc)) from None
    if not stat.S_ISDIR(info.st_mode):
        raise CodebaseError(_changeable(code, folder, "is not a folder"))
    _owned_by_me_only(code, folder, info, me)
    _git_ceiling(code)  # refused here, before the walk and before any git call
    _git_folder(code)
    _check_tree(code, me, code.folder)
    head = _git(code, run, "rev-parse", "--verify", "HEAD").strip()
    if head != code.commit:
        raise CodebaseError(
            f"the code folder {code.folder} is at commit {head or 'unknown'}, not at the "
            f"commit {code.commit} it is named after. {_CLONE_AGAIN}"
        )
    status = _git(code, run, "status", "--porcelain", "--untracked-files=all", "--ignored")
    if status.strip():
        first = status.strip().splitlines()[0]
        built = [
            line[3:]
            for line in status.splitlines()
            if line[:3] in ("?? ", "!! ")
            and (line[3:].rstrip("/").endswith(_BUILD_PRODUCTS) or line[3:].startswith("build/"))
        ]
        if built:
            raise CodebaseError(
                f"the code folder {code.folder} holds files a build writes ({built[0]!r} "
                f"first), so it is not exactly commit {code.commit}: compiled extensions must "
                "not be built inside the clone. Remove that folder, run coperceive model clone "
                "--run again, then build with coperceive model build --run, which builds in a "
                f"folder beside the clone ({code.folder}{BUILD_SUFFIX}); nothing from the "
                "folder was imported."
            )
        raise CodebaseError(
            f"the code folder {code.folder} has changed, added, deleted or ignored files (git "
            f"status shows {first!r} first), so it is not exactly commit {code.commit}. "
            + _CLONE_AGAIN
        )


def check_build(code: Code, *, uid: int | None = None) -> None:
    """The build folder beside the clone: a real folder, and it and everything in it yours,
    writable by you only. Raises :class:`CodebaseError`."""
    me = os.getuid() if uid is None else uid
    build = code.folder + BUILD_SUFFIX
    try:
        info = os.lstat(build)
    except FileNotFoundError:
        raise CodebaseError(
            f"--option code_build=true, but there is no build folder {build}. Build the "
            f"compiled modules with coperceive model build --code-dir {code.folder} --setup "
            "<setup script> --run, or leave code_build out; nothing was imported."
        ) from None
    except OSError as exc:
        raise CodebaseError(_missing(code, build, exc)) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise CodebaseError(_changeable(code, build, "is not a real folder"))
    _owned_by_me_only(code, build, info, me)
    _check_tree(code, me, build)


class BuiltModules(importlib.abc.MetaPathFinder):
    """Finds compiled extension modules of one package in a build folder, and nothing else.

    It sits after every other finder, so it is asked only when the clone (and the rest of the
    import path) has no module of that name.
    """

    def __init__(self, package: str, root: str) -> None:
        self.package = package
        self.root = root

    def find_spec(
        self, fullname: str, path: Sequence[str] | None = None, target: object = None
    ) -> Any:
        if not fullname.startswith(self.package + "."):
            return None
        base = os.path.join(self.root, *fullname.split("."))
        for suffix in importlib.machinery.EXTENSION_SUFFIXES:
            candidate = base + suffix
            if os.path.isfile(candidate):
                loader = importlib.machinery.ExtensionFileLoader(fullname, candidate)
                return importlib.util.spec_from_file_location(fullname, candidate, loader=loader)
        return None


def use_built_modules(code: Code) -> None:
    """The build folder's compiled modules of ``code.package``, after every other finder."""
    for finder in list(sys.meta_path):
        if isinstance(finder, BuiltModules) and finder.package == code.package:
            sys.meta_path.remove(finder)
    sys.meta_path.append(BuiltModules(code.package, build_sources(code)))
    importlib.invalidate_caches()


def put_on_path(folder: str, plugin_dir: str) -> None:
    """``folder`` on ``sys.path`` right after the plugin's own folder (first, if absent)."""
    own = os.path.realpath(plugin_dir)
    index = 0
    for position, entry in enumerate(sys.path):
        if os.path.realpath(entry or os.curdir) == own:
            index = position + 1
            break
    sys.path.insert(index, folder)
    importlib.invalidate_caches()


def check_modules(code: Code) -> int:
    """Refuse any loaded module of ``code.package`` from outside the folder; how many there are.

    Without a code folder there is nothing to compare with, and nothing is refused.
    """
    if not code.folder:
        return 0
    modules: dict[str, Any] = dict(sys.modules)  # an entry may be None in practice
    loaded = [
        (name, module)
        for name, module in sorted(modules.items())
        if module is not None and (name == code.package or name.startswith(code.package + "."))
    ]
    for name, module in loaded:
        _location(module, code, name)
    return len(loaded)


def built_modules(code: Code) -> int:
    """How many loaded modules of ``code.package`` came from the build folder."""
    if not code.build:
        return 0
    root = os.path.realpath(build_sources(code)) + os.sep
    modules: dict[str, Any] = dict(sys.modules)  # an entry may be None in practice
    count = 0
    for name, module in sorted(modules.items()):
        if module is None or not name.startswith(code.package + "."):
            continue
        if any(os.path.realpath(place).startswith(root) for place in _places(module)):
            count += 1
    return count


def package_location(package: str) -> str:
    """Where the imported ``package`` lives (its folder), or ``""`` when it is not imported."""
    module = sys.modules.get(package)
    places = _places(module) if module is not None else []
    return places[0] if places else ""


def describe(code: Code, location: str, modules: int, built: int = 0) -> str:
    """The ``plugin.log`` line that says where the code came from."""
    if not code.folder:
        return (
            f"code: {code.package} imported from {location or 'an unknown place'} (the "
            "environment's own; no code folder was given)"
        )
    if code.build:
        origin = (
            f"{modules} modules of {code.package}: {modules - built} from that folder and "
            f"{built} compiled from the build folder {build_sources(code)}"
        )
    else:
        origin = f"{modules} modules of {code.package}, all from that folder"
    return (
        f"code: {code.package} imported from {location}, inside the code folder {code.folder} "
        f"({origin}); the folder is a clone of {code.host}/{code.owner}/{code.name} at commit "
        f"{code.commit}, checked just before the import: only this account can change it, "
        "HEAD is that commit and git status is empty"
    )


def _location(module: Any, code: Code, name: str = "") -> str:
    shown = name or code.package
    places = _places(module)
    root = os.path.realpath(code.folder) + os.sep
    built = os.path.realpath(build_sources(code)) + os.sep if code.build else ""

    def inside(place: str) -> bool:
        real = os.path.realpath(place)
        if real.startswith(root):
            return True
        # From the build folder only a compiled extension module, never Python source.
        suffixes = tuple(importlib.machinery.EXTENSION_SUFFIXES)
        return bool(built) and real.startswith(built) and real.endswith(suffixes)

    outside = [place for place in places if not inside(place)]
    if not places or outside:
        where = ", ".join(outside) or "a place without a file"
        raise CodebaseError(
            f"{shown} was imported from {where}, not from the code folder {code.folder}. The "
            f"folder has no {code.package} package at its top level, or another copy was "
            "imported first. Check --option code_package and --option code_dir; nothing else "
            "from the folder was used."
        )
    return places[0]


def _places(module: Any) -> list[str]:
    """The folder of a package (or the file of a module) for each place it was loaded from."""
    path = getattr(module, "__file__", None)
    if isinstance(path, str) and path:
        name = os.path.basename(path)
        return [os.path.dirname(path)] if name.startswith("__init__.") else [path]
    found = getattr(module, "__path__", None)  # a namespace package has no __file__
    return [str(place) for place in found] if found is not None else []


def _git_folder(code: Code) -> None:
    """The clone's own ``.git`` folder, so git never reads a repository outside the clone."""
    path = os.path.join(code.folder, ".git")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise CodebaseError(_missing(code, path, exc)) from None
    if info is None or not stat.S_ISDIR(info.st_mode):
        why = "does not exist" if info is None else "is not a folder"
        if info is not None and stat.S_ISLNK(info.st_mode):
            why = "is a symbolic link"
        raise CodebaseError(
            f"the code folder {code.folder} is not a clone made by coperceive model clone: "
            f"{path} {why}, and git must read the clone's own .git folder, not a repository "
            f"elsewhere. {_CLONE_AGAIN}"
        )


def _git_ceiling(code: Code) -> str:
    """The folder that holds the clone (links followed), as git's one ceiling folder.

    ``GIT_CEILING_DIRECTORIES`` is a list split at ``os.pathsep`` with no way to escape it, so
    a folder whose path holds that character cannot be named there: git would take its pieces
    as other entries and could look for a repository between them and the clone. The clone
    command accepts a results folder with ':' in its path, so such a clone is refused here.
    """
    ceiling = os.path.dirname(os.path.realpath(code.folder))
    if os.pathsep in ceiling:
        raise CodebaseError(
            f"the code folder {code.folder} cannot be checked: the folder that holds it, "
            f"{ceiling} (symbolic links followed), has {os.pathsep!r} in its path, and git "
            f"cannot be told to stop looking for a repository at a folder with {os.pathsep!r} "
            "in its path. Choose a results folder whose full path, after following symbolic "
            f"links, has no {os.pathsep!r}, clone the codebase there with coperceive model "
            "clone --run and pass the folder it prints; nothing was imported."
        )
    return ceiling


def _owned_by_me_only(code: Code, path: str, info: os.stat_result, me: int) -> None:
    if info.st_uid != me:
        raise CodebaseError(_changeable(code, path, "is owned by another account"))
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise CodebaseError(_changeable(code, path, "is writable by the group or by others"))


def _check_tree(code: Code, me: int, folder: str) -> None:
    def unreadable(exc: OSError) -> None:
        raise CodebaseError(_missing(code, exc.filename or folder, exc))

    for top, folders, files in os.walk(folder, onerror=unreadable):
        for entry in folders + files:
            path = os.path.join(top, entry)
            try:
                info = os.lstat(path)
            except OSError as exc:
                raise CodebaseError(_missing(code, path, exc)) from None
            if stat.S_ISLNK(info.st_mode):  # its own mode bits mean nothing; never followed
                if info.st_uid != me:
                    raise CodebaseError(_changeable(code, path, "is owned by another account"))
                continue
            _owned_by_me_only(code, path, info, me)


def _git(code: Code, run: Callable[..., Any], *args: str) -> str:
    environment = {key: value for key, value in os.environ.items() if key not in GIT_UNSET}
    environment.update(GIT_SET)
    # git never looks for a repository above the clone (an invalid .git would send it there).
    environment["GIT_CEILING_DIRECTORIES"] = _git_ceiling(code)
    argv = ["git", *GIT_SWITCHES, "-C", code.folder, *args]
    try:
        done = run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            env=environment,
            timeout=GIT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        raise CodebaseError(
            "git was not found on this machine's PATH, so the code folder "
            f"{code.folder} cannot be checked and nothing from it was imported. Make git "
            "available to the run (for example through the environment's PATH), then start "
            "the run again."
        ) from None
    except subprocess.TimeoutExpired:
        raise CodebaseError(
            f"git {args[0]} in the code folder {code.folder} took longer than {GIT_SECONDS} "
            "seconds, so the folder was not checked and nothing from it was imported. Start "
            "the run again; if it happens again, check the file system of that folder."
        ) from None
    if done.returncode != 0:
        message = (str(done.stderr or "").strip().splitlines() or ["no message"])[-1]
        raise CodebaseError(
            f"git {args[0]} could not read the code folder {code.folder} ({message[:300]}), "
            f"so it was not checked and nothing from it was imported. {_CLONE_AGAIN}"
        )
    return str(done.stdout or "")


def _missing(code: Code, path: str, exc: OSError) -> str:
    return (
        f"the code folder {code.folder} cannot be checked: {path} cannot be read "
        f"({exc.strerror or exc}). Clone the codebase with coperceive model clone --run and "
        "pass the folder it prints; nothing was imported."
    )


def _changeable(code: Code, path: str, why: str) -> str:
    return (
        f"the code folder {code.folder} could have been changed by another account: {path} "
        f"{why}. coperceive-models, the folders below it and everything in the clone must be "
        "owned by you and writable by you only (chmod go-w); the four folders from "
        "coperceive-models down to the one that holds the clone must be real folders, not "
        f"symbolic links. {_CLONE_AGAIN}"
    )


__all__ = [
    "BUILD_SUFFIX",
    "DEFAULT_PACKAGE",
    "BuiltModules",
    "Code",
    "CodebaseError",
    "build_sources",
    "built_modules",
    "check_build",
    "check_clone",
    "check_modules",
    "checked_commit",
    "describe",
    "from_options",
    "package_location",
    "prepare",
    "put_on_path",
    "use_built_modules",
]
