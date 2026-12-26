# SPDX-License-Identifier: Apache-2.0
"""The OpenCOOD plugin runs a model from a clone of ``coperceive model clone``.

``--option code_dir`` names the clone folder and ``--option code_package`` the package to
import. Just before the import the worker repeats the clone command's check (who can change
the folder, its commit, its files), imports the package from that folder only, writes no
bytecode into it, and refuses a package found anywhere else, naming both paths.

The clones here are real git repositories of synthetic files in ``tmp_path``; nothing reaches
the network. The full chain through ``model run`` needs torch (as the other chain tests).
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import types
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from coperceive.cli import main
from coperceive.evaluation.predictions import read_boxes, read_run_meta
from coperceive.models import codebase as clone_command
from coperceive.models.spec import load_manifest
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.opencood_plugin import (
    FAKE_OPENCOOD_PARENT,
    MANIFEST,
    PLUGIN_DIR,
    copy_plugin_for_tests,
    load,
    torch_weights_bytes,
    write_checkpoint,
)

HOST, OWNER, NAME = "github.com", "example-lab", "example-model"
OTHER_COMMIT = "0123456789abcdef0123456789abcdef01234567"
MODEL = "cobevt-lidar-v2xset"


def _codebase() -> Any:
    return load("opencood_codebase")


def _git(cwd: Path, *args: str) -> str:
    """git for building the synthetic clone, with no configuration of this machine."""
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cwd),
        "LANG": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    identity = ["-c", "user.name=coperceive-test", "-c", "user.email=coperceive-test"]
    done = subprocess.run(
        ["git", *identity, "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


def _private(root: Path) -> None:
    """No group or other write anywhere below ``root`` (the test's umask may grant it)."""
    for path in [root, *root.rglob("*")]:
        if not path.is_symlink():
            path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o022)


def _make_clone(tmp_path: Path, files: dict[str, str]) -> Path:
    """A committed repository moved to ``.../coperceive-models/<host>/<owner>/<name>/<commit>``."""
    staging = tmp_path / "staging"
    staging.mkdir()
    for relative, text in {".gitignore": "__pycache__/\n*.pyc\n", **files}.items():
        target = staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _git(staging, "init", "-q")
    _git(staging, "add", "-A")
    _git(staging, "commit", "-q", "-m", "synthetic codebase")
    commit = _git(staging, "rev-parse", "HEAD").strip()
    work = tmp_path / "results" / "coperceive-models"
    holder = work / HOST / OWNER / NAME
    holder.mkdir(parents=True)
    folder = holder / commit
    staging.rename(folder)
    _private(work)
    return folder


@pytest.fixture
def package(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A package name no other test imports; the import path, bytecode flag and modules reset."""
    name = f"ownmodel_{uuid.uuid4().hex[:10]}"
    for module in ("opencood_codebase", "engine", "worker"):
        load(module)  # puts the plugin folder on the real sys.path, which later tests rely on
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    yield name
    for loaded in [key for key in sys.modules if key == name or key.startswith(name + ".")]:
        del sys.modules[loaded]


def _files(package: str) -> dict[str, str]:
    return {f"{package}/__init__.py": "VALUE = 1\n", f"{package}/part.py": "PART = 2\n"}


def _code(folder: Path, package: str) -> Any:
    return _codebase().from_options(str(folder), package)


def _refused(code: Any, **kwargs: object) -> str:
    codebase = _codebase()
    with pytest.raises(codebase.CodebaseError) as caught:
        codebase.prepare(code, str(PLUGIN_DIR), **kwargs)
    return str(caught.value)


# -- the options ------------------------------------------------------------------------------


def test_without_a_code_folder_the_package_comes_from_the_environment() -> None:
    codebase = _codebase()
    assert codebase.from_options("", "") == codebase.Code("opencood", "", "", "", "", "")
    code = codebase.from_options("", "v2xvit")
    assert (code.package, code.folder) == ("v2xvit", "")


@pytest.mark.parametrize("name", ["v2x.vit", "1model", "a-b", "a b", "x" * 101, "modèle", "-x"])
def test_a_package_that_is_not_a_plain_top_level_name_is_refused(name: str) -> None:
    codebase = _codebase()
    with pytest.raises(codebase.CodebaseError, match="--option code_package must be"):
        codebase.from_options("", name)


@pytest.mark.parametrize(
    "folder",
    [
        "results/coperceive-models/github.com/example-lab/example-model/" + OTHER_COMMIT,
        "/r/coperceive-models/github.com/example-lab/example-model/" + OTHER_COMMIT + "/",
        "/r//coperceive-models/github.com/example-lab/example-model/" + OTHER_COMMIT,
        "//r/coperceive-models/github.com/example-lab/example-model/" + OTHER_COMMIT,
        "/r/x/../coperceive-models/github.com/example-lab/example-model/" + OTHER_COMMIT,
        "/r/./coperceive-models/github.com/example-lab/example-model/" + OTHER_COMMIT,
        "/r/models/github.com/example-lab/example-model/" + OTHER_COMMIT,
        "/r/coperceive-models/gitlab.com/example-lab/example-model/" + OTHER_COMMIT,
        "/r/coperceive-models/github.com/example.lab/example-model/" + OTHER_COMMIT,
        "/r/coperceive-models/github.com/example-lab/example model/" + OTHER_COMMIT,
        "/r/coperceive-models/github.com/example-lab/example-model/0123456",
        "/r/coperceive-models/github.com/example-lab/example-model/" + OTHER_COMMIT.upper(),
        "/coperceive-models/github.com/example-lab/" + OTHER_COMMIT,
        "/home/<you>/a model's $code `x`",
    ],
)
def test_a_folder_that_is_not_a_clone_folder_is_refused(folder: str) -> None:
    codebase = _codebase()
    with pytest.raises(codebase.CodebaseError, match="the clone folder that coperceive model"):
        codebase.from_options(folder, "")


def test_every_folder_the_clone_command_prints_is_taken() -> None:
    """The plugin reads back exactly the folders ``coperceive model clone`` builds."""
    vectors = Path(__file__).parent / "fixtures" / "model_code" / "vectors.json"
    cases = cast(list[dict[str, Any]], json.loads(vectors.read_text("utf-8"))["accepted"])
    assert cases
    for case in cases:
        plan = clone_command.plan_clone(
            case["url"], case["commit"], case["package"], case["python"], case["results_root"]
        )
        code = _codebase().from_options(plan.target, plan.registration.package)
        registration = plan.registration
        assert (code.folder, code.package) == (plan.target, registration.package), case["name"]
        assert (code.host, code.owner, code.name, code.commit) == (
            registration.host,
            registration.owner,
            registration.name,
            registration.commit,
        )


def _script_words(prefix: str) -> list[str]:
    match = re.search(re.escape(prefix) + r" ([^;]*);", clone_command.CLONE_SCRIPT)
    assert match is not None, prefix
    return match.group(1).split()


def test_the_check_runs_git_as_the_clone_command_does() -> None:
    """Same switches and the same unset variables; exports of the command plus no locks."""
    codebase = _codebase()
    assert list(codebase.GIT_SWITCHES) == _script_words("set -- git")
    assert list(codebase.GIT_UNSET) == _script_words("unset")
    exported = dict(word.split("=", 1) for word in _script_words("export"))
    assert dict(codebase.GIT_SET) == {**exported, "GIT_OPTIONAL_LOCKS": "0"}
    assert codebase.FORGE_HOSTS == tuple(clone_command.FORGES)
    assert codebase.WORK_FOLDER == clone_command.WORK_FOLDER


def test_every_model_has_the_two_code_options_off_by_default() -> None:
    manifest = load_manifest(MANIFEST)
    assert manifest.models
    for key, spec in manifest.models.items():
        for option in ("code_dir", "code_package"):
            assert spec.options[option].type == "str", (key, option)
            assert spec.options[option].default == "", (key, option)


# -- check and import -------------------------------------------------------------------------


def test_a_checked_clone_is_imported_from_its_folder_and_left_unchanged(
    tmp_path: Path, package: str
) -> None:
    codebase = _codebase()
    folder = _make_clone(tmp_path, _files(package))
    code = _code(folder, package)
    location = codebase.prepare(code, str(PLUGIN_DIR))
    assert location == str(folder / package)
    assert Path(str(sys.modules[package].__file__)).parent == folder / package
    __import__(f"{package}.part")
    assert codebase.check_modules(code) == 2
    assert sys.dont_write_bytecode is True
    assert not list(folder.rglob("__pycache__"))
    # The next run's check still finds exactly the commit: the import wrote nothing.
    codebase.check_clone(code)
    line = codebase.describe(code, location, 2)
    assert str(folder) in line and f"{HOST}/{OWNER}/{NAME}" in line and code.commit in line


def test_the_folder_goes_on_the_import_path_right_after_the_plugin_folder(
    package: str,
) -> None:
    codebase = _codebase()
    sys.path[:] = ["/elsewhere/first", str(PLUGIN_DIR), "/elsewhere/site-packages"]
    codebase.put_on_path("/clone", str(PLUGIN_DIR))
    assert sys.path == [
        "/elsewhere/first",
        str(PLUGIN_DIR),
        "/clone",
        "/elsewhere/site-packages",
    ]
    sys.path[:] = ["/elsewhere/site-packages"]
    codebase.put_on_path("/clone", str(PLUGIN_DIR))
    assert sys.path == ["/clone", "/elsewhere/site-packages"]


def _assert_nothing_imported(package: str, path_before: list[str]) -> None:
    assert package not in sys.modules
    assert sys.path == path_before


@pytest.mark.parametrize(
    "where",
    ["clone folder", "file in the clone", "git data", "coperceive-models", "owner folder"],
)
def test_a_clone_another_account_could_change_is_refused_before_any_import(
    tmp_path: Path, package: str, where: str
) -> None:
    folder = _make_clone(tmp_path, _files(package))
    target, bit = {
        "clone folder": (folder, stat.S_IWGRP),
        "file in the clone": (folder / package / "part.py", stat.S_IWOTH),
        "git data": (folder / ".git" / "HEAD", stat.S_IWGRP),
        "coperceive-models": (folder.parents[3], stat.S_IWOTH),
        "owner folder": (folder.parents[1], stat.S_IWGRP),
    }[where]
    target.chmod(stat.S_IMODE(target.stat().st_mode) | bit)
    before = list(sys.path)
    message = _refused(_code(folder, package))
    assert "could have been changed by another account" in message
    assert f"{target} is writable by the group or by others" in message
    assert "chmod go-w" in message
    _assert_nothing_imported(package, before)


def test_a_clone_owned_by_another_account_is_refused(tmp_path: Path, package: str) -> None:
    folder = _make_clone(tmp_path, _files(package))
    before = list(sys.path)
    message = _refused(_code(folder, package), uid=os.getuid() + 1)
    assert "is owned by another account" in message
    _assert_nothing_imported(package, before)


def test_a_symbolic_link_above_the_clone_is_refused_even_your_own(
    tmp_path: Path, package: str
) -> None:
    folder = _make_clone(tmp_path, _files(package))
    owner = folder.parents[1]
    moved = tmp_path / "moved-owner"
    owner.rename(moved)
    owner.symlink_to(moved, target_is_directory=True)
    before = list(sys.path)
    message = _refused(_code(folder, package))
    assert f"{owner} is a symbolic link" in message
    assert "must be real folders, not symbolic links" in message
    _assert_nothing_imported(package, before)


def test_a_clone_folder_that_is_your_symbolic_link_is_followed_and_checked(
    tmp_path: Path, package: str
) -> None:
    codebase = _codebase()
    real = _make_clone(tmp_path, _files(package))
    elsewhere = tmp_path / "kept" / real.name
    elsewhere.parent.mkdir()
    real.rename(elsewhere)
    real.symlink_to(elsewhere, target_is_directory=True)
    code = _code(real, package)
    codebase.check_clone(code)
    elsewhere.chmod(stat.S_IMODE(elsewhere.stat().st_mode) | stat.S_IWGRP)
    with pytest.raises(codebase.CodebaseError, match="writable by the group or by others"):
        codebase.check_clone(code)


def test_a_symbolic_link_inside_the_clone_is_judged_by_its_owner_and_not_followed(
    tmp_path: Path, package: str
) -> None:
    codebase = _codebase()
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)  # writable by everyone, but only reached through a link
    folder = _make_clone(tmp_path, _files(package))
    (folder / "linked").symlink_to(shared, target_is_directory=True)
    _git(folder, "add", "linked")
    _git(folder, "commit", "-q", "-m", "a link")
    commit = _git(folder, "rev-parse", "HEAD").strip()
    renamed = folder.parent / commit
    folder.rename(renamed)
    _private(renamed / ".git")  # the new commit's objects; the link's target stays shared
    codebase.check_clone(_code(renamed, package))
    assert stat.S_IMODE(shared.stat().st_mode) == 0o777


@pytest.mark.parametrize("change", ["changed file", "added file", "ignored file", "deleted file"])
def test_a_clone_that_is_not_exactly_its_commit_is_refused(
    tmp_path: Path, package: str, change: str
) -> None:
    folder = _make_clone(tmp_path, _files(package))
    part = folder / package / "part.py"
    if change == "changed file":
        part.write_text("PART = 3\n", encoding="utf-8")
    elif change == "added file":
        (folder / package / "added.py").write_text("", encoding="utf-8")
    elif change == "ignored file":
        cache = folder / package / "__pycache__"
        cache.mkdir()
        (cache / "part.cpython-37.pyc").write_bytes(b"")
    else:
        part.unlink()
    _private(folder)
    before = list(sys.path)
    message = _refused(_code(folder, package))
    assert "has changed, added, deleted or ignored files" in message
    assert "coperceive model clone --run" in message
    _assert_nothing_imported(package, before)


def test_a_clone_at_another_commit_than_its_name_is_refused(tmp_path: Path, package: str) -> None:
    folder = _make_clone(tmp_path, _files(package))
    renamed = folder.parent / OTHER_COMMIT
    folder.rename(renamed)
    before = list(sys.path)
    message = _refused(_code(renamed, package))
    assert f"is at commit {folder.name}, not at the commit {OTHER_COMMIT}" in message
    _assert_nothing_imported(package, before)


def test_a_missing_clone_folder_is_refused(tmp_path: Path, package: str) -> None:
    folder = _make_clone(tmp_path, _files(package))
    missing = folder.parent / OTHER_COMMIT
    before = list(sys.path)
    message = _refused(_code(missing, package))
    assert f"{missing} cannot be read" in message
    assert "coperceive model clone --run" in message
    _assert_nothing_imported(package, before)


@pytest.mark.parametrize("kind", ["missing", "file", "symbolic link"])
def test_a_clone_folder_without_its_own_git_folder_is_refused_before_git_runs(
    tmp_path: Path, package: str, kind: str
) -> None:
    """No ``.git`` folder: git would check a repository above it or one a ``.git`` file names."""
    folder = _make_clone(tmp_path, _files(package))
    real = tmp_path / "git-data-elsewhere"
    (folder / ".git").rename(real)
    git = folder / ".git"
    if kind == "file":
        git.write_text(f"gitdir: {real}\n", encoding="utf-8")
        _private(folder)
    elif kind == "symbolic link":
        git.symlink_to(real, target_is_directory=True)
    fake = _FakeGit(folder.name)
    before = list(sys.path)
    message = _refused(_code(folder, package), run=fake)
    why = {"missing": "does not exist", "file": "is not a folder"}.get(kind, "is a symbolic link")
    assert f"{git} {why}" in message
    assert "is not a clone made by coperceive model clone" in message
    assert "coperceive model clone --run" in message
    assert fake.calls == []
    _assert_nothing_imported(package, before)


class _FakeGit:
    """Records each git call and answers as git would for a clean clone at ``commit``."""

    def __init__(self, commit: str, fail: BaseException | None = None, code: int = 0) -> None:
        self.commit = commit
        self.fail = fail
        self.code = code
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, cast(dict[str, str], kwargs["env"])))
        if self.fail is not None:
            raise self.fail
        out = f"{self.commit}\n" if "rev-parse" in argv else ""
        return subprocess.CompletedProcess(argv, self.code, out, "fatal: not a git repository")


def _plain_clone_folder(tmp_path: Path, package: str) -> Path:
    folder = tmp_path / "results" / "coperceive-models" / HOST / OWNER / NAME / OTHER_COMMIT
    (folder / package).mkdir(parents=True)
    (folder / package / "__init__.py").write_text("", encoding="utf-8")
    (folder / ".git").mkdir()
    _private(tmp_path / "results" / "coperceive-models")
    return folder


def test_git_runs_without_the_users_git_set_up_hooks_or_locks(
    tmp_path: Path, package: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    codebase = _codebase()
    folder = _plain_clone_folder(tmp_path, package)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere" / ".git"))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.hooksPath'='/tmp/hooks'")
    monkeypatch.setenv("GIT_ASKPASS", "/usr/bin/some-askpass")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", "")
    git = _FakeGit(OTHER_COMMIT)
    codebase.check_clone(_code(folder, package), run=git)
    assert [argv[-1] for argv, _ in git.calls] == ["HEAD", "--ignored"]
    for argv, environment in git.calls:
        assert argv[: 1 + len(codebase.GIT_SWITCHES) + 2] == [
            "git",
            *codebase.GIT_SWITCHES,
            "-C",
            str(folder),
        ]
        assert "GIT_DIR" not in environment
        assert "GIT_CONFIG_PARAMETERS" not in environment
        assert environment["GIT_ASKPASS"] == ""
        assert environment["GIT_CONFIG_GLOBAL"] == "/dev/null"
        assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
        assert environment["GIT_OPTIONAL_LOCKS"] == "0"
        assert environment["GIT_TERMINAL_PROMPT"] == "0"
        # Never a repository above the clone folder.
        assert environment["GIT_CEILING_DIRECTORIES"] == os.path.realpath(folder.parent)


@pytest.mark.parametrize("where", ["in the path", "behind a symbolic link"])
def test_a_clone_in_a_folder_with_a_colon_is_refused_before_git_runs(
    tmp_path: Path, package: str, where: str
) -> None:
    """git's ceiling list is split at ':', so it cannot name the folder that holds such a clone."""
    real = tmp_path / "lab:results"
    folder = real / "coperceive-models" / HOST / OWNER / NAME / OTHER_COMMIT
    (folder / package).mkdir(parents=True)
    (folder / package / "__init__.py").write_text("", encoding="utf-8")
    (folder / ".git").mkdir()
    _private(real / "coperceive-models")
    if where == "behind a symbolic link":  # the path given has no ':'; the folder it reaches has
        (tmp_path / "results").symlink_to(real, target_is_directory=True)
        folder = tmp_path / "results" / folder.relative_to(real)
        assert ":" not in str(folder.relative_to(tmp_path))
    fake = _FakeGit(OTHER_COMMIT)
    before = list(sys.path)
    message = _refused(_code(folder, package), run=fake)
    ceiling = os.path.realpath(folder.parent)
    assert ":" in ceiling
    assert f"the code folder {folder} cannot be checked" in message
    assert f"{ceiling} (symbolic links followed), has ':' in its path" in message
    assert "has no ':'" in message and "coperceive model clone --run" in message
    assert fake.calls == []
    _assert_nothing_imported(package, before)


@pytest.mark.parametrize(
    ("fail", "code", "says"),
    [
        (FileNotFoundError("git"), 0, "git was not found on this machine's PATH"),
        (subprocess.TimeoutExpired("git", 300), 0, "took longer than 300 seconds"),
        (None, 128, "could not read the code folder"),
    ],
)
def test_a_check_git_cannot_finish_refuses_the_folder(
    tmp_path: Path, package: str, fail: BaseException | None, code: int, says: str
) -> None:
    folder = _plain_clone_folder(tmp_path, package)
    before = list(sys.path)
    message = _refused(_code(folder, package), run=_FakeGit(OTHER_COMMIT, fail, code))
    assert says in message and "nothing from it was imported" in message
    _assert_nothing_imported(package, before)


def test_a_package_found_outside_the_clone_is_refused_naming_both_paths(
    tmp_path: Path, package: str
) -> None:
    folder = _make_clone(tmp_path, {"other_pkg/__init__.py": ""})
    elsewhere = tmp_path / "environment"
    (elsewhere / package).mkdir(parents=True)
    (elsewhere / package / "__init__.py").write_text("", encoding="utf-8")
    sys.path.append(str(elsewhere))
    message = _refused(_code(folder, package))
    assert f"{package} was imported from {elsewhere / package}" in message
    assert f"not from the code folder {folder}" in message


def _copy_elsewhere(tmp_path: Path, package: str) -> Path:
    """A folder of its own with another copy of ``package``, as an environment would hold."""
    elsewhere = tmp_path / "environment"
    (elsewhere / package).mkdir(parents=True)
    (elsewhere / package / "__init__.py").write_text("VALUE = 'environment'\n", "utf-8")
    return elsewhere


def test_the_clone_is_taken_over_a_copy_in_the_environment(tmp_path: Path, package: str) -> None:
    codebase = _codebase()
    folder = _make_clone(tmp_path, _files(package))
    sys.path.append(str(_copy_elsewhere(tmp_path, package)))  # after the plugin folder
    location = codebase.prepare(_code(folder, package), str(PLUGIN_DIR))
    assert location == str(folder / package)
    assert Path(str(sys.modules[package].__file__)).parent == folder / package
    assert sys.modules[package].VALUE == 1


def test_a_copy_that_comes_before_the_clone_is_refused_naming_both_paths(
    tmp_path: Path, package: str
) -> None:
    folder = _make_clone(tmp_path, _files(package))
    elsewhere = _copy_elsewhere(tmp_path, package)
    sys.path.insert(0, str(elsewhere))  # before the plugin folder, so before the clone
    message = _refused(_code(folder, package))
    assert f"{package} was imported from {elsewhere / package}" in message
    assert f"not from the code folder {folder}" in message


def test_a_package_imported_before_from_elsewhere_is_refused(tmp_path: Path, package: str) -> None:
    folder = _make_clone(tmp_path, _files(package))
    early = types.ModuleType(package)
    early.__file__ = str(tmp_path / "early" / package / "__init__.py")
    sys.modules[package] = early
    message = _refused(_code(folder, package))
    assert f"was imported from {tmp_path / 'early' / package}" in message


def test_a_module_of_the_package_loaded_from_elsewhere_is_refused(
    tmp_path: Path, package: str
) -> None:
    codebase = _codebase()
    folder = _make_clone(tmp_path, _files(package))
    code = _code(folder, package)
    codebase.prepare(code, str(PLUGIN_DIR))
    rogue = types.ModuleType(f"{package}.rogue")
    rogue.__file__ = str(tmp_path / "rogue.py")
    sys.modules[f"{package}.rogue"] = rogue
    with pytest.raises(codebase.CodebaseError, match=rf"{package}\.rogue was imported from"):
        codebase.check_modules(code)


def test_the_safe_config_reader_names_the_package_it_was_given() -> None:
    config = load("opencood_config")
    utils = types.ModuleType("v2xvit.hypes_yaml.yaml_utils")
    with pytest.raises(config.ConfigRefused, match=r"function of v2xvit\.hypes_yaml\.yaml_utils"):
        config.apply_yaml_parser({"yaml_parser": "print"}, utils)
    with pytest.raises(config.ConfigError, match=r"the installed v2xvit\.hypes_yaml\.yaml_utils;"):
        config.apply_yaml_parser({"yaml_parser": "load_example_params"}, utils)


# -- the worker -------------------------------------------------------------------------------


class _RecordingEngine:
    """Stands in for the OpenCOOD engine: records the package and what was imported by then."""

    trained_with_noise = None
    com_range = 70.0
    max_cav = 5
    built: list[tuple[str, object]] = []
    load_from: str | None = None

    def __init__(self, config_path: str, weights_path: str, **kwargs: Any) -> None:
        package = str(kwargs["package"])
        _RecordingEngine.built.append((package, sys.modules.get(package)))
        if _RecordingEngine.load_from is not None:  # a model that loads a module elsewhere
            rogue = types.ModuleType(f"{package}.rogue")
            rogue.__file__ = _RecordingEngine.load_from
            sys.modules[f"{package}.rogue"] = rogue

    def describe(self) -> dict[str, str]:
        return {"model": "fake", "eval_noise": "none"}


def _configure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    options: dict[str, Any],
    code_dir: str | None = None,
) -> tuple[Any, list[dict[str, Any]]]:
    worker_module = load("worker")
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(worker_module, "_emit", emitted.append)
    monkeypatch.setattr(load("engine"), "OpenCOODEngine", _RecordingEngine)
    monkeypatch.setattr(_RecordingEngine, "built", [])
    archive = write_checkpoint(tmp_path / "ck.zip")
    work = tmp_path / "work"
    work.mkdir()
    worker = worker_module.Worker(MODEL, "", code_dir=code_dir)
    sensor_pose = {"qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "tx": 0.0, "ty": 0.0, "tz": 0.0}
    worker._configure(  # noqa: SLF001 - the worker's own protocol step
        {
            "type": "configure",
            "protocol": 1,
            "model": MODEL,
            "scene_id": "scene",
            "agents": [{"agent_id": "650", "agent_type": "vehicle"}],
            "source": "fused",
            "options": {"checkpoint": str(archive), **options},
            "work_dir": str(work),
            "scene_dir": str(tmp_path),
            "device": "cpu",
            "sensors": [
                {
                    "agent_id": "650",
                    "sensor_id": "lidar",
                    "modality": "lidar",
                    "body_from_sensor": sensor_pose,
                }
            ],
            "samples": [100_000],
        }
    )
    return worker, emitted


def _errors(emitted: list[dict[str, Any]]) -> list[str]:
    return [str(item["message"]) for item in emitted if item.get("type") == "error"]


def test_the_worker_checks_and_imports_the_clone_before_it_builds_the_model(
    tmp_path: Path,
    package: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = _make_clone(tmp_path, _files(package))
    worker, emitted = _configure(
        monkeypatch, tmp_path, {"code_dir": str(folder), "code_package": package}
    )
    assert _errors(emitted) == []
    assert [item["type"] for item in emitted][-1] == "configured"
    ((seen_package, module),) = _RecordingEngine.built
    assert seen_package == package
    assert Path(cast(Any, module).__file__).parent == folder / package  # imported before
    assert worker.engine is not None
    log = capsys.readouterr().err
    assert f"code: {package} imported from {folder / package}, inside the code folder" in log
    assert not list(folder.rglob("__pycache__"))


def test_the_worker_refuses_a_changed_clone_and_never_builds_the_model(
    tmp_path: Path, package: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _make_clone(tmp_path, _files(package))
    folder.chmod(stat.S_IMODE(folder.stat().st_mode) | stat.S_IWGRP)
    worker, emitted = _configure(
        monkeypatch, tmp_path, {"code_dir": str(folder), "code_package": package}
    )
    (message,) = _errors(emitted)
    assert message.startswith("CodebaseError: the code folder")
    assert "could have been changed by another account" in message
    assert [item for item in emitted if item.get("type") == "error"][0]["code"] == (
        "configure_failed"
    )
    assert _RecordingEngine.built == []
    assert worker.engine is None
    assert package not in sys.modules


def test_the_worker_refuses_a_model_that_loaded_code_from_elsewhere(
    tmp_path: Path, package: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _make_clone(tmp_path, _files(package))
    monkeypatch.setattr(_RecordingEngine, "load_from", str(tmp_path / "rogue.py"))
    worker, emitted = _configure(
        monkeypatch, tmp_path, {"code_dir": str(folder), "code_package": package}
    )
    (message,) = _errors(emitted)
    assert f"{package}.rogue was imported from {tmp_path / 'rogue.py'}" in message
    assert worker.engine is None  # a later configure checks again instead of using it


def test_a_mistyped_code_folder_is_refused_before_the_archive_is_extracted(
    tmp_path: Path, package: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, emitted = _configure(monkeypatch, tmp_path, {"code_dir": "relative/folder"})
    (message,) = _errors(emitted)
    assert "--option code_dir must be the clone folder" in message
    assert not [item for item in emitted if "extracting" in str(item.get("text", ""))]
    assert _RecordingEngine.built == []


def test_the_worker_passes_the_package_and_says_where_it_came_from(
    tmp_path: Path,
    package: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    elsewhere = tmp_path / "environment"
    (elsewhere / package).mkdir(parents=True)
    (elsewhere / package / "__init__.py").write_text("", encoding="utf-8")
    sys.path.append(str(elsewhere))
    __import__(package)
    _, emitted = _configure(monkeypatch, tmp_path, {"code_package": package})
    assert _errors(emitted) == []
    assert [seen for seen, _ in _RecordingEngine.built] == [package]
    log = capsys.readouterr().err
    assert f"code: {package} imported from {elsewhere / package} (the environment's own" in log


def test_without_code_options_the_worker_builds_opencood_as_before(
    tmp_path: Path,
    package: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, emitted = _configure(monkeypatch, tmp_path, {})
    assert _errors(emitted) == []
    assert [seen for seen, _ in _RecordingEngine.built] == ["opencood"]
    assert "code: " not in capsys.readouterr().err


def test_the_engine_imports_the_named_package(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = load("engine")
    imported: list[str] = []

    def module(name: str) -> object:
        imported.append(name)
        if name in ("torch", "numpy"):
            return types.SimpleNamespace()
        raise engine.EngineError(f"stop at {name}")

    monkeypatch.setattr(engine, "_module", module)
    with pytest.raises(engine.EngineError, match="stop at v2xvit.data_utils.datasets"):
        engine.OpenCOODEngine("config.yaml", "weights.pth", work_dir="/tmp", package="v2xvit")
    assert imported == ["torch", "numpy", "v2xvit.data_utils.datasets"]


# -- the full chain (needs torch) -------------------------------------------------------------


def test_model_run_with_a_code_folder_runs_the_clone_and_leaves_it_clean(
    tmp_path: Path, package: str
) -> None:
    pytest.importorskip("torch")
    staging_files = {
        str(path.relative_to(FAKE_OPENCOOD_PARENT / "opencood")): path.read_text("utf-8")
        for path in (FAKE_OPENCOOD_PARENT / "opencood").rglob("*.py")
    }
    folder = _make_clone(
        tmp_path, {f"{package}/{relative}": text for relative, text in staging_files.items()}
    )
    plugin_manifest = copy_plugin_for_tests(tmp_path / "plugin")
    checkpoint = write_checkpoint(tmp_path / "cobevt_lidar.zip", weights=torch_weights_bytes())
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    predictions = tmp_path / "predictions"
    main(
        [
            "model",
            "run",
            "--manifest",
            str(plugin_manifest),
            "--scenes",
            str(scenes),
            "--out",
            str(predictions),
            "--run-id",
            "own-code",
            "--model",
            MODEL,
            "--option",
            f"checkpoint={checkpoint}",
            "--option",
            f"code_dir={folder}",
            "--option",
            f"code_package={package}",
        ]
    )
    assert len(read_boxes(predictions, "own-code", "coop")) == 1
    provenance = read_run_meta(predictions, "own-code").provenance
    assert provenance is not None
    options = cast(dict[str, object], provenance["options"])
    assert options["code_dir"] == str(folder) and options["code_package"] == package
    log = (predictions / ".work" / "own-code" / "plugin.log").read_text(encoding="utf-8")
    assert f"code: {package} imported from {folder / package}, inside the code folder" in log
    _codebase().check_clone(_code(folder, package))  # the run wrote nothing into the clone
